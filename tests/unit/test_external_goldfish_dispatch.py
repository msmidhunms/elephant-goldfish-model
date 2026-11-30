# SPDX-License-Identifier: Apache-2.0

"""Exercise external Goldfish runs with fake command-line programs."""

import json
import os
from pathlib import Path
import runpy
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/dispatch.py"))
main, run, command = module["main"], module["run"], module["command"]
dispatch_globals = run.__globals__

# Records each call, then behaves as the test asks.
FAKE = """#!{python}
import json, os, pathlib, sys, time
args = sys.argv[1:]
log = pathlib.Path(os.environ["FAKE_LOG"])
calls = json.loads(log.read_text()) if log.exists() else []
codex = pathlib.Path(sys.argv[0]).name == "codex"
calls.append({{"args": args, "stdin": sys.stdin.read(), "cwd": os.getcwd(),
              "keys": sorted(k for k in os.environ if k.endswith("API_KEY"))}})
settings = pathlib.Path.home() / ".gemini/antigravity-cli/settings.json"
if settings.exists():
  calls[-1]["settings"] = json.loads(settings.read_text())
log.write_text(json.dumps(calls))
mode = os.environ.get("FAKE_MODE", "ok")
if mode == "hang":
  time.sleep(30)
if mode == "fail" or (mode == "flaky" and len(calls) == 1):
  if codex:
    pathlib.Path(args[args.index("-o") + 1]).write_text("partial")
  sys.exit(3)
if mode == "denied":
  print("denied: command(npm test)", file=sys.stderr)
if mode != "empty":
  if codex:
    pathlib.Path(args[args.index("-o") + 1]).write_text("codex finding")
  else:
    print("agy finding")
"""

GOLDFISH = {
    cli: {"cli": cli, "family": family, "model": "some-model",
          "access": "read", "expertise": "Reviews"}
    for cli, family in (("codex", "openai"), ("agy", "google"))
}


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  """Keep runs away from the real permission store and agy settings."""
  monkeypatch.setenv("HOME", str(tmp_path / "home"))
  return tmp_path / "home"


@pytest.fixture
def fake(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
  """Put only the fake tools on PATH and return (workspace, read_calls)."""
  tools, workspace = tmp_path / "bin", tmp_path / "workspace"
  tools.mkdir()
  workspace.mkdir()
  for name in GOLDFISH:
    (tools / name).write_text(FAKE.format(python=sys.executable))
    (tools / name).chmod(0o755)
  log = tmp_path / "calls.json"
  monkeypatch.setenv("PATH", str(tools))
  monkeypatch.setenv("FAKE_LOG", str(log))
  return workspace, lambda: json.loads(log.read_text()) if log.exists() else []


def test_codex_runs_new_and_read_only(tmp_path: Path) -> None:
  args, stdin = command(GOLDFISH["codex"], tmp_path, "task", tmp_path / "o")
  assert args[:3] == ["codex", "exec", "--ephemeral"]
  assert args[args.index("-s") + 1] == "read-only"
  assert stdin == "task" and "resume" not in args


def test_agy_runs_new_in_plan_mode(tmp_path: Path) -> None:
  args, stdin = command(GOLDFISH["agy"], tmp_path, "task", tmp_path / "o")
  assert args[args.index("--mode") + 1] == "plan"
  assert "--sandbox" in args and stdin is None
  assert not {"--continue", "-c", "--conversation",
              "--dangerously-skip-permissions"} & set(args)


@pytest.mark.parametrize("cli", GOLDFISH)
def test_completed_run_writes_a_report(fake, monkeypatch, cli: str) -> None:
  workspace, calls = fake
  for key in module["API_KEYS"]:
    monkeypatch.setenv(key, "secret")
  completed, path = run(cli, GOLDFISH[cli], workspace, "Review it")
  text = path.read_text()
  assert completed and f"{cli} finding" in text
  assert "Status: completed" in text and "Model requested: some-model" in text
  assert "Isolation limits:" in text
  assert path.parent == workspace / ".egm/runs"
  assert (path.parent / ".gitignore").read_text() == "*\n"
  [call] = calls()
  assert call["keys"] == [] and call["cwd"] == os.path.realpath(workspace)
  sent = call["stdin"] if cli == "codex" else call["args"][1]
  assert sent.startswith("Review it\n") and "Do not change files" in sent


@pytest.mark.parametrize("cli", GOLDFISH)
@pytest.mark.parametrize("mode, reason", [
    ("fail", "exit code 3"), ("empty", "empty report")])
def test_two_failures_are_recorded_as_not_run(
    fake, monkeypatch, cli: str, mode: str, reason: str,
) -> None:
  workspace, calls = fake
  monkeypatch.setenv("FAKE_MODE", mode)
  completed, path = run(cli, GOLDFISH[cli], workspace, "Review it")
  text = path.read_text()
  assert not completed and "Status: not run" in text
  assert f"{reason}; {reason}" in text and "## Report" not in text
  assert "partial" not in text and len(calls()) == 2


def test_one_retry_can_succeed(fake, monkeypatch) -> None:
  workspace, calls = fake
  monkeypatch.setenv("FAKE_MODE", "flaky")
  completed, path = run("codex", GOLDFISH["codex"], workspace, "Review it")
  assert completed and "Failed attempts: exit code 3" in path.read_text()
  assert len(calls()) == 2


def test_timeout_is_recorded(fake, monkeypatch) -> None:
  workspace, _ = fake
  monkeypatch.setenv("FAKE_MODE", "hang")
  completed, path = run("agy", GOLDFISH["agy"], workspace, "x", timeout=0.2)
  assert not completed and "timed out; timed out" in path.read_text()


def test_tool_messages_are_kept_on_success(fake, monkeypatch) -> None:
  workspace, _ = fake
  monkeypatch.setenv("FAKE_MODE", "denied")
  completed, path = run("agy", GOLDFISH["agy"], workspace, "x")
  assert completed and "    denied: command(npm test)" in path.read_text()


def test_missing_tool_is_not_run(fake, monkeypatch, tmp_path: Path) -> None:
  workspace, calls = fake
  monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
  completed, path = run("agy", GOLDFISH["agy"], workspace, "x")
  assert not completed and "not installed" in path.read_text()
  assert calls() == []


def test_command_line_checks_before_running(fake, capsys) -> None:
  workspace, calls = fake
  brief = workspace / "brief.md"
  brief.write_text("Review it")
  request = [str(workspace), "run", "gpt-reviewer", str(brief)]
  assert main(request) == 2 and "are off" in capsys.readouterr().err
  config = workspace / ".egm/roster.json"
  config.parent.mkdir()
  writer = GOLDFISH["codex"] | {"access": "write"}
  config.write_text(json.dumps({"goldfish": {"writer": writer}}))
  assert main([str(workspace), "run", "writer", str(brief)]) == 2
  assert "needs --spec" in capsys.readouterr().err
  assert main([str(workspace), "run", "nobody", str(brief)]) == 2
  assert main([*request[:3], str(workspace / "missing.md")]) == 2
  assert main([str(workspace)]) == 2
  brief.write_text(" ")
  assert main(request) == 2
  assert calls() == []
  brief.write_text("Review it")
  capsys.readouterr()
  assert main([str(workspace), "list"]) == 0
  assert "writer" in capsys.readouterr().out
  assert main(request) == 0
  assert capsys.readouterr().out.startswith("completed: ")


def test_codex_local_provider_stays_read_only(tmp_path: Path) -> None:
  local = GOLDFISH["codex"] | {"local_provider": "ollama"}
  args, _ = command(local, tmp_path, "task", tmp_path / "o")
  assert args[args.index("--local-provider") + 1] == "ollama"
  assert "--oss" in args and args[args.index("-s") + 1] == "read-only"


def test_custom_tool_gets_the_prompt_unchanged(fake) -> None:
  workspace, calls = fake
  (workspace.parent / "bin/codex").rename(workspace.parent / "bin/other-tool")
  custom = GOLDFISH["agy"] | {
      "cli": "custom", "tool": "mine",
      "argv": ["other-tool", "--model={model}", "{prompt}"]}
  completed, path = run("oss", custom, workspace, "Keep {model} as text")
  [call] = calls()
  assert call["args"][0] == "--model=some-model"
  assert call["args"][1].startswith("Keep {model} as text\n")
  text = path.read_text()
  assert completed and "Tool: custom (mine)" in text
  assert "does not enforce" in text and "agy finding" in text


def test_missing_custom_program_is_not_run(fake) -> None:
  workspace, _ = fake
  custom = GOLDFISH["agy"] | {"cli": "custom", "tool": "mine",
                              "argv": ["absent-tool", "{prompt}"]}
  completed, path = run("oss", custom, workspace, "x")
  assert not completed and "absent-tool is not installed" in path.read_text()


def saved_rules(workspace: Path) -> None:
  permissions = dispatch_globals["permissions"]
  for rule, verb in (("command(npm test)", "allow"),
                     ("write_file(src)", "allow"),
                     ("command(docker run)", "deny")):
    message = permissions.request(workspace, rule, "x")[1]
    permissions.decide(workspace, message.split()[1].rstrip(":"), verb)


def agy_file(home: Path) -> Path:
  return home / ".gemini/antigravity-cli/settings.json"


@pytest.mark.parametrize("mode", ["ok", "fail"])
def test_agy_gets_rules_only_during_the_run(
    fake, private_home: Path, monkeypatch, mode: str,
) -> None:
  workspace, calls = fake
  saved_rules(workspace)
  path = agy_file(private_home)
  path.parent.mkdir(parents=True)
  mine = {"model": "x", "permissions": {"allow": ["command(ls)"]}}
  path.write_text(json.dumps(mine))
  monkeypatch.setenv("FAKE_MODE", mode)
  run("agy", GOLDFISH["agy"], workspace, "x")
  during = calls()[0]["settings"]["permissions"]
  # A read-only reviewer never receives permission to write.
  assert during["allow"] == ["command(ls)", "command(npm test)"]
  assert {"command(rm)", "command(docker run)"} <= set(during["deny"])
  assert json.loads(path.read_text()) == mine


def test_codex_leaves_agy_settings_alone(fake, private_home: Path) -> None:
  workspace, _ = fake
  assert run("codex", GOLDFISH["codex"], workspace, "x")[0]
  assert not agy_file(private_home).exists()


def test_new_agy_settings_file_is_removed_again(
    fake, private_home: Path,
) -> None:
  workspace, calls = fake
  assert run("agy", GOLDFISH["agy"], workspace, "x")[0]
  assert "command(sudo)" in calls()[0]["settings"]["permissions"]["deny"]
  assert not agy_file(private_home).exists()


def test_unreadable_agy_settings_stop_the_run(
    fake, private_home: Path,
) -> None:
  workspace, calls = fake
  path = agy_file(private_home)
  path.parent.mkdir(parents=True)
  path.write_text("{")
  completed, record = run("agy", GOLDFISH["agy"], workspace, "x")
  assert not completed and calls() == []
  assert "permission rules:" in record.read_text()
  assert path.read_text() == "{"


@pytest.mark.parametrize("cli", ["agy", "custom"])
def test_damaged_store_stops_the_run(fake, tmp_path: Path, cli: str) -> None:
  workspace, calls = fake
  store = dispatch_globals["permissions"].store_path(workspace)
  store.parent.mkdir(parents=True)
  store.write_text("{")
  goldfish = GOLDFISH["agy"] | ({} if cli == "agy" else {
      "cli": "custom", "tool": "mine",
      "argv": [str(tmp_path / "bin/agy"), "{prompt}"]})
  assert not run(cli, goldfish, workspace, "x")[0]
  assert calls() == []


def test_custom_tool_is_told_the_denied_actions(fake, tmp_path: Path) -> None:
  workspace, calls = fake
  saved_rules(workspace)
  custom = GOLDFISH["agy"] | {"cli": "custom", "tool": "mine",
                              "argv": [str(tmp_path / "bin/agy"), "{prompt}"]}
  assert run("mine", custom, workspace, "x")[0]
  prompt = calls()[0]["args"][0]
  assert "- command(docker run)" in prompt and "- command(rm)" in prompt
