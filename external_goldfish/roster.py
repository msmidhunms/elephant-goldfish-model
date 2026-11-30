# SPDX-License-Identifier: Apache-2.0

"""Load and validate the external Goldfish roster.

A workspace opts in with `.egm/roster.json`. Its entries are laid over the
default roster: a new name adds a Goldfish, an existing name replaces the whole
default entry, and `null` removes it. An empty `{"goldfish": {}}` keeps the
defaults.

A Codex entry may add `local_provider` to use a model served on this machine.
Any other tool uses `"cli": "custom"` and names a `tool`. Its command comes only
from `~/.egm/tools.json`, never from a workspace, so that a cloned repository
cannot choose which program runs.

Usage: python3 roster.py <workspace>
"""

import json
from pathlib import Path
import re
import sys

DEFAULT_ROSTER = Path(__file__).resolve().with_name("roster.json")
PROJECT_ROSTER = Path(".egm", "roster.json")
FIELDS = ("cli", "family", "model", "access", "expertise")
CLIS = ("codex", "agy", "custom")
LOCAL_PROVIDERS = ("lmstudio", "ollama")
ACCESS = ("read", "write")
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# A model starts with a letter or digit, so it cannot be read as a CLI option.
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]*")


class RosterError(ValueError):
  """A roster file is unreadable or invalid."""


def _unique_keys(pairs: list) -> dict:
  keys = [key for key, _ in pairs]
  duplicates = sorted({key for key in keys if keys.count(key) > 1})
  if duplicates:
    raise RosterError(f"duplicate keys: {', '.join(duplicates)}")
  return dict(pairs)


def user_tools() -> Path:
  """Return the user's file of custom commands, outside any workspace."""
  return Path.home() / ".egm" / "tools.json"


def _read(path: Path, key: str = "goldfish") -> dict:
  """Return the one top-level object of a roster or tools file."""
  try:
    data = json.loads(path.read_text(encoding="utf-8"),
                      object_pairs_hook=_unique_keys)
  except (OSError, UnicodeDecodeError, json.JSONDecodeError, RosterError) as error:
    raise RosterError(f"{path}: {error}") from error
  if (not isinstance(data, dict) or set(data) != {key}
      or not isinstance(data[key], dict)):
    raise RosterError(f'{path}: expected only a "{key}" object')
  return data[key]


def _validate(name: str, entry: object) -> None:
  if not NAME.fullmatch(name):
    raise RosterError(f"{name!r}: use lowercase letters, digits, and hyphens")
  fields = FIELDS
  if isinstance(entry, dict):
    if entry.get("cli") == "custom":
      fields += ("tool",)
    elif entry.get("cli") == "codex" and "local_provider" in entry:
      fields += ("local_provider",)
  if not isinstance(entry, dict) or set(entry) != set(fields):
    raise RosterError(f"{name}: needs exactly these fields: {', '.join(fields)}")
  for field in fields:
    if not isinstance(entry[field], str) or not entry[field].strip():
      raise RosterError(f"{name}: {field} must be non-empty text")
  if entry["cli"] not in CLIS:
    raise RosterError(f"{name}: cli must be one of: {', '.join(CLIS)}")
  if entry["access"] not in ACCESS:
    raise RosterError(f"{name}: access must be one of: {', '.join(ACCESS)}")
  if not MODEL.fullmatch(entry["model"]):
    raise RosterError(f"{name}: invalid model {entry['model']!r}")
  if not NAME.fullmatch(entry["family"]):
    raise RosterError(f"{name}: invalid family {entry['family']!r}")
  if ("local_provider" in entry
      and entry["local_provider"] not in LOCAL_PROVIDERS):
    raise RosterError(
        f"{name}: local_provider must be one of: {', '.join(LOCAL_PROVIDERS)}")


def _command(name: str, tool: str, tools: Path, workspace: Path) -> list:
  """Return the checked command of one custom tool."""
  if tools.resolve().is_relative_to(Path(workspace).resolve()):
    raise RosterError(f"{tools}: custom commands must be outside the workspace")
  entries = _read(tools, "tools")
  entry = entries.get(tool)
  if entry is None:
    raise RosterError(f"{name}: unknown tool {tool!r} in {tools}")
  argv = entry.get("argv") if isinstance(entry, dict) else None
  if (not isinstance(entry, dict) or set(entry) != {"argv"}
      or not isinstance(argv, list) or not argv
      or not all(isinstance(part, str) and part for part in argv)):
    raise RosterError(f'{tool}: needs only "argv", a list of non-empty text')
  program = argv[0]
  # A relative path would be looked up inside the workspace.
  if "{" in program or ("/" in program and not Path(program).is_absolute()):
    raise RosterError(f"{tool}: the program must be a name or an absolute path")
  if argv.count("{prompt}") != 1:
    raise RosterError(f'{tool}: argv needs one separate "{{prompt}}" item')
  return list(argv)


def load(workspace: Path, default: Path = DEFAULT_ROSTER,
         tools: Path | None = None) -> dict | None:
  """Return the roster for a workspace, or None if it has not opted in.

  Each custom entry in the result also has the `argv` of its tool.
  """
  project = Path(workspace, PROJECT_ROSTER)
  # A dangling symlink counts as present, so it fails instead of opting out.
  if not project.exists() and not project.is_symlink():
    return None
  merged = _read(default)
  for name, entry in _read(project).items():
    if entry is None:
      if name not in merged:
        raise RosterError(f"{name}: cannot remove an unknown Goldfish")
      del merged[name]
    else:
      merged[name] = entry
  if not merged:
    raise RosterError("the roster has no Goldfish")
  for name, entry in merged.items():
    _validate(name, entry)
    if entry["cli"] == "custom":
      argv = _command(name, entry["tool"], tools or user_tools(), workspace)
      merged[name] = entry | {"argv": argv}
  return merged


def describe(roster: dict) -> str:
  """Return one line per Goldfish, for the Elephant to choose from."""
  lines = []
  for name, g in sorted(roster.items()):
    via = g.get("tool") or g.get("local_provider")
    tool = f"{g['cli']}/{via}" if via else g["cli"]
    lines.append(f"{name} [{tool}:{g['model']}, {g['family']}, {g['access']}] - "
                 f"{' '.join(g['expertise'].split())}")
  return "\n".join(lines)


def main(argv: list) -> int:
  if len(argv) != 1:
    print("Usage: python3 roster.py <workspace>", file=sys.stderr)
    return 2
  try:
    roster = load(Path(argv[0]))
  except RosterError as error:
    print(f"Invalid roster: {error}", file=sys.stderr)
    return 1
  if roster is None:
    print(f"External Goldfish are off: no {PROJECT_ROSTER.as_posix()}")
  else:
    print(describe(roster))
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
