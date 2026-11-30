# SPDX-License-Identifier: Apache-2.0

"""Exercise external Goldfish opt-in, overrides, and roster validation."""

import json
from pathlib import Path
import runpy

import pytest

ROOT = Path(__file__).resolve().parents[2]
module = runpy.run_path(str(ROOT / "external_goldfish/roster.py"))
load, describe, main = module["load"], module["describe"], module["main"]
RosterError = module["RosterError"]

ENTRY = {"cli": "codex", "family": "openai", "model": "some-model",
         "access": "read", "expertise": "Reviews"}


def opt_in(workspace: Path, content: object) -> Path:
  path = workspace / ".egm/roster.json"
  path.parent.mkdir(exist_ok=True)
  text = content if isinstance(content, str) else json.dumps(content)
  path.write_text(text, encoding="utf-8")
  return workspace


def test_workspace_without_a_roster_is_off(tmp_path: Path) -> None:
  assert load(tmp_path) is None


def test_empty_project_roster_keeps_the_read_only_defaults(tmp_path: Path) -> None:
  roster = load(opt_in(tmp_path, {"goldfish": {}}))
  assert sorted(roster) == ["gemini-analyst", "gpt-reviewer"]
  assert {g["access"] for g in roster.values()} == {"read"}


def test_project_entries_add_replace_and_remove(tmp_path: Path) -> None:
  roster = load(opt_in(tmp_path, {"goldfish": {
      "extra": ENTRY, "gpt-reviewer": ENTRY, "gemini-analyst": None}}))
  assert roster == {"extra": ENTRY, "gpt-reviewer": ENTRY}


@pytest.mark.parametrize("change, message", [
    ({"cli": "bash"}, "cli must be"),
    ({"access": "admin"}, "access must be"),
    ({"model": "--yolo"}, "invalid model"),
    ({"model": "a b"}, "invalid model"),
    ({"family": "Open AI"}, "invalid family"),
    ({"expertise": "  "}, "non-empty"),
    ({"model": 5}, "non-empty"),
    ({"argv": "x"}, "exactly these fields"),
])
def test_invalid_entry_is_rejected(
    tmp_path: Path, change: dict, message: str,
) -> None:
  opt_in(tmp_path, {"goldfish": {"extra": ENTRY | change}})
  with pytest.raises(RosterError, match=message):
    load(tmp_path)


@pytest.mark.parametrize("content, message", [
    ("{", "roster.json"),
    ("[]", "expected only"),
    ({"goldfish": []}, "expected only"),
    ({"goldfish": {}, "other": 1}, "expected only"),
    ('{"goldfish": {"a": null, "a": null}}', "duplicate keys"),
    ({"goldfish": {"missing": None}}, "unknown Goldfish"),
    ({"goldfish": {"Bad Name": ENTRY}}, "lowercase"),
    ({"goldfish": {"gpt-reviewer": None, "gemini-analyst": None}}, "no Goldfish"),
])
def test_invalid_file_is_rejected(
    tmp_path: Path, content: object, message: str,
) -> None:
  opt_in(tmp_path, content)
  with pytest.raises(RosterError, match=message):
    load(tmp_path)


def test_dangling_symlink_fails_instead_of_opting_out(tmp_path: Path) -> None:
  (tmp_path / ".egm").mkdir()
  (tmp_path / ".egm/roster.json").symlink_to(tmp_path / "gone.json")
  with pytest.raises(RosterError):
    load(tmp_path)


def test_description_keeps_each_goldfish_on_one_line() -> None:
  assert describe({"a": ENTRY | {"expertise": "Reviews\nplans"}}) == (
      "a [codex:some-model, openai, read] - Reviews plans")


def test_command_reports_off_listing_and_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture,
) -> None:
  assert main([str(tmp_path)]) == 0
  assert "are off" in capsys.readouterr().out
  assert main([str(opt_in(tmp_path, {"goldfish": {}}))]) == 0
  assert "gpt-reviewer" in capsys.readouterr().out
  assert main([str(opt_in(tmp_path, "{"))]) == 1
  assert "Invalid roster" in capsys.readouterr().err
  assert main([]) == 2
