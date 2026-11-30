# SPDX-License-Identifier: Apache-2.0

"""Run one read-only external Goldfish in a new process.

Usage:
  python3 dispatch.py <workspace> list
  python3 dispatch.py <workspace> run <goldfish> <brief-file>

Exit code 0 means a report was written, 1 means the Goldfish was not run, and
2 means the request or roster is invalid.
"""

import contextlib
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import guard  # noqa: E402
import permissions  # noqa: E402
import roster as rosters  # noqa: E402

TIMEOUT_SECONDS = 30 * 60
ATTEMPTS = 2  # One run and one retry.
# Removed so that a stray key does not switch a tool to per-use API billing.
API_KEYS = ("ANTHROPIC_API_KEY", "CODEX_API_KEY", "GEMINI_API_KEY",
            "GOOGLE_API_KEY", "OPENAI_API_KEY")
LIMITS = {
    "codex": "Read-only uses the Codex sandbox. Skipping AGENTS.md is not "
             "verified.",
    "agy": "Read-only relies on plan mode, which is not verified to block "
           "writes. Skipping instruction files is not verified. Saved "
           "permission rules are added for this run, but whether headless agy "
           "applies them is not verified.",
    "custom": "Read-only and denied actions are only instructions, which the "
              "dispatcher does not enforce. A new session and skipped "
              "instruction files depend on the configured command.",
}
BRIEF_RULES = """
You start with no earlier conversation. Use only this brief and the files it
names, and search the project only if the brief tells you to. Do not read the
.egm folder, which holds earlier reports. Do not change files, delegate to other agents, or run commands that
change anything. If an action is denied, do not work around it. Name the action
and say why you needed it. If you cannot read a required file, say that the
task is incomplete.
"""


def command(goldfish: dict, workspace: Path, prompt: str,
            report: Path) -> tuple[list, str | None]:
  """Return the argument list and standard input for one new session."""
  if goldfish["cli"] == "custom":
    # The prompt is inserted whole, so text inside it is never replaced.
    return ([prompt if part == "{prompt}"
             else part.replace("{model}", goldfish["model"])
             for part in goldfish["argv"]], None)
  if goldfish["cli"] == "codex":
    local = (["--oss", "--local-provider", goldfish["local_provider"]]
             if "local_provider" in goldfish else [])
    return (["codex", "exec", "--ephemeral", *local, "-C", str(workspace),
             "-m", goldfish["model"], "-s", "read-only",
             "-c", "project_doc_max_bytes=0", "-o", str(report), "-"], prompt)
  # No --continue or --conversation, so agy starts a new conversation.
  return (["agy", "-p", prompt, "--model", goldfish["model"], "--mode", "plan",
           "--sandbox", "--print-timeout", f"{TIMEOUT_SECONDS}s"], None)


def execute(args: list, stdin: str | None, workspace: Path,
            timeout: float) -> tuple[int | None, str, str]:
  """Run a tool. A return code of None means that it timed out."""
  env = {k: v for k, v in os.environ.items() if k not in API_KEYS}
  process = subprocess.Popen(
      args, cwd=workspace, env=env, text=True, errors="replace",
      stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
      stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
  try:
    out, err = process.communicate(stdin, timeout=timeout)
    return process.returncode, out, err
  except BaseException as error:
    # Stop the whole process group, so that no child keeps working.
    try:
      os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
      pass
    out, err = process.communicate()
    if not isinstance(error, subprocess.TimeoutExpired):
      raise
    return None, out, err


def attempt(goldfish: dict, workspace: Path, prompt: str,
            timeout: float) -> tuple[str, str, str]:
  """Return (report, failure reason, standard error) for one run."""
  # A new private folder per attempt, so an old report is never reused.
  with tempfile.TemporaryDirectory(prefix="egm-goldfish-") as private:
    output = Path(private, "report.md")
    args, stdin = command(goldfish, workspace, prompt, output)
    try:
      code, out, err = execute(args, stdin, workspace, timeout)
    except OSError as error:
      return "", f"could not start: {error}", ""
    if goldfish["cli"] == "codex":
      out = (output.read_text(encoding="utf-8", errors="replace")
             if output.is_file() else "")
  if code is None:
    return "", "timed out", err
  if code != 0:
    return "", f"exit code {code}", err
  if not out.strip():
    return "", "empty report", err
  return out.strip(), "", err


def run(name: str, goldfish: dict, workspace: Path, brief: str,
        timeout: float = TIMEOUT_SECONDS,
        check=lambda report: "") -> tuple[bool, Path]:
  """Run a Goldfish, retry once, and write a report or a `not run` record.

  `check` returns why a report does not count, or "" if it does.
  """
  runs = workspace / ".egm" / "runs"
  runs.mkdir(parents=True, exist_ok=True)
  ignore = runs / ".gitignore"
  if not ignore.exists():
    ignore.write_text("*\n", encoding="utf-8")
  prompt = f"{brief.strip()}\n{BRIEF_RULES}"
  custom = goldfish["cli"] == "custom"
  rules = contextlib.nullcontext()
  program = goldfish["argv"][0] if custom else goldfish["cli"]
  failures, report, err, changes = [], "", "", []
  before = None
  if not shutil.which(program):
    failures.append(f"{program} is not installed or not on PATH")
  else:
    try:
      before = guard.snapshot(workspace)
    except (permissions.PermissionStoreError, OSError) as error:
      failures.append(f"control files could not be recorded: {error}")
  if before:
    try:
      if custom:
        denied = "\n".join(f"- {r}" for r in permissions.effective(workspace)[1])
        prompt += f"Never do any of these denied actions:\n{denied}\n"
      elif goldfish["cli"] == "agy":
        rules = permissions.agy_rules(workspace, goldfish["access"])
      with rules:
        for _ in range(ATTEMPTS):
          report, reason, err = attempt(goldfish, workspace, prompt, timeout)
          reason = reason or check(report)
          if not reason:
            break
          failures.append(reason)
          report = ""
    except (permissions.PermissionStoreError, OSError) as error:
      # Without the saved denials, do not run. A report that already exists is
      # kept, and the error says that cleanup may be needed.
      failures.append(f"permission rules: {error}")
    finally:
      # This also runs if the dispatcher is interrupted.
      changes = guard.check(workspace, before, runs)
      if changes:
        print("\n".join(["WARNING: control files changed during this run:",
                         *changes]), file=sys.stderr)
  completed = bool(report)
  lines = [
      f"# External Goldfish: {name}", "",
      f"*   Status: {'completed' if completed else 'not run'}",
      f"*   Tool: {goldfish['cli']}" + (f" ({goldfish['tool']})" if custom else ""),
      f"*   Model requested: {goldfish['model']}",
      f"*   Isolation limits: {LIMITS[goldfish['cli']]}",
  ]
  if failures:
    lines.append(f"*   Failed attempts: {'; '.join(failures)}")
  if changes:
    lines += ["", "## Control file changes (tell the user)", "",
              *(f"*   {change}" for change in changes)]
  if completed:
    lines += ["", "## Report", "", report]
  if err.strip():
    # agy can deny an action and still exit with code 0, so keep its notices.
    lines += ["", "## Tool messages (check for denied actions)", "",
              "\n".join(f"    {line}" for line in err.strip()[-4000:].splitlines())]
  handle, path = tempfile.mkstemp(
      prefix=f"{time.strftime('%Y%m%d-%H%M%S')}-{name}-", suffix=".md", dir=runs)
  with os.fdopen(handle, "w", encoding="utf-8") as record:
    record.write("\n".join(lines) + "\n")
  return completed, Path(path)


def main(argv: list) -> int:
  listing = len(argv) == 2 and argv[1] == "list"
  if not listing and not (len(argv) == 4 and argv[1] == "run"):
    print(__doc__, file=sys.stderr)
    return 2
  workspace = Path(argv[0]).resolve()
  try:
    roster = rosters.load(workspace)
    if roster is None:
      print(f"External Goldfish are off: no {rosters.PROJECT_ROSTER.as_posix()}",
            file=sys.stderr)
      return 2
    if listing:
      print(rosters.describe(roster))
      return 0
    name = argv[2]
    if name not in roster:
      print(f"Unknown Goldfish: {name}", file=sys.stderr)
      return 2
    if roster[name]["access"] != "read":
      print(f"{name}: write access is not supported yet", file=sys.stderr)
      return 2
    brief = Path(argv[3]).read_text(encoding="utf-8")
    if not brief.strip():
      print("The brief is empty", file=sys.stderr)
      return 2
  except (rosters.RosterError, OSError, UnicodeDecodeError) as error:
    print(f"Invalid request: {error}", file=sys.stderr)
    return 2
  completed, path = run(name, roster[name], workspace, brief)
  print(f"{'completed' if completed else 'not run'}: {path}")
  return 0 if completed else 1


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
