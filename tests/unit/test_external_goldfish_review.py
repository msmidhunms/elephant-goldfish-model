# SPDX-License-Identifier: Apache-2.0

"""Exercise external persona reviews without running any model."""

import json
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/review.py"))
PERSONAS, brief, check = module["PERSONAS"], module["brief"], module["check"]
main, dispatch = module["main"], module["dispatch"]


@pytest.fixture(autouse=True)
def private_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
  """Keep runs away from the real permission store and agy settings."""
  monkeypatch.setenv("HOME", str(tmp_path / "home"))
  return tmp_path / "home"


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
  root = (tmp_path / "workspace").resolve()
  (root / ".egm").mkdir(parents=True)
  (root / ".egm/roster.json").write_text('{"goldfish": {}}')
  (root / "design.md").write_text("one\ntwo\nthree\n")
  (root / "notes.md").write_text("context")
  return root


@pytest.fixture
def runs(monkeypatch: pytest.MonkeyPatch) -> dict:
  """Replace one model attempt; `replies` maps a Goldfish CLI to its report."""
  state = {"prompts": [], "replies": {"codex": "Finding", "agy": "Finding"}}

  def attempt(goldfish, workspace, prompt, timeout):
    state["prompts"].append(prompt)
    return state["replies"][goldfish["cli"]], "", ""

  # dispatch.run looks these up in its own module globals.
  monkeypatch.setitem(dispatch.run.__globals__, "attempt", attempt)
  monkeypatch.setattr(dispatch.shutil, "which", lambda name: name)
  return state


def request(workspace: Path, *extra: str) -> list:
  return [str(workspace), "design.md", *extra]


def test_personas_match_bundled_files() -> None:
  for persona, standard in PERSONAS.items():
    text = brief(persona, "design.md", "the full file", [])
    assert "# Core Mandates" in text and "\nlicense:" not in text
    assert ("## Target Standard" in text) == (standard is not None)
  orchestrators = {"bootstrap_orchestrator", "synthesizer"}
  bundled = {p.stem for p in (ROOT / "agents").glob("*.md")}
  assert set(PERSONAS) == bundled - orchestrators


def test_comprehension_gets_no_context_or_standard() -> None:
  text = brief("comprehension", "design.md", "the full file", ["notes.md"])
  assert "notes.md" not in text and "## Target Standard" not in text
  assert "Read only the target document" in text
  assert "- notes.md" in brief("style", "design.md", "x", ["notes.md"])


def test_only_code_reviewers_may_search() -> None:
  for persona in PERSONAS:
    allowed = "You may search" in brief(persona, "d.md", "x", [])
    assert allowed == (persona in ("codebase_details", "zoom_out"))


def test_each_reviewer_gets_its_own_brief_and_report(
    workspace: Path, runs: dict, capsys,
) -> None:
  assert main(request(
      workspace, "--reviewer", "design_critic=gemini-analyst",
      "--reviewer", "style=gpt-reviewer", "--lines", "1-2",
      "--context", "notes.md")) == 0
  first, second = runs["prompts"]
  assert "Design Critic Goldfish" in first and "Style Goldfish" not in first
  assert "Style Goldfish" in second and "Design Critic Goldfish" not in second
  assert "Scope: lines 1 to 2" in first
  summary = Path(capsys.readouterr().out.split("Summary: ")[1].strip())
  text = summary.read_text()
  assert "| design_critic | gemini-analyst | google | completed |" in text
  assert "Failed Reviewers" not in text


def test_incomplete_review_is_retried_then_not_run(
    workspace: Path, runs: dict, capsys,
) -> None:
  runs["replies"]["agy"] = "**INCOMPLETE**: cannot read design.md"
  assert main(request(
      workspace, "--reviewer", "design_critic=gemini-analyst",
      "--reviewer", "style=gpt-reviewer")) == 1
  assert len(runs["prompts"]) == 3
  summary = Path(capsys.readouterr().out.split("Summary: ")[1].strip())
  assert "**Failed Reviewers:** design_critic: not run." in summary.read_text()
  [record] = summary.parent.glob("*-gemini-analyst-*.md")
  assert "Status: not run" in record.read_text()
  assert "## Report" not in record.read_text()


def test_check_only_looks_at_the_start() -> None:
  assert check("# Incomplete review") == "incomplete review"
  assert check("Finding: the plan is incomplete") == ""


@pytest.mark.parametrize("extra, message", [
    (["--reviewer", "synthesizer=gpt-reviewer"], "unknown persona"),
    (["--reviewer", "style=nobody"], "unknown Goldfish"),
    (["--reviewer", "style=gpt-reviewer", "--reviewer", "style=gemini-analyst"],
     "more than once"),
    (["--reviewer", "style=gpt-reviewer", "--lines", "2-9"], "within 1-3"),
    (["--reviewer", "style=gpt-reviewer", "--lines", "x"], "within 1-3"),
    (["--reviewer", "style=gpt-reviewer", "--context", "../x"], "inside"),
    (["--reviewer", "style=gpt-reviewer", "--context", "gone"], "not found"),
    (["--reviewer", "style=gpt-reviewer", "--context", ".egm"], "not review"),
])
def test_invalid_request_runs_nothing(
    workspace: Path, runs: dict, capsys, extra: list, message: str,
) -> None:
  assert main(request(workspace, *extra)) == 2
  assert message in capsys.readouterr().err and runs["prompts"] == []


def test_link_out_of_the_workspace_and_writer_are_rejected(
    workspace: Path, runs: dict, capsys,
) -> None:
  outside = workspace.parent / "secret.md"
  outside.write_text("x")
  (workspace / "link.md").symlink_to(outside)
  assert main([str(workspace), "link.md", "--reviewer", "style=gpt-reviewer"]) == 2
  writer = {"cli": "codex", "family": "openai", "model": "m",
            "access": "write", "expertise": "Code"}
  (workspace / ".egm/roster.json").write_text(
      json.dumps({"goldfish": {"writer": writer}}))
  assert main(request(workspace, "--reviewer", "style=writer")) == 2
  assert "read access" in capsys.readouterr().err and runs["prompts"] == []
  (workspace / ".egm/roster.json").unlink()
  assert main(request(workspace, "--reviewer", "style=gpt-reviewer")) == 2
  assert "are off" in capsys.readouterr().err
