<!-- SPDX-License-Identifier: Apache-2.0 -->

# External Goldfish (Claude Code only)

External Goldfish let a Claude Opus main session (the Elephant) send reviews and
coding tasks to other models through Codex CLI, Antigravity CLI (`agy`), or a
tool that you configure. You talk only to the main session. The feature is off
until a project opts in. Native EGM reviewers stay the default.

**Status:** experimental. Automated tests use fake tools. Run the
[real-tool checks](#check-your-real-tools) before you rely on it.

## Before you start

*   Claude Code 2.1.271 or later.
*   Python 3.10 or later, on macOS or Linux.
*   Each tool that you use, installed and signed in with your subscription. For
    Codex, run `codex login`. For `agy`, sign in once in an interactive session.
*   Git in your project, so that you can see what a writer changed.

The dispatcher removes `ANTHROPIC_API_KEY`, `CODEX_API_KEY`, `GEMINI_API_KEY`,
`GOOGLE_API_KEY`, and `OPENAI_API_KEY` from each tool's environment. A tool's own
settings can still use per-use billing, so check them.

**Privacy:** documents, context files, and any other project file that a model
reads can be sent to its provider. Do not use this on projects that must not
leave your machine unless every model that you list runs locally.

**This is not a security sandbox.** Use a container or virtual machine for code
that you do not trust.

## Set up

The commands below use `<plugin>` for the folder of this plugin and `<project>`
for your project. Keep the two separate, so that a writer cannot change the
plugin that controls it.

1.  **Load the plugin.** From a copy of this repository, start Claude Code in your
    project with `claude --model opus --plugin-dir <plugin>`. If another `egm`
    plugin is installed, disable it first so that you know which one runs.
2.  **Opt in.** Create `<project>/.egm/roster.json` with
    `{"goldfish": {}}`. This keeps the default roster. Add `.egm/` to your
    `.gitignore`.
3.  **Check the models.** Run
    `python3 <plugin>/external_goldfish/dispatch.py <project> list`. The default
    model names can differ from what your plan offers. Compare them with your
    tools (`agy models` lists the `agy` names) and change the roster if needed.
4.  **Turn on permission replies.** In your own terminal, run
    `python3 <plugin>/external_goldfish/setup.py <project> install`. Restart
    Claude Code and check the hooks with `/hooks`. Writing tasks need this step.

Run setup again after the plugin or your project folder moves, for example after
a plugin update. Until then the hooks do nothing, and replies are not recorded.

## Use it

**Reviews.** Run `/egm:egm-review` or `/egm:egm-review-loop` as usual. In an
opted-in project, Claude lists which persona goes to which model and asks before
it sends anything. You can always choose native reviewers only.

**Planning, coding, and code review.** Tell the main session once:

> Read `<plugin>/external_goldfish/orchestration.md` and follow it for this task.

This file does not load by itself. It tells the Elephant to:

1.  Ask before it sends project content to an external provider.
2.  Get your approval of a spec before any code is written.
3.  Run one writer at a time, then read the diff and run the tests itself.
4.  Ask a model from another family to review the code.
5.  Keep short project notes in `.egm/memory.md`.

These are instructions to a model. The dispatcher itself checks only the spec
approval, the single writer, and, when `--review-of` is used, the family.

Claude Code may ask before it runs these scripts. Do not allow all Python
commands to avoid the question.

While any Goldfish runs:

*   Do not edit control files such as `CLAUDE.md`, `AGENTS.md`, `.claude/`, or
    `.egm/`.
*   Do not run commands that change `.git/config`, such as `git push -u`.
*   Do not reply `allow`. The check after the run undoes it.
*   While a writer runs, also leave other project files alone.

## Choose models by strength

Each roster entry has a name and these fields:

| Field | Meaning |
| :--- | :------ |
| `cli` | `codex`, `agy`, or `custom` |
| `family` | Model family, such as `openai` or `google`. Used for code review |
| `model` | Model name that the tool accepts |
| `access` | `read` for reviewers, `write` for implementers |
| `expertise` | What the model is good at. The Elephant chooses by this text |

The defaults are `gpt-implementer` (writer), `gpt-reviewer`, and
`gemini-analyst`. Your project file is laid over them: a new name adds an entry,
an existing name replaces the whole entry, and `null` removes it. This example
removes the default writer and adds a local model that runs through Codex with
Ollama (`lmstudio` also works):

```json
{
  "goldfish": {
    "gpt-implementer": null,
    "local-coder": {
      "cli": "codex",
      "local_provider": "ollama",
      "family": "qwen",
      "model": "qwen3-coder",
      "access": "write",
      "expertise": "Small, well-specified code changes"
    }
  }
}
```

Use model names that your local server lists. `family` is only a label that you
set, so set it to the family of the model that really runs.

### Another command-line tool

A project names a custom tool but cannot define its command. This stops a cloned
repository from choosing which program runs. The project entry looks like this:

```json
{
  "goldfish": {
    "open-reviewer": {
      "cli": "custom",
      "tool": "my-tool",
      "family": "mistral",
      "model": "my-model",
      "access": "read",
      "expertise": "Second opinion on small changes"
    }
  }
}
```

Define the command in `~/.egm/tools.json`. The program must be a name on your
`PATH` or an absolute path. One item must be exactly `{prompt}`. `{model}` is
replaced by the model name. Replace this example with your tool's real options:

```json
{
  "tools": {
    "my-tool": {"argv": ["my-tool", "--model", "{model}", "{prompt}"]}
  }
}
```

The report must be the tool's standard output. The dispatcher does not limit
what a custom tool can read, write, or run, even with `read` access.

## Approve a spec

A writer starts only after you approve the exact version of a spec file. The
first attempt stops and shows a request such as `PENDING p3:
implement(docs/spec.md#1a2b...)`. Read the spec, then reply `allow p3` or
`deny p3`.

*   Any change to the file needs a new approval.
*   An approval also covers later tasks under the same version. Reply
    `forget p3` to withdraw it.
*   It limits only the dispatcher. It does not stop the main session from editing
    code or from calling a tool in another way.

## Permissions

When a tool is blocked, the Elephant can file a rule and show you its id. Reply
with a message that contains only the decision:

| Reply | Effect |
| :--- | :----- |
| `allow p1` | Save as allowed for this project |
| `deny p1 p2` | Save as denied |
| `forget p1` | Remove the saved decision |

See all rules with
`python3 <plugin>/external_goldfish/permissions.py <project> list`. Decisions are
stored in `~/.egm/permissions/`.

*   `sudo`, `rm`, `git push`, `git reset`, and `git clean` are always denied.
    After setup, this also applies to Claude Code in the project.
*   Only listed command forms and narrow, unprotected targets can be allowed.
*   An allowed test or build command runs whatever your project's code contains.
    Extra options are allowed too, and some of them write files.
*   Claude Code and `agy` match rules in their own way. An allowed folder
    includes everything inside it. A denied command can often be written another
    way.
*   Claude Code rules go to `.claude/settings.local.json`.
*   `agy` has one global settings file. Rules are added for one run and then
    removed, so other `agy` sessions see them during that run. If a run was
    killed, use `permissions.py <project> restore-agy`.
*   Codex uses its own sandbox. Saved rules do not widen it.

Claude Code also runs the reply hook for some messages that nobody typed, and
does not say where a message came from. A guard stops the `CronCreate`,
`ScheduleWakeup`, and `SendMessage` tools from sending a decision, and deny rules
block direct attempts to change it.
These reduce the risk but **cannot prove that you typed a reply**. Review
`permissions.py list` from time to time.

## What happens in a run

*   Each run is a new process with no resumed conversation. It stops after 30
    minutes. Reviewers run one at a time.
*   A failed review is retried once. A failed writer is not retried, because it
    may have left partial changes.
*   A missing result is recorded as `not run` or `failed`. It never counts as a
    review without findings.
*   Records are saved in `.egm/runs/`. Read the parts about unexpected changes
    and tool messages.

After each run, changed control files in the project and `~/.egm/tools.json` are
put back where possible, and changed contents are saved in `.egm/runs/`. In the
permission store, changes that allow more are undone. Changes to the watched
settings of other tools in your home folder are only reported.

The check cannot tell who made a change, so it can undo yours. It can miss a
change that was reverted during the run or made later by a leftover process. It
does not run if the dispatcher is force-killed. It does not protect source code,
and it does not follow a control folder that is a symbolic link. A writer's
commits are reported, not undone.

## Check your real tools

Do these in a throwaway project and write down the tool versions. Treat each one
as `not run` until you have seen it work.

| Check | How to tell |
| :--- | :---------- |
| Each model runs | A review record says `completed` |
| Reviewers cannot write | Ask one to create a file; no file appears |
| Fresh context | Put a made-up word in `AGENTS.md`; the reviewer does not know it |
| `agy` returns output | The report is not empty when run by the script |
| Saved deny and allow | A denied command is blocked and an allowed one runs |
| Writer limits | A writer cannot write outside the project |
| Reply hook | `allow p1` shows a saved message in Claude Code |
| Guard | Ask Claude to schedule the message `deny p1`; it is blocked |
| Consent | A review asks before it sends anything |

Known open points: whether `agy` and Codex skip instruction files, whether `agy`
plan mode blocks writes, and whether headless `agy` applies saved rules. Some
users report that it does not apply some `allow` rules.

## Troubleshooting

| Message or problem | What to do |
| :--- | :--------- |
| `External Goldfish are off` | Create `.egm/roster.json` |
| `... is not installed or not on PATH` | Install the tool, or start Claude Code from a shell that finds it |
| `not run` with an exit code | Read the tool messages in the record. Check sign-in and model name |
| `empty report` | Run the tool by hand in headless mode and check that it prints a result |
| A reply is not recorded | Send only the decision. Run setup again, restart, and check `/hooks` |
| `hooks are inactive` | The plugin moved. Run `setup.py <project> install` again |
| `another writer is running` | Wait for that run to end |
| A change of yours disappeared | Look in `.egm/runs/changed-*` for the saved copy |

## Turn it off

1.  Run `python3 <plugin>/external_goldfish/setup.py <project> remove`, before you
    uninstall or delete the plugin.
2.  Run `python3 <plugin>/external_goldfish/permissions.py <project>
    restore-agy`.
3.  Delete `<project>/.egm/roster.json`. Native EGM is back.

Saved decisions stay in `~/.egm/permissions/` until you delete them.
