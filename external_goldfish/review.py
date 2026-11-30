# SPDX-License-Identifier: Apache-2.0

"""Run EGM reviewer personas on external Goldfish.

Usage:
  python3 review.py <workspace> <document> --reviewer <persona>=<goldfish>
      [--reviewer ...] [--lines <first>-<last>] [--context <path> ...]

Exit code 0 means every reviewer completed, 1 means at least one was not run,
and 2 means the request or roster is invalid. Reviewers run one at a time.
"""

import argparse
import os
from pathlib import Path
import sys
import tempfile
import time

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import dispatch  # noqa: E402
import roster as rosters  # noqa: E402

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
# Each persona and its default standard, as in the egm-review stage table.
PERSONAS = {
    "codebase_details": "implementation-readiness-standard",
    "comprehension": None,
    "design_critic": "feature-spec-standard",
    "implementation_readiness": "implementation-readiness-standard",
    "inventive_catalyst": None,
    "structural": "feature-spec-standard",
    "style": None,
    "zoom_out": "zoom-out-standard",
}
# These personas must search the code to do their job.
SEARCHERS = ("codebase_details", "zoom_out")
# It tests whether the document explains itself, so it gets nothing else.
NO_CONTEXT = "comprehension"
INCOMPLETE = "INCOMPLETE"


class ReviewError(ValueError):
  """The review request is invalid."""


def inside(workspace: Path, name: str, file_only: bool = False) -> str:
  """Return a path relative to the workspace, following symbolic links."""
  path = (workspace / name).resolve()
  if not path.is_relative_to(workspace):
    raise ReviewError(f"{name}: must be inside the workspace")
  if not (path.is_file() if file_only else path.exists()):
    raise ReviewError(f"{name}: not found" + (" as a file" if file_only else ""))
  relative = path.relative_to(workspace)
  if relative.parts[:1] == (".egm",):
    raise ReviewError(f"{name}: the .egm folder is not review context")
  if not relative.as_posix().isprintable():
    raise ReviewError(f"{name!r}: unsupported characters in the path")
  return relative.as_posix()


def line_range(workspace: Path, target: str, lines: str | None) -> str:
  if lines is None:
    return "the full file"
  first, _, last = lines.partition("-")
  total = len((workspace / target).read_text(
      encoding="utf-8", errors="replace").splitlines())
  if not (first.isdecimal() and last.isdecimal()
          and 1 <= int(first) <= int(last) <= total):
    raise ReviewError(f"--lines must be <first>-<last> within 1-{total}")
  return f"lines {int(first)} to {int(last)}"


def persona_text(persona: str, root: Path = PLUGIN_ROOT) -> str:
  """Return the persona instructions without their YAML frontmatter."""
  text = (root / "agents" / f"{persona}.md").read_text(encoding="utf-8")
  if text.startswith("---\n"):
    text = text.split("\n---\n", 1)[1]
  return text.strip()


def brief(persona: str, target: str, scope: str, context: list) -> str:
  """Build a brief from the bundled persona, never from workspace copies."""
  parts = [
      "Mode: REVIEW",
      "Follow the persona below. Your final message is your report.",
      f"If you cannot read the target or a context file, start your report with "
      f"the word {INCOMPLETE} and name the file.",
      f"Target document: {target}\nScope: {scope}",
  ]
  if persona == NO_CONTEXT:
    parts.append("Read only the target document. You get no other context.")
  elif context:
    parts.append("Context to read first:\n" + "\n".join(f"- {c}" for c in context))
  else:
    parts.append("Context: no additional context.")
  if persona in SEARCHERS:
    parts.append("You may search and read the project's code.")
  parts.append(f"## Persona\n\n{persona_text(persona)}")
  standard = PERSONAS[persona]
  if standard:
    path = PLUGIN_ROOT / "resources" / "document_standards" / f"{standard}.md"
    parts.append(f"## Target Standard\n\n{path.read_text(encoding='utf-8').strip()}")
  return "\n\n".join(parts)


def check(report: str) -> str:
  """Reject a report in which the reviewer says it could not read a file."""
  start = report.lstrip(" \n#*_>`").upper()
  return "incomplete review" if start.startswith(INCOMPLETE) else ""


def assignments(values: list, roster: dict) -> list:
  pairs = []
  for value in values:
    persona, _, name = value.partition("=")
    if persona not in PERSONAS:
      raise ReviewError(f"unknown persona {persona!r}; choose from: "
                        f"{', '.join(PERSONAS)}")
    if name not in roster:
      raise ReviewError(f"unknown Goldfish {name!r}")
    if roster[name]["access"] != "read":
      raise ReviewError(f"{name}: a reviewer must have read access")
    if persona in [p for p, _ in pairs]:
      raise ReviewError(f"{persona}: listed more than once")
    pairs.append((persona, name))
  return pairs


def summarize(workspace: Path, target: str, scope: str, results: list) -> Path:
  lines = ["# External Goldfish Review", "",
           f"*   Target: {target}", f"*   Scope: {scope}", "",
           "| Reviewer | Goldfish | Family | Status | Report |",
           "| :--- | :--- | :--- | :--- | :--- |"]
  lines += [f"| {persona} | {name} | {family} | "
            f"{'completed' if completed else 'not run'} | {path.name} |"
            for persona, name, family, completed, path in results]
  missing = [f"{r[0]}: not run" for r in results if not r[3]]
  if missing:
    lines += ["", f"**Failed Reviewers:** {'; '.join(missing)}. A reviewer that "
              "did not run is not a reviewer with zero findings."]
  handle, path = tempfile.mkstemp(
      prefix=f"{time.strftime('%Y%m%d-%H%M%S')}-review-", suffix=".md",
      dir=workspace / ".egm" / "runs")
  with os.fdopen(handle, "w", encoding="utf-8") as summary:
    summary.write("\n".join(lines) + "\n")
  return Path(path)


def main(argv: list) -> int:
  parser = argparse.ArgumentParser(
      description=__doc__, allow_abbrev=False,
      formatter_class=argparse.RawDescriptionHelpFormatter)
  parser.add_argument("workspace", type=Path)
  parser.add_argument("document")
  parser.add_argument("--reviewer", action="append", required=True)
  parser.add_argument("--lines")
  parser.add_argument("--context", action="append", default=[])
  args = parser.parse_args(argv)
  workspace = args.workspace.resolve()
  try:
    roster = rosters.load(workspace)
    if roster is None:
      raise ReviewError(
          f"External Goldfish are off: no {rosters.PROJECT_ROSTER.as_posix()}")
    # Check the whole request before any model runs.
    pairs = assignments(args.reviewer, roster)
    target = inside(workspace, args.document, file_only=True)
    scope = line_range(workspace, target, args.lines)
    context = [inside(workspace, c) for c in args.context]
    briefs = [(p, n, brief(p, target, scope, context)) for p, n in pairs]
  except (ReviewError, rosters.RosterError, OSError, UnicodeDecodeError) as error:
    print(f"Invalid request: {error}", file=sys.stderr)
    return 2
  results = []
  for persona, name, text in briefs:
    completed, path = dispatch.run(name, roster[name], workspace, text,
                                   check=check)
    print(f"{persona}: {'completed' if completed else 'not run'}: {path}",
          flush=True)
    results.append((persona, name, roster[name]["family"], completed, path))
  print(f"Summary: {summarize(workspace, target, scope, results)}")
  return 0 if all(r[3] for r in results) else 1


if __name__ == "__main__":
  raise SystemExit(main(sys.argv[1:]))
