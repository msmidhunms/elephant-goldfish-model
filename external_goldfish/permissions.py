# SPDX-License-Identifier: Apache-2.0

"""Remember permission decisions for each workspace.

A rule is `command(...)`, `read_file(...)`, `write_file(...)`, `read_url(...)`,
or `mcp(server/tool)`. Rules match the start of a command or path, so a saved
`allow` also covers what follows it. Only known command forms can be allowed.
This limits mistakes. It is not a security sandbox.

Usage:
  python3 permissions.py <workspace> request <rule> <reason>
  python3 permissions.py <workspace> list

This command line cannot record a decision. The store is in
`~/.egm/permissions/`, outside the workspace.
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

RULE = re.compile(r"(command|read_file|write_file|read_url|mcp)\((.+)\)")
MAX_LENGTH = 200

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


def problem(rule: str, workspace: Path) -> str:
  """Return why a rule can never be saved as allow, or "" if it may be."""
  kind, target = parse(rule)
  if kind == "command":
    return _command_problem(target)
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


def main(argv: list) -> int:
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
