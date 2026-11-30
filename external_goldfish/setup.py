# SPDX-License-Identifier: Apache-2.0

"""Turn permission replies on or off for one Claude Code project.

Usage (run it yourself, in your own terminal):
  python3 setup.py <workspace> install
  python3 setup.py <workspace> remove

It changes only `<workspace>/.claude/settings.local.json` and keeps your other
settings. Restart Claude Code afterwards, and check the result with `/hooks`.
"""

import json
import os
from pathlib import Path
import shlex
import sys
import tempfile

SCRIPT = Path(__file__).resolve().parent / "permissions.py"
MARKER = "external_goldfish/permissions.py"
# Event, matcher, and mode of each hook. `UserPromptSubmit` takes no matcher.
HOOKS = (("UserPromptSubmit", None, "hook"),
         ("PreToolUse", "CronCreate|ScheduleWakeup|SendMessage", "guard"))
# These stop direct attempts. A command written another way can get past them.
DENY = (
    "Bash(*permissions.py* hook*)",
    "Bash(*external_goldfish/setup.py*)",
    "Bash(*.egm/permissions*)",
    "Read(~/.egm/permissions/**)",
    "Edit(~/.egm/**)",
    "Edit(/.claude/settings.json)",
    "Edit(/.claude/settings.local.json)",
    "Edit(/.claude/scheduled_tasks.json)",
    "Edit(/.claude/loop.md)",
)


class SetupError(ValueError):
  """The settings cannot be changed safely."""


def is_ours(handler) -> bool:
  command = handler.get("command", "") if isinstance(handler, dict) else ""
  return MARKER in command and command.endswith((" hook", " guard"))


def change(settings: dict, workspace: Path, install: bool) -> dict:
  """Return the settings with this feature's entries added or removed."""
  result = json.loads(json.dumps(settings))
  try:
    hooks = result.setdefault("hooks", {})
    for event, matcher, mode in HOOKS:
      groups = []
      for group in hooks.get(event, []):
        others = [h for h in group["hooks"] if not is_ours(h)]
        if others or not group["hooks"]:
          groups.append({**group, "hooks": others})
      if install:
        command = shlex.join([sys.executable, str(SCRIPT), str(workspace), mode])
        group = {"hooks": [{"type": "command", "command": command}]}
        groups.append({"matcher": matcher, **group} if matcher else group)
      if groups:
        hooks[event] = groups
      else:
        hooks.pop(event, None)
    permissions = result.setdefault("permissions", {})
    deny = [rule for rule in permissions.get("deny", []) if rule not in DENY]
    if install:
      deny += DENY
    if deny:
      permissions["deny"] = deny
    else:
      permissions.pop("deny", None)
  except (KeyError, TypeError, AttributeError) as error:
    raise SetupError("the settings file has an unexpected layout") from error
  return {k: v for k, v in result.items()
          if v or k not in ("hooks", "permissions")}


def apply(workspace: Path, install: bool) -> Path:
  root = workspace.resolve()
  if not root.is_dir():
    raise SetupError(f"not a folder: {workspace}")
  if install and not (root / ".egm" / "roster.json").is_file():
    raise SetupError("opt in first: this project has no .egm/roster.json")
  if SCRIPT.parent.name != "external_goldfish":
    raise SetupError("keep these scripts in a folder named external_goldfish")
  path = root / ".claude" / "settings.local.json"
  if path.parent.is_symlink() or path.is_symlink():
    raise SetupError("the settings path is a symbolic link")
  settings = {}
  if path.exists():
    try:
      settings = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
      raise SetupError(f"fix the invalid JSON in {path} first") from error
    if not isinstance(settings, dict):
      raise SetupError("the settings file has an unexpected layout")
  updated = change(settings, root, install)
  if updated != settings:
    path.parent.mkdir(exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as file:
      file.write(json.dumps(updated, indent=2) + "\n")
    os.replace(temporary, path)
  return path


def main(argv: list) -> int:
  if len(argv) != 2 or argv[1] not in ("install", "remove"):
    print(__doc__, file=sys.stderr)
    return 2
  try:
    path = apply(Path(argv[0]), argv[1] == "install")
  except (SetupError, OSError) as error:
    print(f"Setup error: {error}", file=sys.stderr)
    return 2
  done = "installed in" if argv[1] == "install" else "removed from"
  print(f"Permission hooks {done} {path}. Restart Claude Code.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
