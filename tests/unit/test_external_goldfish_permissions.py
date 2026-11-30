# SPDX-License-Identifier: Apache-2.0

"""Exercise saved permission decisions and the rules that can be allowed."""

from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/permissions.py"))
problem, request, decide = module["problem"], module["request"], module["decide"]
load, store_path, main = module["load"], module["store_path"], module["main"]
Error = module["PermissionStoreError"]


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
