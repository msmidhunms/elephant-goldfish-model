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


def test_empty_project_roster_keeps_the_defaults(tmp_path: Path) -> None:
  roster = load(opt_in(tmp_path, {"goldfish": {}}))
  assert sorted(roster) == ["gemini-analyst", "gpt-implementer", "gpt-reviewer"]
  writers = [n for n, g in roster.items() if g["access"] == "write"]
  assert writers == ["gpt-implementer"]


def test_project_entries_add_replace_and_remove(tmp_path: Path) -> None:
  roster = load(opt_in(tmp_path, {"goldfish": {
      "extra": ENTRY, "gpt-reviewer": ENTRY, "gemini-analyst": None,
      "gpt-implementer": None}}))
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
    ({"goldfish": {"gpt-reviewer": None, "gemini-analyst": None,
                   "gpt-implementer": None}}, "no Goldfish"),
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


CUSTOM = ENTRY | {"cli": "custom", "tool": "mine"}
ARGV = ["some-tool", "--model={model}", "{prompt}"]


def tools_file(folder: Path, argv: object) -> Path:
  path = folder / "tools.json"
  path.write_text(json.dumps({"tools": {"mine": {"argv": argv}}}))
  return path


def workspace_with(tmp_path: Path, entry: dict) -> Path:
  (tmp_path / "workspace").mkdir()
  return opt_in(tmp_path / "workspace", {"goldfish": {"extra": entry}})


def test_custom_command_comes_from_the_user_file(tmp_path: Path) -> None:
  workspace = workspace_with(tmp_path, CUSTOM)
  roster = load(workspace, tools=tools_file(tmp_path, ARGV))
  assert roster["extra"]["argv"] == ARGV
  assert "[custom/mine:some-model" in describe(roster)


def test_user_tools_file_is_in_the_home_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
  monkeypatch.setenv("HOME", str(tmp_path))
  (tmp_path / ".egm").mkdir()
  tools_file(tmp_path / ".egm", ARGV)
  assert load(workspace_with(tmp_path, CUSTOM))["extra"]["argv"] == ARGV


def test_workspace_cannot_define_a_command(tmp_path: Path) -> None:
  workspace = workspace_with(tmp_path, CUSTOM | {"argv": ["sh", "{prompt}"]})
  with pytest.raises(RosterError, match="exactly these fields"):
    load(workspace, tools=tools_file(tmp_path, ARGV))


def test_tools_file_inside_the_workspace_is_rejected(tmp_path: Path) -> None:
  workspace = workspace_with(tmp_path, CUSTOM)
  with pytest.raises(RosterError, match="outside the workspace"):
    load(workspace, tools=tools_file(workspace, ARGV))


@pytest.mark.parametrize("argv, message", [
    ("some-tool {prompt}", "list of non-empty text"),
    ([], "list of non-empty text"),
    (["some-tool", 1, "{prompt}"], "list of non-empty text"),
    (["./some-tool", "{prompt}"], "absolute path"),
    (["{prompt}"], "absolute path"),
    (["some-tool"], "separate"),
    (["some-tool", "--p={prompt}"], "separate"),
    (["some-tool", "{prompt}", "{prompt}"], "separate"),
])
def test_unsafe_custom_command_is_rejected(
    tmp_path: Path, argv: object, message: str,
) -> None:
  workspace = workspace_with(tmp_path, CUSTOM)
  with pytest.raises(RosterError, match=message):
    load(workspace, tools=tools_file(tmp_path, argv))


def test_unknown_tool_and_missing_file_are_rejected(tmp_path: Path) -> None:
  workspace = workspace_with(tmp_path, CUSTOM | {"tool": "other"})
  with pytest.raises(RosterError, match="tools.json"):
    load(workspace, tools=tmp_path / "tools.json")
  with pytest.raises(RosterError, match="unknown tool"):
    load(workspace, tools=tools_file(tmp_path, ARGV))


def test_local_provider_is_limited_to_codex(tmp_path: Path) -> None:
  local = ENTRY | {"local_provider": "ollama"}
  roster = load(opt_in(tmp_path, {"goldfish": {"extra": local}}))
  assert "[codex/ollama:" in describe(roster)
  for change, message in (({"local_provider": "remote"}, "must be one of"),
                          ({"cli": "agy"}, "exactly these fields")):
    opt_in(tmp_path, {"goldfish": {"extra": local | change}})
    with pytest.raises(RosterError, match=message):
      load(tmp_path)
