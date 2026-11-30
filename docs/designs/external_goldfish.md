# External Goldfish: Cross-Vendor Reviewers and Workers

*   **Author:** [@msmidhunms](https://github.com/msmidhunms)
*   **Status:** Draft
*   **Date:** 2026-11-30

--------------------------------------------------------------------------------

## Overview

This opt-in feature lets the Elephant, a Claude Opus main session in Claude
Code, send Goldfish tasks to models from other vendors. It runs each Goldfish
through a command-line tool: Codex CLI, Antigravity CLI (`agy`), or a tool the
user configures for open-source models. The user talks only to the main session.

## The Problem

EGM spawns Goldfish with the host's own subagent tool, so a Claude Code session
gets Claude reviewers. Users who pay for several model subscriptions cannot
choose a model for each reviewer by its strengths. Running other tools by hand
also repeats the same permission questions.

## Goals

*   A roster names each external model, its strengths, and its access level.
*   The Elephant picks a Goldfish from the roster for each task.
*   External Goldfish can run EGM reviewer personas on a design document.
*   After the user approves a reviewed design, external Goldfish can implement
    it. A model from a different family reviews the code.
*   Runs use each tool's saved subscription login.
*   Allow and deny decisions are saved per project and asked once.
*   Without a project opt-in, EGM behaves as it does today.

## Non-Goals

*   Changing reviewer personas or document standards.
*   Billing through vendor API keys.
*   Native Windows support. The permission store uses POSIX file locks.
*   Acting as a security sandbox. Use a container or VM for untrusted code.
*   Automatic commit, push, or deployment.

## Open Questions

*   **Instruction files in `agy`**: Can a run skip workspace instruction files?
    Until this is verified, an `agy` review must state that its context
    isolation is not verified.
*   **Instruction files in Codex**: Which setting reliably stops `codex exec`
    from loading `AGENTS.md`? Verify it with the installed version.
*   **`agy` denial text**: The format of a headless denial notice is not
    verified. The Elephant reads the notice until a real sample exists.
*   **Headless `agy` permissions**: Users report that some `agy` versions do
    not apply saved `allow` rules in headless runs. Verify `allow` and `deny`
    with the installed version.
*   **Claude Code reload**: Does a running session apply changed local settings?
*   **Read-only mode in `agy`**: Does plan mode block every file write in a
    headless run?

## Critical User Journeys (CUJs)

### CUJ 1: Cross-vendor design review

*   **Given**: A design document and a project that opted in.
*   **When**: The user runs a design review.
*   **Then**: Each external reviewer starts a fresh session with its persona,
    the document, and approved context. A reviewer that cannot run is recorded
    as `not run`.

### CUJ 2: Implementation after approval

*   **Given**: The user approved the reviewed design.
*   **When**: The user asks the main session to implement it.
*   **Then**: One writing Goldfish works at a time. The Elephant checks the diff
    and tests, and another model family reviews the code.

### CUJ 3: A permission is asked once

*   **Given**: A tool blocks an action that has no saved decision.
*   **When**: The user types `allow p1` or `deny p1`.
*   **Then**: The decision is saved for the project, and the same rule is not
    asked again.

## Technical Plan (Architecture)

```text
User <-> Elephant (Claude Opus main session)
              |-- native EGM Goldfish (host subagents, unchanged)
              |-- dispatcher --> codex exec | agy -p | custom CLI
                      |-- roster              (model, strengths, access)
                      |-- permission store    (outside the workspace)
                      |-- <workspace>/.egm/   (roster override, tasks, runs)
```

*   **Opt-in**: The feature is available only when the workspace has
    `.egm/roster.json`. That file can come with a cloned repository, so each
    review also asks the user before it sends anything to an external model.
    Native reviewers are the default, including when no one can answer.
*   **Location**: The code lives in `external_goldfish/` at the plugin root. It
    takes the workspace as an argument. In an installed plugin, the code is
    outside the workspace that a writing Goldfish can change.
*   **Custom tools**: Their commands come only from `~/.egm/tools.json`. A
    workspace roster names a tool but cannot define its command, so a cloned
    repository cannot choose which program runs. Read-only access is not
    enforced for a custom tool.
*   **Isolation**: Each review is a new process with no resumed conversation.
    The brief holds only the persona and standard text, the target path and line
    range, and approved context paths. The target and context must be inside the
    workspace. Reviewers run read-only. This is weaker than the native Claude
    adapters, which restrict reviewer tools. Reports must name the tool and
    model, and state any isolation limit that applies.
*   **No silent substitution**: A failed, timed-out, or empty read-only run is
    retried once, then recorded as `not run`. A writer is not retried, because
    it may have left partial changes. The Elephant does not replace a failed run
    with its own work.
*   **Permissions**: A Claude Code `UserPromptSubmit` hook records a decision
    when the whole submitted message is one. The user turns it on with
    `setup.py`. Claude Code also runs this hook for scheduled prompts, subagent
    reports, and messages from other sessions, and its documented input does not
    say where a message came from. A `PreToolUse` guard therefore blocks
    scheduling or sending a decision, and deny rules cover direct changes. These
    reduce the risk but cannot prove that the user typed a message. Some
    destructive commands are always denied. Only listed command forms and
    narrow, unprotected targets can be saved as allowed. Saved rules are copied
    to the Claude Code local settings. They are added to the global `agy`
    settings for one run at a time, so other `agy` sessions see them during that
    run. A read-only run gets no `write_file` allow. Each tool matches rules in
    its own way, which can be wider than here. Codex keeps its own sandbox.
    Custom tools receive the denied list as instructions only.
*   **Tamper check**: After the process ends, changed control files in the
    workspace and `~/.egm/tools.json` are put back, and the changed version is
    saved under `.egm/runs/`. In the permission store, only changes that allow
    more are undone. Changes to other tools' settings in the home folder are
    reported only. The check cannot tell who made a change, so edits by the user
    or the Elephant during a run are also undone. It runs after the process ends
    and is not a sandbox.
*   **Writers**: A writing run needs the user's approval of the exact spec
    version, given as a typed `allow` for `implement(path#hash)`. The dispatcher
    sends the approved text to the writer and runs one writer at a time in a
    project. It reports changed commits or branches but undoes none. With
    `--review-of`, it rejects a reviewer from the writer's model family.
    `external_goldfish/orchestration.md` tells the Elephant how to verify work,
    ask for permissions, and keep notes in `.egm/memory.md`. The approval has
    the same limits as other permission replies, and the orchestration steps are
    instructions only.

## Alternatives Considered

### Alternative A: Host subagents only

*   **Pros**: Native tool restrictions and no extra setup.
*   **Cons**: Models are limited to what the host offers.
*   **Reason for Rejection**: Rejected by author: it does not meet the
    cross-vendor goal.

### Alternative B: An API gateway for all models

*   **Pros**: One interface for every model.
*   **Cons**: Usually needs API keys and billing for each use.
*   **Reason for Rejection**: Rejected by author: the intended setup uses
    subscription logins.

--------------------------------------------------------------------------------

## Non-Functional Requirements

*   **Privacy**: The target document, referenced files, and any file a Goldfish
    reads can be sent to that model's provider. The user guide must say this.
*   **Security**: A saved `allow` for a test command also runs whatever the
    project's test code contains. Command matching can be bypassed.
*   **Rollback**: Remove `.egm/roster.json` to return to native EGM. Remove the
    permission hook from the project settings if it was added.

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Each step is one commit.

| Step | Target files | Change |
| :--- | :----------- | :----- |
| 1 | `docs/designs/external_goldfish.md`, `docs/designs/README.md` | This design and its index row. |
| 2 | `external_goldfish/roster.json`, `external_goldfish/roster.py` | Roster, project override, and validation. |
| 3 | `external_goldfish/dispatch.py` | Read-only Codex and `agy` runs and failure reports. |
| 4 | `external_goldfish/dispatch.py`, `external_goldfish/roster.py` | Local and custom open-source tools. |
| 5 | `external_goldfish/review.py` | Persona review briefs and `not run` records. |
| 6 | `skills/egm-review/SKILL.md`, `skills/egm-review-loop/SKILL.md`, `resources/execution_instructions.md` | Opt-in routing to external reviewers. |
| 7 | `external_goldfish/permissions.py` | Saved decisions, fixed denies, and rule validation. |
| 8 | `external_goldfish/permissions.py`, `external_goldfish/setup.py` | User-typed decisions and opt-in hook setup. |
| 9 | `external_goldfish/permissions.py`, `external_goldfish/dispatch.py` | Rules for `agy` runs and Claude Code. |
| 10 | `external_goldfish/guard.py`, `external_goldfish/dispatch.py` | Restore and report changed control files. |
| 11 | `external_goldfish/dispatch.py`, `external_goldfish/permissions.py`, `external_goldfish/roster.json`, `external_goldfish/orchestration.md` | Write access, spec approval, code review, permission requests, and project memory. |
| 12 | `scripts/pack_plugin.py`, `docs/external_goldfish.md`, `docs/index.md`, `external_goldfish/setup.py` | Runtime packaging, user guide, and hooks that stay harmless if the plugin moves. |

Steps 2 to 5 and 7 to 12 also add or extend tests under `tests/unit/`.

### Verification Plan

*   **Unit Tests**: `pytest`. Tool runs use fake command-line programs.
*   **Static Analysis & Linting**: `ruff check external_goldfish tests/unit`.
*   **E2E/Integration**: The author runs each real tool by hand and records the
    version and result. Write `not run` for any check that was not run. This
    includes fresh context, read-only access, a blocked action, and a typed
    permission decision.
