# SPDX-License-Identifier: Apache-2.0

"""Exercise writing runs: spec approval, one writer, and code review rules."""

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/dispatch.py"))
run, main, command = module["run"], module["main"], module["command"]
Refused, one_writer = module["Refused"], module["one_writer"]
permissions = run.__globals__["permissions"]

TOOL = """#!{python}
import json, os, pathlib, subprocess, sys
log = pathlib.Path(os.environ["FAKE_LOG"])
calls = json.loads(log.read_text()) if log.exists() else []
calls.append(sys.argv[1])
log.write_text(json.dumps(calls))
pathlib.Path("code.py").write_text("partial or complete")
if os.environ.get("FAKE_MODE") == "commit":
  subprocess.run(["git", "-c", "user.name=x", "-c", "user.email=x@x", "commit",
                  "--allow-empty", "-qm", "by goldfish"], check=True)
if os.environ.get("FAKE_MODE") == "fail":
  sys.exit(1)
print("STATUS: done")
"""


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
  """Return (workspace, writer entry, read_calls) with a fake writing tool."""
  monkeypatch.setenv("HOME", str(tmp_path / "home"))
  monkeypatch.setenv("FAKE_LOG", str(tmp_path / "calls.json"))
  workspace = tmp_path / "workspace"
  (workspace / "docs").mkdir(parents=True)
  (workspace / "docs/spec.md").write_text("Add the greeting")
  tool = tmp_path / "tool"
  tool.write_text(TOOL.format(python=sys.executable))
  tool.chmod(0o755)
  writer = {"cli": "custom", "tool": "mine", "model": "m", "access": "write",
            "family": "openai", "expertise": "x",
            "argv": [str(tool), "{prompt}"]}
  log = tmp_path / "calls.json"
  return workspace, writer, (
      lambda: json.loads(log.read_text()) if log.exists() else [])


def start(workspace: Path, writer: dict, spec: str | None = "docs/spec.md"):
  return run("writer", writer, workspace, "Do task 1", spec=spec)


def approve(workspace: Path, writer: dict) -> None:
  with pytest.raises(Refused, match="not approved") as refusal:
    start(workspace, writer)
  rule_id = str(refusal.value).split("PENDING ")[1].split(":")[0]
  output = permissions.hook(workspace, {"prompt": f"allow {rule_id}"})
  assert output == ""  # No roster file yet, so the hook stays off.
  (workspace / ".egm").mkdir(exist_ok=True)
  (workspace / ".egm/roster.json").write_text('{"goldfish": {}}')
  assert "allow saved" in permissions.hook(workspace,
                                           {"prompt": f"allow {rule_id}"})


def test_a_writer_needs_a_spec_and_approval(project) -> None:
  workspace, writer, calls = project
  with pytest.raises(Refused, match="needs --spec"):
    start(workspace, writer, spec=None)
  with pytest.raises(Refused, match="PENDING p1: implement\\(docs/spec.md#"):
    start(workspace, writer)
  assert calls() == [] and not (workspace / "code.py").exists()


def test_an_approved_spec_is_sent_to_the_writer(project) -> None:
  workspace, writer, calls = project
  approve(workspace, writer)
  completed, record = start(workspace, writer)
  assert completed
  [prompt] = calls()
  assert "## Approved spec\n\nAdd the greeting" in prompt
  assert "Do not commit" in prompt and "- command(git push)" in prompt
  assert "implement(" not in prompt
  text = record.read_text()
  assert "Access: write" in text and "Approved spec: implement(docs/spec" in text


def test_a_changed_spec_needs_new_approval(project) -> None:
  workspace, writer, calls = project
  approve(workspace, writer)
  (workspace / "docs/spec.md").write_text("Delete the database")
  with pytest.raises(Refused, match="not approved"):
    start(workspace, writer)
  assert calls() == []
  # The old approval cannot be given again for the new text.
  assert "NOT saved, the spec has changed" in permissions.decide(
      workspace, "p1", "allow")


def test_a_denied_spec_stays_denied(project) -> None:
  workspace, writer, _ = project
  with pytest.raises(Refused):
    start(workspace, writer)
  permissions.decide(workspace, "p1", "deny")
  with pytest.raises(Refused, match="DENY"):
    start(workspace, writer)


@pytest.mark.parametrize("spec", [
    "../outside.md", "gone.md", "docs", ".egm/spec.md",
])
def test_the_spec_must_be_a_project_file(project, spec: str) -> None:
  workspace, writer, _ = project
  (workspace.parent / "outside.md").write_text("x")
  (workspace / ".egm").mkdir()
  (workspace / ".egm/spec.md").write_text("x")
  with pytest.raises(permissions.PermissionStoreError):
    start(workspace, writer, spec=spec)


def test_approvals_stay_out_of_other_tools(project) -> None:
  workspace, writer, _ = project
  approve(workspace, writer)
  permissions.sync_claude(workspace)
  settings = (workspace / ".claude/settings.local.json").read_text()
  assert "implement" not in settings and "spec" not in settings
  assert not any("implement" in r for r in permissions.effective(workspace)[0])


def test_a_failed_writer_is_not_retried(project, monkeypatch) -> None:
  workspace, writer, calls = project
  approve(workspace, writer)
  monkeypatch.setenv("FAKE_MODE", "fail")
  completed, record = start(workspace, writer)
  assert not completed and len(calls()) == 1
  assert "failed (check the working tree" in record.read_text()


def test_a_missing_writer_is_not_run(project) -> None:
  workspace, writer, _ = project
  approve(workspace, writer)
  writer = writer | {"argv": ["no-such-tool", "{prompt}"]}
  assert "Status: not run" in start(workspace, writer)[1].read_text()


def test_only_one_writer_runs_at_a_time(project) -> None:
  workspace, writer, calls = project
  approve(workspace, writer)
  with one_writer(workspace):
    with pytest.raises(Refused, match="another writer"):
      start(workspace, writer)
  assert calls() == []
  assert start(workspace, writer)[0]


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
@pytest.mark.parametrize("mode, reported", [("commit", True), ("ok", False)])
def test_a_commit_by_a_writer_is_reported(
    project, monkeypatch, mode: str, reported: bool,
) -> None:
  workspace, writer, _ = project
  git = ["git", "-C", str(workspace), "-c", "user.name=x", "-c",
         "user.email=x@x"]
  subprocess.run([*git, "init", "-q"], check=True)
  subprocess.run([*git, "commit", "--allow-empty", "-qm", "start"], check=True)
  approve(workspace, writer)
  monkeypatch.setenv("FAKE_MODE", mode)
  monkeypatch.setenv("PATH", os.environ["PATH"])
  text = start(workspace, writer)[1].read_text()
  assert ("Git commits or branches changed" in text) == reported


def test_codex_writer_stays_in_the_workspace_sandbox(tmp_path: Path) -> None:
  writer = {"cli": "codex", "model": "m", "access": "write"}
  args, _ = command(writer, tmp_path, "task", tmp_path / "o")
  assert args[args.index("-s") + 1] == "workspace-write"
  assert "sandbox_workspace_write.network_access=false" in args
  assert "project_doc_max_bytes=0" not in args
  assert not any("bypass" in a or "danger" in a for a in args)


def test_agy_writer_accepts_edits_without_skipping_permissions(
    tmp_path: Path,
) -> None:
  writer = {"cli": "agy", "model": "m", "access": "write"}
  args, _ = command(writer, tmp_path, "task", tmp_path / "o")
  assert args[args.index("--mode") + 1] == "accept-edits"
  assert "--sandbox" in args
  assert "--dangerously-skip-permissions" not in args


@pytest.mark.parametrize("reviewer, writer, message", [
    ("gpt-reviewer", "gpt-implementer", "family other than"),
    ("gemini-analyst", "gpt-reviewer", "not a Goldfish with write"),
    ("gemini-analyst", "nobody", "not a Goldfish with write"),
    ("gpt-implementer", "gpt-implementer", "must have read access"),
])
def test_code_review_needs_another_family(
    project, capsys, reviewer: str, writer: str, message: str,
) -> None:
  workspace, _, _ = project
  (workspace / ".egm").mkdir()
  (workspace / ".egm/roster.json").write_text('{"goldfish": {}}')
  brief = workspace / "brief.md"
  brief.write_text("Review")
  assert main([str(workspace), "run", reviewer, str(brief),
               "--review-of", writer]) == 2
  assert message in capsys.readouterr().err


@pytest.mark.parametrize("extra", [
    ["--spec"], ["--other", "x"], ["--spec", "a", "--spec", "b"],
])
def test_unknown_options_are_rejected(project, extra: list) -> None:
  workspace, _, _ = project
  assert main([str(workspace), "run", "gpt-implementer", "brief", *extra]) == 2
