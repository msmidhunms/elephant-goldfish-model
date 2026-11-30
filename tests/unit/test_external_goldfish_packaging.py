# SPDX-License-Identifier: Apache-2.0

"""Check that the Claude package can run External Goldfish."""

import json
from pathlib import Path
import runpy
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
pack = runpy.run_path(str(ROOT / "scripts/pack_plugin.py"))
build = pack["build"]


def test_every_runtime_file_is_required() -> None:
  files = {f"external_goldfish/{p.name}"
           for p in (ROOT / "external_goldfish").iterdir() if p.is_file()}
  assert set(pack["REQUIRED_HOST"]["claude"]) == files


def test_other_packages_get_no_external_goldfish_code(tmp_path: Path) -> None:
  folder, _ = build(ROOT, "openai", tmp_path / "out")
  assert not (folder / "external_goldfish").exists()


def script(folder: Path, name: str, *args: str, home: Path):
  return subprocess.run(
      [sys.executable, str(folder / "external_goldfish" / name), *args],
      capture_output=True, text=True, check=False, cwd=home,
      env={"HOME": str(home), "PATH": ""})


def test_packaged_scripts_run_from_the_package(tmp_path: Path) -> None:
  folder, _ = build(ROOT, "claude", tmp_path / "out")
  home, workspace = tmp_path / "home", tmp_path / "project"
  home.mkdir()
  (workspace / ".egm").mkdir(parents=True)
  (workspace / ".egm/roster.json").write_text('{"goldfish": {}}')
  (workspace / "design.md").write_text("design")
  listed = script(folder, "dispatch.py", str(workspace), "list", home=home)
  assert listed.returncode == 0 and "gpt-implementer" in listed.stdout
  # With no tools on PATH, the review loads its persona and records `not run`.
  review = script(folder, "review.py", str(workspace), "design.md",
                  "--reviewer", "style=gpt-reviewer", home=home)
  assert review.returncode == 1 and "style: not run" in review.stdout
  done = script(folder, "setup.py", str(workspace), "install", home=home)
  assert done.returncode == 0, done.stderr
  settings = json.loads((workspace / ".claude/settings.local.json").read_text())
  command = settings["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
  assert str(folder / "external_goldfish/permissions.py") in command
  assert not list(folder.rglob("__pycache__"))


def guide() -> str:
  return (ROOT / "docs/external_goldfish.md").read_text(encoding="utf-8")


@pytest.mark.parametrize("index", range(3))
def test_guide_examples_are_valid(tmp_path: Path, monkeypatch, index: int) -> None:
  blocks = [part.split("```", 1)[0] for part in guide().split("```json\n")[1:]]
  assert len(blocks) == 3
  roster = runpy.run_path(str(ROOT / "external_goldfish/roster.py"))
  tools = tmp_path / "tools.json"
  project = tmp_path / "project/.egm/roster.json"
  project.parent.mkdir(parents=True)
  # Block 1 changes the roster, block 2 is a custom entry, block 3 its tool.
  tools.write_text(blocks[2])
  project.write_text(blocks[min(index, 1)])
  assert roster["load"](tmp_path / "project", tools=tools)
