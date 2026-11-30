# SPDX-License-Identifier: Apache-2.0

"""Run one external Goldfish in a new process.

Usage:
  python3 dispatch.py <workspace> list
  python3 dispatch.py <workspace> run <goldfish> <brief-file>
      [--spec <spec-file>] [--review-of <writer>]

A Goldfish with write access needs `--spec`, a spec that the user has approved
in its current version. Only one writer runs at a time in a project.
`--review-of` checks that a reviewer is from another model family than the
writer whose code it reviews.

Exit code 0 means a report was written, 1 means the run did not complete, and 2
means that the request is invalid or not approved.
"""

import contextlib
import fcntl
import hashlib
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
WRITE_LIMITS = {
    "codex": "Writes are limited by the Codex workspace-write sandbox, with "
             "network access turned off for its commands. Saved denials are "
             "only instructions.",
    "agy": "Writing uses accept-edits mode, which is not verified in headless "
           "runs. Whether headless agy applies saved permission rules is not "
           "verified.",
    "custom": "The dispatcher does not limit what the configured command can "
              "write or run. Denied actions are only instructions.",
}
WRITE_RULES = """
You start with no earlier conversation. Implement only what this brief asks for,
within the approved spec below. If the brief and the spec disagree, stop and say
so. Change only files that the task needs. Do not read the .egm folder. Do not
change agent instructions or settings. Do not commit, push, deploy, install
global software, or delegate to other agents. If an action is denied, do not
work around it. Name the action and say why you needed it.
End your report with these headings: STATUS (done or blocked), CHANGES (each
file), CHECKS RUN (each command and its result), and OPEN QUESTIONS.
"""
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
  writes = goldfish["access"] == "write"
  if goldfish["cli"] == "codex":
    local = (["--oss", "--local-provider", goldfish["local_provider"]]
             if "local_provider" in goldfish else [])
    # A reviewer skips project instructions. A writer follows them.
    access = (["-s", "workspace-write",
               "-c", "sandbox_workspace_write.network_access=false"]
              if writes else ["-s", "read-only", "-c", "project_doc_max_bytes=0"])
    return (["codex", "exec", "--ephemeral", *local, "-C", str(workspace),
             "-m", goldfish["model"], *access, "-o", str(report), "-"], prompt)
  # No --continue or --conversation, so agy starts a new conversation.
  return (["agy", "-p", prompt, "--model", goldfish["model"],
           "--mode", "accept-edits" if writes else "plan",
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


class Refused(ValueError):
  """A writing run is not allowed to start."""


def approved_spec(workspace: Path, spec: str | None) -> tuple[str, str]:
  """Return (rule, text) of a spec that the user approved in this version."""
  if not spec:
    raise Refused("a Goldfish with write access needs --spec <spec-file>")
  rule, content = permissions.spec_version(workspace, spec)
  state, message = permissions.request(workspace, rule, "implement this spec")
  if state != "allow":
    raise Refused(f"the spec is not approved.\n{message}\nReplies are recorded "
                  "only after `setup.py <workspace> install`.")
  try:
    # The same bytes that were hashed, so the writer gets the approved version.
    return rule, content.decode("utf-8")
  except UnicodeDecodeError as error:
    raise Refused("the spec is not UTF-8 text") from error


@contextlib.contextmanager
def one_writer(workspace: Path):
  """Hold the project's writer lock, or refuse if another writer has it."""
  folder = Path.home() / ".egm" / "locks"
  folder.mkdir(mode=0o700, parents=True, exist_ok=True)
  digest = hashlib.sha256(str(workspace.resolve()).encode()).hexdigest()[:16]
  with open(folder / f"{digest}.lock", "w", encoding="utf-8") as lock:
    try:
      fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as error:
      raise Refused("another writer is running in this project") from error
    yield


def git_history(workspace: Path) -> str | None:
  """Describe commits and branches, or return None if git cannot say."""
  if not shutil.which("git"):
    return None
  states = []
  for query in (["rev-parse", "--symbolic-full-name", "HEAD"],
                ["for-each-ref", "--format=%(refname) %(objectname)"],
                ["rev-parse", "HEAD"]):
    try:
      done = subprocess.run(
          ["git", "-C", str(workspace), *query], capture_output=True, text=True,
          errors="replace", check=False, timeout=60,
          env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.SubprocessError):
      return None  # This must not stop the checks that follow a run.
    states.append(f"{done.returncode} {done.stdout}")
  return "\n".join(states)


def run(name: str, goldfish: dict, workspace: Path, brief: str,
        timeout: float = TIMEOUT_SECONDS,
        check=lambda report: "",
        spec: str | None = None) -> tuple[bool, Path]:
  """Run a Goldfish and write a report or a record of why there is none.

  A failed read-only run is retried once. A writer is not retried, because the
  first attempt may have left partial changes. `check` returns why a report does
  not count, or "" if it does. Raise `Refused` if a writer may not start.
  """
  if goldfish["access"] != "write":
    return _run(name, goldfish, workspace, brief, timeout, check, None)
  with one_writer(workspace):
    approval = approved_spec(workspace, spec)
    return _run(name, goldfish, workspace, brief, timeout, check, approval)


def _run(name: str, goldfish: dict, workspace: Path, brief: str,
         timeout: float, check, approval: tuple | None) -> tuple[bool, Path]:
  runs = workspace / ".egm" / "runs"
  runs.mkdir(parents=True, exist_ok=True)
  ignore = runs / ".gitignore"
  if not ignore.exists():
    ignore.write_text("*\n", encoding="utf-8")
  writes = approval is not None
  prompt = f"{brief.strip()}\n{WRITE_RULES if writes else BRIEF_RULES}"
  if writes:
    prompt += f"\n## Approved spec\n\n{approval[1].strip()}\n\n"
  started = False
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
      if custom or writes:
        denied = "\n".join(f"- {r}" for r in permissions.effective(workspace)[1])
        prompt += f"Never do any of these denied actions:\n{denied}\n"
      if goldfish["cli"] == "agy":
        rules = permissions.agy_rules(workspace, goldfish["access"])
      history = git_history(workspace) if writes else None
      with rules:
        for _ in range(1 if writes else ATTEMPTS):
          started = True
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
      if writes and started and git_history(workspace) != history:
        changes.append("Git commits or branches changed during this run. "
                       "Nothing was undone. Check `git log` and `git reflog`.")
      if changes:
        print("\n".join(["WARNING: unexpected changes during this run:",
                         *changes]), file=sys.stderr)
  completed = bool(report)
  lines = [
      f"# External Goldfish: {name}", "",
      f"*   Status: {status(completed, writes and started)}",
      f"*   Tool: {goldfish['cli']}" + (f" ({goldfish['tool']})" if custom else ""),
      f"*   Model requested: {goldfish['model']} ({goldfish['family']} family)",
      f"*   Access: {goldfish['access']}",
      "*   Isolation limits: "
      f"{(WRITE_LIMITS if writes else LIMITS)[goldfish['cli']]}",
  ]
  if writes:
    lines.append(f"*   Approved spec: {approval[0]}")
  if failures:
    lines.append(f"*   Failed attempts: {'; '.join(failures)}")
  if changes:
    lines += ["", "## Unexpected changes (tell the user)", "",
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


def status(completed: bool, partial: bool) -> str:
  if completed:
    return "completed"
  return ("failed (check the working tree for partial changes)" if partial
          else "not run")


def review_problem(roster: dict, reviewer: str, writer: str) -> str:
  """Return why this reviewer cannot review that writer's code."""
  if writer not in roster or roster[writer]["access"] != "write":
    return f"{writer}: not a Goldfish with write access"
  if roster[reviewer]["access"] != "read":
    return f"{reviewer}: a reviewer must have read access"
  if roster[reviewer]["family"] == roster[writer]["family"]:
    return f"{reviewer}: choose a model family other than the writer's"
  return ""


def main(argv: list) -> int:
  listing = len(argv) == 2 and argv[1] == "list"
  options = dict(zip(argv[4::2], argv[5::2]))
  if not listing and not (
      len(argv) >= 4 and argv[1] == "run" and len(argv) % 2 == 0
      and len(options) == (len(argv) - 4) // 2
      and set(options) <= {"--spec", "--review-of"}):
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
    if "--spec" in options and roster[name]["access"] != "write":
      print(f"{name}: --spec is only for a writer", file=sys.stderr)
      return 2
    if "--review-of" in options:
      wrong = review_problem(roster, name, options["--review-of"])
      if wrong:
        print(wrong, file=sys.stderr)
        return 2
    brief = Path(argv[3]).read_text(encoding="utf-8")
    if not brief.strip():
      print("The brief is empty", file=sys.stderr)
      return 2
  except (rosters.RosterError, OSError, UnicodeDecodeError) as error:
    print(f"Invalid request: {error}", file=sys.stderr)
    return 2
  try:
    completed, path = run(name, roster[name], workspace, brief,
                          spec=options.get("--spec"))
  except (Refused, permissions.PermissionStoreError, OSError) as error:
    print(f"Not started: {error}", file=sys.stderr)
    return 2
  print(f"{'completed' if completed else 'not completed'}: {path}")
  return 0 if completed else 1


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
