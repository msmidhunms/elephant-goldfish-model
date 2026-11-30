# SPDX-License-Identifier: Apache-2.0

"""Load and validate the external Goldfish roster.

A workspace opts in with `.egm/roster.json`. Its entries are laid over the
default roster: a new name adds a Goldfish, an existing name replaces the whole
default entry, and `null` removes it. An empty `{"goldfish": {}}` keeps the
defaults.

Usage: python3 roster.py <workspace>
"""

import json
from pathlib import Path
import re
import sys

DEFAULT_ROSTER = Path(__file__).resolve().with_name("roster.json")
PROJECT_ROSTER = Path(".egm", "roster.json")
FIELDS = ("cli", "family", "model", "access", "expertise")
CLIS = ("codex", "agy")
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


def _read(path: Path) -> dict:
  """Return the `goldfish` object of one roster file."""
  try:
    data = json.loads(path.read_text(encoding="utf-8"),
                      object_pairs_hook=_unique_keys)
  except (OSError, UnicodeDecodeError, json.JSONDecodeError, RosterError) as error:
    raise RosterError(f"{path}: {error}") from error
  if (not isinstance(data, dict) or set(data) != {"goldfish"}
      or not isinstance(data["goldfish"], dict)):
    raise RosterError(f'{path}: expected only a "goldfish" object')
  return data["goldfish"]


def _validate(name: str, entry: object) -> None:
  if not NAME.fullmatch(name):
    raise RosterError(f"{name!r}: use lowercase letters, digits, and hyphens")
  if not isinstance(entry, dict) or set(entry) != set(FIELDS):
    raise RosterError(f"{name}: needs exactly these fields: {', '.join(FIELDS)}")
  for field in FIELDS:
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


def load(workspace: Path, default: Path = DEFAULT_ROSTER) -> dict | None:
  """Return the roster for a workspace, or None if it has not opted in."""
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
  return merged


def describe(roster: dict) -> str:
  """Return one line per Goldfish, for the Elephant to choose from."""
  return "\n".join(
      f"{name} [{g['cli']}:{g['model']}, {g['family']}, {g['access']}] - "
      f"{' '.join(g['expertise'].split())}"
      for name, g in sorted(roster.items()))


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
