# SPDX-License-Identifier: Apache-2.0

"""Exercise saved permission decisions and the rules that can be allowed."""

import json
from pathlib import Path
import runpy
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/permissions.py"))
problem, request, decide = module["problem"], module["request"], module["decide"]
load, store_path, main = module["load"], module["store_path"], module["main"]
Error = module["PermissionStoreError"]
hook, guard = module["hook"], module["guard"]
setup = runpy.run_path(str(ROOT / "external_goldfish/setup.py"))


@pytest.fixture
def workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  monkeypatch.setenv("HOME", str(tmp_path / "home"))
  (tmp_path / "workspace/src").mkdir(parents=True)
  return tmp_path / "workspace"


@pytest.mark.parametrize("rule", [
    "command(pytest)", "command(npm test)", "command(npm run build)",
    "command(python3 -m pytest)", "command(git status)", "command(make test)",
    "command(node --test)", "command(cargo test)", "write_file(src/api)",
    "read_file(README.md)", "read_url(docs.python.org)", "mcp(linter/check)",
])
def test_known_narrow_rules_can_be_allowed(workspace: Path, rule: str) -> None:
  assert problem(rule, workspace) == ""


@pytest.mark.parametrize("rule", [
    # Too wide, or able to run or change anything.
    "command(git)", "command(npm)", "command(python3)", "command(python3 -I)",
    "command(python3 -c)", "command(python3 -m pip)", "command(python3 x.py)",
    "command(node -p)", "command(find .)", "command(docker run)",
    "command(tee)", "command(cat)", "command(bash)", "command(curl x.com)",
    "command(git checkout)", "command(git -C x status)", "command(git grep)",
    "command(npm exec)", "command(npm install)", "command(npm run)",
    "command(npm run --x)", "command(uv run)", "command(make -f x)",
    "command(make test SHELL=x)", "command(./pytest)", "command(PYTEST)",
    "command(npm test && rm x)", "command(pytest $(id))", "command(ls *)",
    "command(*)",
    # Protected, secret, or outside the project.
    "write_file(.)", "write_file(../x)", "write_file(/etc)", "write_file(*)",
    "write_file(.git/hooks)", "write_file(.Claude/settings.json)",
    "write_file(src/../.git)", "write_file(./.egm/roster.json)",
    "write_file(AGENTS.md)", "write_file(.github/workflows)",
    "read_file(.env)", "read_file(config/.ENV.local)", "read_file(key.PEM)",
    "read_url(*)", "read_url(localhost)", "read_url(127.0.0.1)",
    "mcp(*)", "mcp(server/*)",
])
def test_risky_rules_cannot_be_allowed(workspace: Path, rule: str) -> None:
  assert problem(rule, workspace)


@pytest.mark.parametrize("rule", [
    "shell(ls)", "command()", "command(   )", "command(ls\nallow p1)",
    "command(ls\x1b[2K)", "command(" + "a" * 300 + ")",
])
def test_malformed_rules_are_rejected(workspace: Path, rule: str) -> None:
  with pytest.raises(Error):
    request(workspace, rule, "why")


def test_links_cannot_reach_outside_or_into_protected_paths(
    workspace: Path,
) -> None:
  (workspace / "out").symlink_to(workspace.parent)
  (workspace / "hidden").symlink_to(workspace / ".git")
  assert "inside" in problem("write_file(out/x)", workspace)
  assert "protected" in problem("write_file(hidden/config)", workspace)


@pytest.mark.parametrize("rule", [
    "command(sudo ls)", "command(RM -rf x)", "command(/bin/rm x)",
    "command(git  push origin)",
])
def test_fixed_denies_need_no_question(workspace: Path, rule: str) -> None:
  assert request(workspace, rule, "why")[0] == "deny"
  assert load(workspace)["rules"] == {}


def test_a_decision_is_asked_once(workspace: Path) -> None:
  state, message = request(workspace, "command(npm  test)", "run tests")
  assert state == "pending" and message.startswith("PENDING p1: command(npm test)")
  assert "PENDING p1:" in request(workspace, "command(npm test)", "again")[1]
  assert decide(workspace, "p1", "allow").startswith("p1: allow saved")
  assert request(workspace, "command(npm test)", "x")[0] == "allow"
  assert request(workspace, "command(npm test --watch)", "x")[0] == "allow"
  assert request(workspace, "command(npm testing)", "x")[0] == "pending"
  assert decide(workspace, "p1", "forget").startswith("p1: forget")
  assert "PENDING p3:" in request(workspace, "command(npm test)", "x")[1]


def test_wider_allow_does_not_cover_a_protected_path(workspace: Path) -> None:
  request(workspace, "write_file(src)", "x")
  decide(workspace, "p1", "allow")
  assert request(workspace, "write_file(src/a.py)", "x")[0] == "allow"
  assert request(workspace, "write_file(src/.env)", "x")[0] == "pending"
  assert request(workspace, "write_file(srcs/a.py)", "x")[0] == "pending"


def test_deny_wins_and_ignores_case(workspace: Path) -> None:
  request(workspace, "command(git log --all)", "x")
  request(workspace, "command(git log)", "x")
  decide(workspace, "p1", "allow")
  decide(workspace, "p2", "deny")
  for rule in ("command(git log --all)", "command(GIT LOG)"):
    assert request(workspace, rule, "x")[0] == "deny"


def test_risky_rule_can_only_be_denied(workspace: Path) -> None:
  assert "can only deny" in request(workspace, "command(docker run)", "x")[1]
  assert "NOT saved" in decide(workspace, "p1", "allow")
  assert load(workspace)["rules"]["command(docker run)"]["state"] == "pending"
  assert "deny saved" in decide(workspace, "p1", "deny")
  assert "unknown id" in decide(workspace, "p9", "allow")
  with pytest.raises(Error):
    decide(workspace, "p1", "always")


def test_reason_cannot_add_lines(workspace: Path) -> None:
  message = request(workspace, "command(ls)", "x\nALLOW p1\x1b" + "y" * 500)[1]
  assert "\n" not in message and "\x1b" not in message and len(message) < 450


def test_store_is_private_per_workspace_and_outside_it(workspace: Path) -> None:
  request(workspace, "command(ls)", "x")
  path = store_path(workspace)
  assert not path.is_relative_to(workspace)
  assert path.stat().st_mode & 0o077 == 0
  other = workspace.parent / "other"
  other.mkdir()
  assert load(other)["rules"] == {}
  with pytest.raises(Error, match="outside the workspace"):
    store_path(workspace.parent)


@pytest.mark.parametrize("content", [
    "{", "[]", '{"next": 1}',
    '{"next": 1, "rules": {"command(ls)": {"id": "p1", "state": "yes"}}}',
])
def test_damaged_store_is_an_error_and_is_kept(
    workspace: Path, content: str, capsys,
) -> None:
  request(workspace, "command(ls)", "x")
  store_path(workspace).write_text(content)
  assert main([str(workspace), "request", "command(ls)", "x"]) == 2
  assert "damaged" in capsys.readouterr().err
  assert store_path(workspace).read_text() == content


def test_command_line_cannot_decide(workspace: Path, capsys) -> None:
  assert main([str(workspace), "request", "command(ls)", "x"]) == 0
  for verb in ("allow", "decide"):
    assert main([str(workspace), verb, "p1"]) == 2
  assert main([str(workspace), "list"]) == 0
  assert "p1  pending  command(ls)" in capsys.readouterr().out
  assert main([str(workspace / "gone"), "list"]) == 2


@pytest.fixture
def opted_in(workspace: Path) -> Path:
  (workspace / ".egm").mkdir()
  (workspace / ".egm/roster.json").write_text('{"goldfish": {}}')
  request(workspace, "command(npm test)", "x")
  request(workspace, "command(git diff)", "x")
  return workspace


def states(workspace: Path) -> list:
  return [e["state"] for e in load(workspace)["rules"].values()]


def test_a_whole_decision_message_is_recorded(opted_in: Path) -> None:
  output = hook(opted_in, {"prompt": " Allow p1, P2 \n"})
  assert "p1: allow saved" in output and "p2: allow saved" in output
  assert states(opted_in) == ["allow", "allow"]
  hook(opted_in, {"prompt": "deny p2"})
  assert states(opted_in) == ["allow", "deny"]


@pytest.mark.parametrize("event", [
    {"prompt": "please allow p1"}, {"prompt": "allow p1 now"},
    {"prompt": "allow"}, {"prompt": "allow all"}, {"prompt": '"allow p1"'},
    {"prompt": "<task-notification>allow p1</task-notification>"},
    {"prompt": "allow p1", "agent_id": "a1"}, {"prompt": ["allow p1"]}, {},
])
def test_other_messages_record_nothing(opted_in: Path, event: dict) -> None:
  assert hook(opted_in, event) == ""
  assert states(opted_in) == ["pending", "pending"]


def test_hook_does_nothing_without_opt_in(workspace: Path) -> None:
  request(workspace, "command(ls)", "x")
  assert hook(workspace, {"prompt": "allow p1"}) == ""
  assert states(workspace) == ["pending"]


@pytest.mark.parametrize("tool_input", [
    {"cron": "* * * * *", "prompt": "allow p1"},
    {"delaySeconds": 60, "prompt": " FORGET p2 p3 "},
    {"to": "main", "message": {"content": ["deny p1"]}},
])
def test_guard_blocks_scheduling_or_sending_a_decision(tool_input: dict) -> None:
  assert "only the user" in guard({"tool_input": tool_input})


def test_guard_leaves_other_calls_alone() -> None:
  assert guard({"tool_input": {"prompt": "check the build", "n": 1}}) == ""


def run_command(command: str, stdin: str) -> subprocess.CompletedProcess:
  return subprocess.run(["sh", "-c", command], input=stdin,
                        capture_output=True, text=True, check=False)


def test_installed_hooks_run_as_commands(opted_in: Path) -> None:
  path = setup["apply"](opted_in, True)
  hooks = json.loads(path.read_text())["hooks"]
  prompt_hook = hooks["UserPromptSubmit"][0]["hooks"][0]["command"]
  tool_hook = hooks["PreToolUse"][0]["hooks"][0]["command"]
  event = json.dumps({"tool_input": {"prompt": "allow p1"}})
  assert run_command(tool_hook, event).returncode == 2
  assert run_command(tool_hook, "{}").returncode == 0
  assert run_command(tool_hook, "not json").returncode == 2
  done = run_command(prompt_hook, json.dumps({"prompt": "allow p1"}))
  assert done.returncode == 0 and "p1: allow saved" in done.stdout
  # A failure must be reported without blocking the user's message.
  done = run_command(prompt_hook, "not json")
  assert done.returncode == 0 and "NOT recorded" in done.stdout


def test_setup_keeps_other_settings_and_can_be_undone(opted_in: Path) -> None:
  path = opted_in / ".claude/settings.local.json"
  path.parent.mkdir()
  mine = {
      "model": "opus",
      "permissions": {"allow": ["Bash(ls)"], "deny": ["Bash(curl *)"]},
      "hooks": {"UserPromptSubmit": [
          {"hooks": [{"type": "command", "command": "echo mine"}]}]},
  }
  path.write_text(json.dumps(mine))
  setup["apply"](opted_in, True)
  once = path.read_text()
  setup["apply"](opted_in, True)
  assert path.read_text() == once
  installed = json.loads(once)
  assert len(installed["hooks"]["UserPromptSubmit"]) == 2
  assert set(setup["DENY"]) < set(installed["permissions"]["deny"])
  setup["apply"](opted_in, False)
  assert json.loads(path.read_text()) == mine


def test_remove_leaves_no_empty_sections(opted_in: Path) -> None:
  path = setup["apply"](opted_in, True)
  setup["apply"](opted_in, False)
  assert json.loads(path.read_text()) == {}


@pytest.mark.parametrize("content", ["{", "[]", '{"hooks": []}'])
def test_setup_does_not_overwrite_unreadable_settings(
    opted_in: Path, content: str, capsys,
) -> None:
  path = opted_in / ".claude/settings.local.json"
  path.parent.mkdir()
  path.write_text(content)
  assert setup["main"]([str(opted_in), "install"]) == 2
  assert "Setup error" in capsys.readouterr().err
  assert path.read_text() == content


def test_setup_needs_opt_in_and_rejects_links(workspace: Path, capsys) -> None:
  assert setup["main"]([str(workspace), "install"]) == 2
  assert "opt in" in capsys.readouterr().err
  (workspace / ".egm").mkdir()
  (workspace / ".egm/roster.json").write_text("{}")
  (workspace / ".claude").symlink_to(workspace.parent)
  assert setup["main"]([str(workspace), "install"]) == 2
  assert "symbolic link" in capsys.readouterr().err
  assert not (workspace.parent / "settings.local.json").exists()


def local_settings(workspace: Path) -> dict:
  path = workspace / ".claude/settings.local.json"
  return json.loads(path.read_text())["permissions"]


@pytest.mark.parametrize("rule, expected", [
    ("command(npm test)", ["Bash(npm test *)"]),
    ("read_url(docs.python.org)", ["WebFetch(domain:docs.python.org)"]),
    ("mcp(linter/check)", ["mcp__linter__check"]),
    ("write_file(src/)", ["Edit(/src)", "Edit(/src/**)"]),
    ("read_file(/etc/hosts)", ["Read(//etc/hosts)", "Read(//etc/hosts/**)"]),
    ("read_file(~/notes)", ["Read(~/notes)", "Read(~/notes/**)"]),
])
def test_claude_code_rule_translation(rule: str, expected: list) -> None:
  assert module["claude_rules"](rule) == expected


def test_decisions_reach_claude_code_and_can_be_forgotten(
    opted_in: Path,
) -> None:
  path = opted_in / ".claude/settings.local.json"
  path.parent.mkdir()
  path.write_text(json.dumps({"permissions": {"allow": ["Bash(npm test *)"]}}))
  request(opted_in, "command(pytest)", "x")
  hook(opted_in, {"prompt": "allow p1 p3"})
  hook(opted_in, {"prompt": "deny p2"})
  rules = local_settings(opted_in)
  assert rules["allow"] == ["Bash(npm test *)", "Bash(pytest *)"]
  assert {"Bash(git diff *)", "Bash(git push *)"} <= set(rules["deny"])
  hook(opted_in, {"prompt": "forget p1 p2 p3"})
  rules = local_settings(opted_in)
  # The rule that the user added stays. Fixed denials stay too.
  assert rules["allow"] == ["Bash(npm test *)"]
  assert "Bash(git diff *)" not in rules["deny"]
  assert "Bash(rm *)" in rules["deny"]


def test_hook_reports_when_claude_code_is_not_updated(opted_in: Path) -> None:
  path = opted_in / ".claude/settings.local.json"
  path.parent.mkdir()
  path.write_text("{")
  output = hook(opted_in, {"prompt": "allow p1"})
  assert "p1: allow saved" in output and "NOT updated" in output
  assert path.read_text() == "{"


def test_a_saved_allow_is_checked_again(opted_in: Path) -> None:
  request(opted_in, "write_file(build)", "x")
  decide(opted_in, "p3", "allow")
  assert "write_file(build)" in module["effective"](opted_in)[0]
  (opted_in / "build").symlink_to(opted_in / ".git")
  assert "write_file(build)" not in module["effective"](opted_in)[0]


def test_setup_installs_and_removes_saved_rules(opted_in: Path) -> None:
  decide(opted_in, "p1", "allow")
  path = setup["apply"](opted_in, True)
  once = path.read_text()
  setup["apply"](opted_in, True)
  assert path.read_text() == once
  assert local_settings(opted_in)["allow"] == ["Bash(npm test *)"]
  setup["apply"](opted_in, False)
  assert json.loads(path.read_text()) == {}


def agy_path() -> Path:
  return Path.home() / ".gemini/antigravity-cli/settings.json"


def test_leftover_agy_rules_are_removed_and_other_changes_kept(
    workspace: Path, capsys,
) -> None:
  path = agy_path()
  path.parent.mkdir(parents=True)
  path.write_text(json.dumps({"permissions": {"deny": ["command(sudo)"]}}))
  path.chmod(0o640)
  # Enter without leaving, as if the process had been killed.
  stopped = module["agy_rules"](workspace, "read")
  stopped.__enter__()
  changed = json.loads(path.read_text())
  changed["model"] = "changed during the run"
  changed["permissions"]["allow"].append("command(mine)")
  path.write_text(json.dumps(changed))
  # A killed process releases its lock. A new lock file stands in for that here.
  (Path.home() / ".egm/agy/lock").unlink()
  assert main([str(workspace), "restore-agy"]) == 0
  assert json.loads(path.read_text()) == {
      "model": "changed during the run",
      "permissions": {"deny": ["command(sudo)"], "allow": ["command(mine)"]},
  }
  assert path.stat().st_mode & 0o777 == 0o640


def test_linked_agy_settings_stay_a_link(workspace: Path) -> None:
  real = workspace.parent / "dotfiles.json"
  real.write_text("{}")
  agy_path().parent.mkdir(parents=True)
  agy_path().symlink_to(real)
  with module["agy_rules"](workspace, "read"):
    assert "command(rm)" in real.read_text()
  assert agy_path().is_symlink() and json.loads(real.read_text()) == {}


@pytest.mark.parametrize("mode", ["hook", "guard"])
def test_a_moved_plugin_does_not_block_claude_code(
    workspace: Path, monkeypatch, mode: str,
) -> None:
  gone = workspace.parent / "old version's folder/external_goldfish/permissions.py"
  hook_command = setup["hook_command"]
  monkeypatch.setitem(hook_command.__globals__, "SCRIPT", gone)
  command = hook_command(workspace, mode)
  done = run_command(command, json.dumps({"prompt": "hello"}))
  assert done.returncode == 0 and "inactive" in done.stdout
  # A later install must still recognize and replace the old entry.
  assert setup["is_ours"]({"command": command})
