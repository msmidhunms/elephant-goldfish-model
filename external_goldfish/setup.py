# SPDX-License-Identifier: Apache-2.0

"""Turn permission replies on or off for one Claude Code project.

Usage (run it yourself, in your own terminal):
  python3 setup.py <workspace> install
  python3 setup.py <workspace> remove

In the project, it changes only `.claude/settings.local.json` and keeps your
other settings. `install` also copies saved permission rules there, and
`remove` takes them out again. Restart Claude Code afterwards, and check the
result with `/hooks`.
"""

import json
from pathlib import Path
import shlex
import sys

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import permissions as saved  # noqa: E402

SCRIPT = Path(__file__).resolve().parent / "permissions.py"
MARKER = "external_goldfish/permissions.py"
# Event, matcher, and mode of each hook. `UserPromptSubmit` takes no matcher.
HOOKS = (("UserPromptSubmit", None, "hook"),
         ("PreToolUse", "CronCreate|ScheduleWakeup|SendMessage", "guard"))
MISSING = ("External Goldfish hooks are inactive: the plugin script has moved. "
           "Run setup.py install again.")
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


def hook_command(workspace: Path, mode: str) -> str:
  """Return a shell command that does nothing harmful if the plugin moved.

  Python exits with code 2 when a script is missing, and Claude Code treats that
  code as "block". Without this check, a plugin update that moves the script
  would block every message and every matched tool call.
  """
  script = shlex.quote(str(SCRIPT))
  run = shlex.join([sys.executable, str(SCRIPT), str(workspace), mode])
  return (f"[ -f {script} ] || {{ echo {shlex.quote(MISSING)}; exit 0; }}; "
          f"exec {run}")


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
        command = hook_command(workspace, mode)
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
  path = saved.claude_settings(root)
  saved.load(root)  # Stop before any change if the store is damaged.
  settings = saved.read_settings(path)
  updated = change(settings, root, install)
  if not install:
    saved.sync_claude(root, remove=True)
    updated = change(saved.read_settings(path), root, install)
  if updated != saved.read_settings(path):
    saved.write_json(path, updated)
  if install:
    saved.sync_claude(root)
  return path


def main(argv: list) -> int:
  if len(argv) != 2 or argv[1] not in ("install", "remove"):
    print(__doc__, file=sys.stderr)
    return 2
  try:
    path = apply(Path(argv[0]), argv[1] == "install")
  except (SetupError, saved.PermissionStoreError, OSError) as error:
    print(f"Setup error: {error}", file=sys.stderr)
    return 2
  done = "installed in" if argv[1] == "install" else "removed from"
  print(f"Permission hooks {done} {path}. Restart Claude Code.")
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
