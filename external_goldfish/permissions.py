# SPDX-License-Identifier: Apache-2.0

"""Remember permission decisions for each workspace.

A rule is `command(...)`, `read_file(...)`, `write_file(...)`, `read_url(...)`,
or `mcp(server/tool)`. `implement(path#hash)` is the user's approval to implement
one exact version of a spec file. Rules match the start of a command or path, so a saved
`allow` also covers what follows it. Only known command forms can be allowed.
This limits mistakes. It is not a security sandbox.

Usage:
  python3 permissions.py <workspace> request <rule> <reason>
  python3 permissions.py <workspace> list
  python3 permissions.py <workspace> hook   (Claude Code UserPromptSubmit)
  python3 permissions.py <workspace> guard  (Claude Code PreToolUse)
  python3 permissions.py <workspace> restore-agy

`request` and `list` cannot record a decision. `hook` records one when the whole
submitted message is `allow p1`, `deny p1 p2`, or `forget p1`. Claude Code also
runs that hook for some messages that nobody typed, so `guard` stops tools from
scheduling or sending such a message. Neither is a security boundary: a process
with your file access can change the store, which is in `~/.egm/permissions/`.
Run `setup.py` to turn the hooks on.

Saved rules are copied to the workspace's Claude Code local settings. For one
`agy` run at a time, they are also added to the global `agy` settings and then
removed, so other `agy` sessions see them during that run. If a stopped run left
them behind, the next run or `restore-agy` removes them. Claude Code and `agy`
match rules in their own way, which can be wider than the matching here: an
allowed folder includes everything in it.
"""

import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tempfile

RULE = re.compile(
    r"(command|read_file|write_file|read_url|mcp|implement)\((.+)\)")
MAX_LENGTH = 200
DECISION = re.compile(r"(allow|deny|forget)((?:[\s,]+p\d+)+)", re.IGNORECASE)

# Always denied.
FIXED_DENIES = ("command(sudo)", "command(rm)", "command(git push)",
                "command(git reset)", "command(git clean)")

# Programs that may be allowed with any arguments.
PROGRAMS = ("eslint", "jest", "ls", "mypy", "prettier", "pwd", "pytest", "ruff",
            "tsc", "vitest", "wc")
PACKAGE_COMMANDS = ("ls", "outdated", "run", "test")
# Programs that may be allowed only with one of these second words.
SUBCOMMANDS = {
    "bun": ("run", "test"),
    "cargo": ("build", "check", "clippy", "fmt", "test"),
    "git": ("blame", "diff", "log", "ls-files", "rev-parse", "show", "status"),
    "go": ("build", "fmt", "test", "vet"),
    "node": ("--test",),
    "npm": PACKAGE_COMMANDS,
    "pip": ("freeze", "list", "show"),
    "pip3": ("freeze", "list", "show"),
    "pnpm": PACKAGE_COMMANDS,
    "yarn": PACKAGE_COMMANDS,
}
PYTHON_MODULES = ("mypy", "pytest", "ruff", "unittest")

# Compared in lowercase, because macOS file names usually ignore case.
PRIVATE = (".agents", ".claude", ".codex", ".egm", ".gemini", ".git", ".ssh")
READ_ONLY = (".github", ".vscode", "agents.md", "claude.md", "gemini.md")
SECRET_SUFFIXES = (".key", ".p12", ".pem")


class PermissionStoreError(ValueError):
  """A rule, request, or permission store is invalid."""


def parse(rule: str) -> tuple[str, str]:
  """Return (kind, target) of a well-formed rule, with spaces normalized."""
  match = RULE.fullmatch(rule.strip())
  # Unprintable characters could disguise the rule that the user is shown.
  if not match or not rule.strip().isprintable() or len(rule) > MAX_LENGTH:
    raise PermissionStoreError(f"unsupported rule: {rule!r}")
  kind, target = match.group(1), " ".join(match.group(2).split())
  if not target:
    raise PermissionStoreError(f"unsupported rule: {rule!r}")
  if kind in ("read_file", "write_file"):
    target = PurePosixPath(target).as_posix()
  return kind, target


def _command_problem(target: str) -> str:
  if not re.fullmatch(r"[A-Za-z0-9 _./:=@,+-]+", target):
    return "shell syntax, quotes, and wildcards are not allowed"
  words = target.split()
  program = words[0]
  if program in PROGRAMS:
    return ""
  if program in ("python", "python3"):
    if len(words) >= 3 and words[1] == "-m" and words[2] in PYTHON_MODULES:
      return ""
    return f"Python is limited to -m with: {', '.join(PYTHON_MODULES)}"
  if program == "make":
    if len(words) >= 2 and not words[1].startswith("-") and "=" not in target:
      return ""
    return "make needs a target and no variables"
  if program not in SUBCOMMANDS:
    return "this program is not on the list that can be allowed"
  if len(words) < 2 or words[1] not in SUBCOMMANDS[program]:
    return f"{program} is limited to: {', '.join(SUBCOMMANDS[program])}"
  if words[1] == "run" and (len(words) < 3 or words[2].startswith("-")):
    return "run needs a script name"
  return ""


def _path_problem(kind: str, target: str, workspace: Path) -> str:
  if not re.fullmatch(r"[A-Za-z0-9_./@+-]+", target):
    return "unsupported characters or wildcard in the path"
  if target == "." or target.startswith("/") or ".." in target.split("/"):
    return "must be a specific path inside the project"
  root = workspace.resolve()
  real = (root / target).resolve()
  if real == root or not real.is_relative_to(root):
    return "must be a specific path inside the project"
  # Check the written path and where symbolic links lead.
  for parts in (PurePosixPath(target).parts, real.relative_to(root).parts):
    for part in (p.lower() for p in parts):
      if (part in PRIVATE or part.startswith(".env") or part == "id_rsa"
          or part.endswith(SECRET_SUFFIXES)):
        return "protected or secret path"
      if kind == "write_file" and part in READ_ONLY:
        return "protected path"
  return ""


def spec_version(workspace: Path, name: str) -> tuple[str, bytes]:
  """Return the approval rule for a spec file as it is now, and its content."""
  root = workspace.resolve()
  path = (root / name).resolve()
  if not path.is_relative_to(root) or not path.is_file():
    raise PermissionStoreError(f"the spec must be a file in the project: {name}")
  relative = path.relative_to(root).as_posix()
  blocked = _path_problem("read_file", relative, root)
  if blocked:
    raise PermissionStoreError(f"unsupported spec path {name}: {blocked}")
  content = path.read_bytes()
  version = hashlib.sha256(content).hexdigest()[:12]
  return f"implement({relative}#{version})", content


def _spec_problem(target: str, workspace: Path) -> str:
  name = target.rpartition("#")[0]
  try:
    current = spec_version(workspace, name)[0]
  except (PermissionStoreError, OSError) as error:
    return str(error)
  return "" if current == f"implement({target})" else "the spec has changed"


def problem(rule: str, workspace: Path) -> str:
  """Return why a rule can never be saved as allow, or "" if it may be."""
  kind, target = parse(rule)
  if kind == "command":
    return _command_problem(target)
  if kind == "implement":
    return _spec_problem(target, workspace)
  if kind == "read_url":
    domain = r"([a-z0-9-]+\.)+[a-z][a-z0-9-]+"
    return "" if re.fullmatch(domain, target) else "needs one domain name"
  if kind == "mcp":
    pair = r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+"
    return "" if re.fullmatch(pair, target) else "needs one server/tool"
  return _path_problem(kind, target, workspace)


def covers(saved: str, requested: str, ignore_case: bool = False) -> bool:
  """Whether a saved rule includes a requested one."""
  (kind, wide), (other, narrow) = parse(saved), parse(requested)
  if kind != other:
    return False
  if ignore_case:
    wide, narrow = wide.lower(), narrow.lower()
  if kind == "command":
    first, *rest = narrow.split()
    if ignore_case:  # A deny also matches a program that is given as a path.
      first = first.rsplit("/", 1)[-1]
    return [first, *rest][:len(wide.split())] == wide.split()
  if kind in ("read_file", "write_file"):
    return PurePosixPath(narrow).is_relative_to(wide)
  return wide == narrow


def store_path(workspace: Path) -> Path:
  root = workspace.resolve()
  digest = hashlib.sha256(str(root).encode()).hexdigest()[:16]
  path = Path.home() / ".egm" / "permissions" / f"{digest}.json"
  if path.resolve().is_relative_to(root):
    raise PermissionStoreError("the permission store must be outside the workspace")
  return path


def load(workspace: Path) -> dict:
  path = store_path(workspace)
  if not path.exists():
    return {"workspace": str(workspace.resolve()), "next": 1, "rules": {}}
  # A damaged store is an error. Treating it as empty would forget denials.
  try:
    data = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(data["next"], int)
    for rule, entry in data["rules"].items():
      parse(rule)
      assert entry["state"] in ("allow", "deny", "pending")
      assert re.fullmatch(r"p\d+", entry["id"])
  except (OSError, ValueError, KeyError, TypeError, AttributeError,
          AssertionError) as error:
    raise PermissionStoreError(f"damaged permission store: {path}") from error
  return data


@contextlib.contextmanager
def update(workspace: Path):
  """Yield the store under a lock, then save it if there was no error."""
  path = store_path(workspace)
  path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
  with open(path.with_suffix(".lock"), "w", encoding="utf-8") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    data = load(workspace)
    yield data
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(handle, "w", encoding="utf-8") as file:
      json.dump(data, file, indent=2)
    os.replace(temporary, path)


def request(workspace: Path, rule: str, reason: str) -> tuple[str, str]:
  """Return (state, message) for a rule, filing it as pending if it is new."""
  kind, target = parse(rule)
  rule = f"{kind}({target})"
  if any(covers(fixed, rule, ignore_case=True) for fixed in FIXED_DENIES):
    return "deny", f"DENY (fixed safety rule): {rule}"
  blocked = problem(rule, workspace)
  with update(workspace) as data:
    saved = data["rules"]
    # Deny is checked first and ignores case, so it is hard to step around.
    for other, entry in saved.items():
      if entry["state"] == "deny" and covers(other, rule, ignore_case=True):
        return "deny", f"DENY (saved, do not ask again): {rule}"
    for other, entry in saved.items():
      if entry["state"] == "allow" and not blocked and covers(other, rule):
        return "allow", f"ALLOW (saved, do not ask again): {rule}"
    if rule not in saved or saved[rule]["state"] != "pending":
      reason = "".join(c for c in " ".join(reason.split()) if c.isprintable())
      saved[rule] = {"id": f"p{data['next']}", "state": "pending",
                     "reason": reason[:MAX_LENGTH]}
      data["next"] += 1
    entry = saved[rule]
  answer = (f"It cannot be saved as allow ({blocked}); the user can only deny it."
            if blocked else "The user can allow or deny it.")
  return "pending", (f"PENDING {entry['id']}: {rule} - reason given: "
                     f"{entry['reason']}. {answer}")


def decide(workspace: Path, rule_id: str, verb: str) -> str:
  """Apply the user's decision. Callers must pass only what the user typed."""
  if verb not in ("allow", "deny", "forget"):
    raise PermissionStoreError(f"unknown decision: {verb}")
  with update(workspace) as data:
    rule = next((r for r, e in data["rules"].items() if e["id"] == rule_id), None)
    if rule is None:
      return f"{rule_id}: unknown id"
    if verb == "forget":
      del data["rules"][rule]
    else:
      blocked = problem(rule, workspace) if verb == "allow" else ""
      if blocked:
        return f"{rule_id}: NOT saved, {blocked}"
      data["rules"][rule]["state"] = verb
  return f"{rule_id}: {verb} saved for {rule}"


def listing(workspace: Path) -> str:
  lines = [f"--  deny (fixed)  {rule}" for rule in FIXED_DENIES]
  lines += [f"{e['id']}  {e['state']}  {rule}"
            for rule, e in load(workspace)["rules"].items()]
  return "\n".join(lines)


def effective(workspace: Path) -> tuple[list, list]:
  """Return the (allow, deny) rules that other tools should receive."""
  allow, deny = [], list(FIXED_DENIES)
  for rule, entry in load(workspace)["rules"].items():
    if parse(rule)[0] == "implement":
      continue  # Only the dispatcher uses spec approvals.
    if entry["state"] == "deny":
      deny.append(rule)
    # Check again, in case the rules or the folder changed after the decision.
    elif entry["state"] == "allow" and not problem(rule, workspace):
      allow.append(rule)
  return allow, list(dict.fromkeys(deny))


def read_settings(path: Path) -> dict:
  """Read another tool's JSON settings. A missing file has no settings."""
  if not path.exists():
    return {}
  try:
    settings = json.loads(path.read_text(encoding="utf-8"))
    permissions = settings.get("permissions", {})
    assert all(isinstance(permissions.get(k, []), list)
               for k in ("allow", "deny"))
  except (ValueError, AttributeError, AssertionError) as error:
    raise PermissionStoreError(
        f"fix the invalid JSON or layout in {path} first") from error
  return settings


def write_json(path: Path, data: dict) -> None:
  """Replace a JSON file in one step, keeping the mode of an existing one."""
  path.parent.mkdir(parents=True, exist_ok=True)
  mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
  handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
  with os.fdopen(handle, "w", encoding="utf-8") as file:
    file.write(json.dumps(data, indent=2) + "\n")
  os.chmod(temporary, mode)
  os.replace(temporary, path)


def claude_rules(rule: str) -> list:
  """Translate one rule to Claude Code permission rules."""
  kind, target = parse(rule)
  if kind == "command":
    return [f"Bash({target} *)"]  # This also matches the command alone.
  if kind == "read_url":
    return [f"WebFetch(domain:{target})"]
  if kind == "mcp":
    return ["mcp__" + target.replace("/", "__")]
  tool = "Read" if kind == "read_file" else "Edit"
  if not target.startswith("~/"):
    # `/path` starts at the project. `//path` starts at the filesystem root.
    target = f"/{target}" if target.startswith("/") else f"/{target.rstrip('/')}"
  return [f"{tool}({target})", f"{tool}({target}/**)"]


def claude_settings(workspace: Path) -> Path:
  path = workspace.resolve() / ".claude" / "settings.local.json"
  if path.parent.is_symlink() or path.is_symlink():
    raise PermissionStoreError("the settings path is a symbolic link")
  return path


def sync_claude(workspace: Path, remove: bool = False) -> None:
  """Copy saved rules to Claude Code. Rules that you added stay untouched."""
  path = claude_settings(workspace)
  with update(workspace) as data:
    allow, deny = ([], []) if remove else effective(workspace)
    wanted = {"allow": allow, "deny": deny}
    settings = read_settings(path)
    before = json.dumps(settings)
    permissions = settings.get("permissions", {})
    owned = data.get("claude", {})
    for key, rules in wanted.items():
      current = [r for r in permissions.get(key, []) if r not in owned.get(key, [])]
      new = [c for rule in rules for c in claude_rules(rule)]
      added = [r for r in dict.fromkeys(new) if r not in current]
      owned[key] = added
      if current or added:
        permissions[key] = current + added
      else:
        permissions.pop(key, None)
    if permissions:
      settings["permissions"] = permissions
    else:
      settings.pop("permissions", None)
    data["claude"] = owned
    if json.dumps(settings) != before:
      write_json(path, settings)


def agy_settings() -> Path:
  # Follow a link, so that a linked settings file stays a link.
  return (Path.home() / ".gemini/antigravity-cli/settings.json").resolve()


@contextlib.contextmanager
def agy_lock():
  folder = Path.home() / ".egm" / "agy"
  folder.mkdir(mode=0o700, parents=True, exist_ok=True)
  with open(folder / "lock", "w", encoding="utf-8") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    yield folder / "added.json"


def _remove_added(journal: Path) -> None:
  """Remove only the recorded rules, so that other changes are kept."""
  if not journal.exists():
    return
  try:
    record = json.loads(journal.read_text(encoding="utf-8"))
    path, added = Path(record["path"]), record["added"]
    new_keys, created = record["new_keys"], record["created"]
  except (ValueError, KeyError, TypeError) as error:
    raise PermissionStoreError(f"damaged agy record: {journal}") from error
  if path.exists():
    settings = read_settings(path)
    permissions = settings.get("permissions", {})
    for key, rules in added.items():
      if key in permissions:
        permissions[key] = [r for r in permissions[key] if r not in rules]
    for key in new_keys:
      holder = settings if key == "permissions" else permissions
      if not holder.get(key):
        holder.pop(key, None)
    if created and not settings:
      path.unlink()
    else:
      write_json(path, settings)
  journal.unlink()


def restore_agy() -> None:
  with agy_lock() as journal:
    _remove_added(journal)


@contextlib.contextmanager
def agy_rules(workspace: Path, access: str):
  """Add saved rules to the global agy settings while one run is active."""
  allow, deny = effective(workspace)
  if access != "write":
    allow = [r for r in allow if not r.startswith("write_file(")]
  with agy_lock() as journal:
    _remove_added(journal)  # Left behind if an earlier run was killed.
    path = agy_settings()
    created = not path.exists()
    settings = read_settings(path)
    new_keys = [] if "permissions" in settings else ["permissions"]
    permissions = settings.setdefault("permissions", {})
    added = {}
    for key, rules in (("deny", deny), ("allow", allow)):
      if key not in permissions:
        new_keys.insert(0, key)
      current = permissions.setdefault(key, [])
      added[key] = [r for r in rules if r not in current]
      current += added[key]
    # Write the record first, so that a crash cannot hide what was added.
    write_json(journal, {"path": str(path), "added": added,
                         "new_keys": new_keys, "created": created})
    try:
      write_json(path, settings)
      yield
    finally:
      _remove_added(journal)


def strings(value):
  if isinstance(value, str):
    yield value
  elif isinstance(value, (dict, list)):
    for item in value.values() if isinstance(value, dict) else value:
      yield from strings(item)


def hook(workspace: Path, event: dict) -> str:
  """Record a decision if the whole message is one. Return text for Claude."""
  prompt = event.get("prompt")
  match = DECISION.fullmatch(prompt.strip()) if isinstance(prompt, str) else None
  # `agent_id` means that the hook is running inside a subagent.
  if not match or "agent_id" in event:
    return ""
  if not (workspace / ".egm" / "roster.json").is_file():
    return ""
  verb = match.group(1).lower()
  ids = dict.fromkeys(re.findall(r"p\d+", match.group(2).lower()))
  lines = ["External Goldfish permissions:"]
  lines += [decide(workspace, i, verb) for i in ids]
  try:
    sync_claude(workspace)
  except (PermissionStoreError, OSError) as error:
    lines.append("Claude Code settings were NOT updated, so they may still hold "
                 f"old rules: {error}")
  return "\n".join(lines)


def guard(event: dict) -> str:
  """Return why a tool call must be blocked, or "" to leave it alone."""
  if any(DECISION.fullmatch(s.strip()) for s in strings(event.get("tool_input"))):
    return ("Blocked: only the user may send a permission decision. Do not "
            "schedule or send one.")
  return ""


def run_hook(workspace: Path, mode: str) -> int:
  try:
    event = json.load(sys.stdin)
    if not isinstance(event, dict):
      raise ValueError("the hook input is not an object")
    if mode == "guard":
      reason = guard(event)
      if reason:
        print(reason, file=sys.stderr)
        return 2  # Exit code 2 blocks the tool call.
      return 0
    output = hook(workspace, event)
    if output:
      print(output)
  except (ValueError, OSError, RecursionError) as error:
    if mode == "guard":
      print(f"Blocked: the permission guard failed: {error}", file=sys.stderr)
      return 2
    # Do not block the user's message. Say that nothing was recorded.
    print(f"External Goldfish permissions: NOT recorded: {error}")
  return 0


def main(argv: list) -> int:
  if len(argv) == 2 and argv[1] in ("hook", "guard"):
    return run_hook(Path(argv[0]), argv[1])
  if len(argv) == 2 and argv[1] == "restore-agy":
    try:
      restore_agy()
    except (PermissionStoreError, OSError) as error:
      print(f"Permission error: {error}", file=sys.stderr)
      return 2
    print("No temporary agy rules remain.")
    return 0
  asked = len(argv) == 4 and argv[1] == "request"
  if not asked and not (len(argv) == 2 and argv[1] == "list"):
    print(__doc__, file=sys.stderr)
    return 2
  workspace = Path(argv[0])
  try:
    if not workspace.is_dir():
      raise PermissionStoreError(f"not a folder: {workspace}")
    print(request(workspace, argv[2], argv[3])[1] if asked else listing(workspace))
  except (PermissionStoreError, OSError) as error:
    print(f"Permission error: {error}", file=sys.stderr)
    return 2
  return 0


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
