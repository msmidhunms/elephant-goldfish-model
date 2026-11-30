# SPDX-License-Identifier: Apache-2.0

"""Undo changes to control files that were made while a Goldfish ran.

Control files can change what an agent is told or allowed to do. `snapshot`
records them before a run, and `check` compares them after the process ends:

*   Control files in the workspace and `~/.egm/tools.json` are put back. The
    changed version is saved first, so nothing is lost.
*   In the permission store, only changes that allow more are undone.
*   Other tools' settings in your home folder are reported and left unchanged.

The check cannot tell who made a change, so your own edits during a run are also
undone. It misses changes that are made and reverted during the run, or made
later by a process that outlives it. It is not a sandbox.
"""

import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import permissions  # noqa: E402

# Everything under these workspace paths is a control file.
TREES = (".agents", ".claude", ".codex", ".egm", ".gemini", ".git/hooks")
FILES = (".git/config", ".mcp.json", ".vscode/settings.json",
         ".vscode/tasks.json")
# Run records change during every run. Worktrees are full copies of a project.
SKIPPED = (".claude/worktrees", ".egm/runs")
# Instruction files count at any depth. Names are compared in lowercase.
INSTRUCTIONS = ("agents.md", "claude.local.md", "claude.md", "gemini.md")
PRUNED = (".git", ".venv", "node_modules", "venv")
TOOLS_FILE = ".egm/tools.json"
REPORT_ONLY = (".claude/settings.json", ".codex/config.toml",
               ".gemini/antigravity-cli/settings.json",
               ".gemini/config/config.json")
MAX_BYTES = 1_000_000


class GuardError(OSError):
  """Control files cannot be recorded safely."""


def read(path: Path) -> tuple | None:
  """Describe one file or link, or return None if there is none."""
  try:
    mode = path.lstat().st_mode
  except (FileNotFoundError, NotADirectoryError):
    return None
  if stat.S_ISLNK(mode):
    return ("link", os.readlink(path))
  if not stat.S_ISREG(mode):
    return None if stat.S_ISDIR(mode) else ("other", stat.S_IFMT(mode))
  # One odd file must not stop the check of all the others.
  try:
    size = path.stat().st_size
    if size > MAX_BYTES:
      return ("large", size, path)
    return ("file", path.read_bytes(), stat.S_IMODE(mode))
  except OSError:
    return ("unreadable",)


def linked_parent(root: Path, path: Path) -> bool:
  """Whether a folder between the root and the path is a symbolic link."""
  parents = path.relative_to(root).parents
  return any((root / parent).is_symlink() for parent in parents)


def workspace_files(root: Path) -> dict:
  found = {}

  def add(path: Path) -> None:
    name = path.relative_to(root).as_posix()
    if not linked_parent(root, path):
      entry = read(path)
      if entry:
        found[name] = entry

  def walk(top: Path, wanted, pruned: tuple = ()) -> None:
    for folder, folders, files in os.walk(top):
      here = Path(folder)
      links = [d for d in folders if (here / d).is_symlink()]
      for name in files + links:
        if wanted(name):
          add(here / name)
      folders[:] = [
          d for d in folders if d not in pruned
          and (here / d).relative_to(root).as_posix() not in SKIPPED]

  def everything(name: str) -> bool:
    return True

  def instruction(name: str) -> bool:
    return name.lower() in INSTRUCTIONS

  for name in TREES:
    top = root / name
    if top.is_symlink() or top.is_file():
      add(top)
    elif not linked_parent(root, top):
      walk(top, everything)
  for name in FILES:
    add(root / name)
  walk(root, instruction, PRUNED)
  return found


def home_files() -> dict:
  return {name: read(Path.home() / name)
          for name in (TOOLS_FILE, *REPORT_ONLY)}


def snapshot(workspace: Path) -> dict:
  """Record control files. Raise if they cannot all be recorded."""
  state = {"workspace": workspace_files(workspace.resolve()),
           "home": home_files(), "store": permissions.load(workspace)}
  for name, entry in [*state["workspace"].items(), *state["home"].items()]:
    if entry and entry[0] in ("large", "unreadable"):
      raise GuardError(f"control file is too large or unreadable: {name}")
  return state


def save_copy(entry: tuple | None, folder: Path, number: int) -> str:
  """Keep a changed version under a neutral name that no tool loads."""
  if entry is None:
    return "it had been removed"
  if entry[0] == "link":
    return f"it had become a link to {entry[1]!r}"
  if entry[0] == "unreadable":
    raise GuardError("the changed file cannot be read")
  if entry[0] == "other":
    return "it had become a special file"
  path = folder / f"{number}.saved"
  path.touch(mode=0o600)
  if entry[0] == "large":
    shutil.copyfile(entry[2], path)
  else:
    path.write_bytes(entry[1])
  return f"changed version saved as {path}"


def put_back(root: Path, path: Path, entry: tuple | None) -> None:
  # A link in the way could send the write outside the intended folder.
  if linked_parent(root, path):
    raise GuardError("a folder in its path is now a symbolic link")
  if path.is_symlink() or path.is_file():
    path.unlink()
  elif path.is_dir():
    path.rmdir()  # Works only if it is empty.
  elif path.exists():
    path.unlink()
  if entry is None:
    return
  path.parent.mkdir(parents=True, exist_ok=True)
  if entry[0] == "link":
    path.symlink_to(entry[1])
  elif entry[0] == "file":
    with open(path, "xb") as file:
      file.write(entry[1])
    path.chmod(entry[2])
  else:
    raise GuardError("a special file cannot be created again")


def restore_files(root: Path, before: dict, after: dict, keep) -> list:
  """Put back each changed path and return one report line for each."""
  changed = [n for n in sorted(set(before) | set(after))
             if before.get(n) != after.get(n)]
  lines, saved = [], {}
  for number, name in enumerate(changed):
    try:
      saved[name] = save_copy(after.get(name), keep(), number)
    except OSError as error:
      lines.append(f"NOT restored: {root / name} (no copy could be saved: {error})")
  # Remove new entries first, outermost first, so that new links go before the
  # paths behind them. Then write old entries back.
  for names in ([n for n in saved if n not in before],
                [n for n in saved if n in before]):
    for name in sorted(names, key=lambda n: (n.count("/"), n)):
      try:
        # A new link may have hidden this path. Removing it can be enough.
        if not linked_parent(root, root / name):
          if read(root / name) == before.get(name):
            lines.append(f"restored: {root / name} ({saved[name]})")
            continue
        put_back(root, root / name, before.get(name))
        lines.append(f"restored: {root / name} ({saved[name]})")
      except OSError as error:
        lines.append(f"NOT restored: {root / name} ({error}; {saved[name]})")
  return lines


def restore_store(workspace: Path, before: dict, keep) -> list:
  """Undo only the store changes that allow more than before the run."""
  try:
    after = permissions.load(workspace)
  except permissions.PermissionStoreError:
    path = permissions.store_path(workspace)
    note = save_copy(read(path), keep(), 9000)
    permissions.write_json(path, before)
    return [f"restored: the damaged permission store ({note})"]
  if after == before:
    return []
  lines = []
  with permissions.update(workspace) as data:
    rules, old = data["rules"], before["rules"]
    for rule, entry in rules.items():
      if (entry["state"] == "allow"
          and old.get(rule, {}).get("state") != "allow"):
        entry["state"] = "pending"
        lines.append(f"back to pending: {entry['id']} {rule} was allowed during "
                     "the run. Reply again if you allowed it.")
    for rule, entry in old.items():
      if (entry["state"] == "deny"
          and rules.get(rule, {}).get("state") != "deny"):
        rules[rule] = dict(entry)
        lines.append(f"deny restored: {rule} was removed or changed during the "
                     "run. Reply again if you changed it.")
    data["next"] = max(data["next"], before["next"])
  return lines


def check(workspace: Path, before: dict, runs: Path) -> list:
  """Undo unsafe changes and return report lines. This does not raise."""
  root, home = workspace.resolve(), Path.home()
  folders = []

  def keep() -> Path:
    if not folders:
      prefix = f"changed-{time.strftime('%Y%m%d-%H%M%S')}-"
      folders.append(Path(tempfile.mkdtemp(prefix=prefix, dir=runs)))
    return folders[0]

  lines = []
  try:
    lines += restore_files(root, before["workspace"], workspace_files(root),
                           keep)
  except OSError as error:
    lines.append(f"NOT checked: control files in the workspace ({error})")
  for name, old in before["home"].items():
    try:
      new = read(home / name)
      if new == old or same_json(old, new):
        continue
      if name == TOOLS_FILE:
        lines += restore_files(home, {name: old} if old else {},
                               {name: new} if new else {}, keep)
      else:
        lines.append(f"changed, NOT restored (check it yourself): {home / name}")
    except OSError as error:
      lines.append(f"NOT checked: {home / name} ({error})")
  try:
    store_lines = restore_store(workspace, before["store"], keep)
    lines += store_lines
    # Keep Claude Code in step with the store that is now in effect.
    if "claude" in before["store"] and lines:
      permissions.sync_claude(workspace)
  except (permissions.PermissionStoreError, OSError) as error:
    lines.append(f"NOT checked: saved permissions ({error})")
  return lines


def same_json(old: tuple | None, new: tuple | None) -> bool:
  """Whether two files differ only in JSON layout."""
  try:
    return json.loads(old[1]) == json.loads(new[1])
  except (TypeError, ValueError):
    return False
