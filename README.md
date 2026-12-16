# jython-ai-harness

Jython 3 needs Python's built-in methods rewritten in Java, each matching
CPython down to its error messages. The work is repetitive and easy to get
subtly wrong. This project uses Claude to do it, and checks the results against
CPython itself.

It has three parts:

- **A Claude Code plugin** for working on Jython 3 with Claude: a project guide,
  skills for common tasks, and hooks that protect generated files and the
  testing bar.
- **An autonomous port agent**, built on the Claude Agent SDK. One session
  writes probes from CPython's source, and another writes the Java without
  seeing them first. Ordinary code then runs the unit tests and compares Jython
  with CPython on the probes; Claude's opinion of its own work doesn't count.
  Failures go back for up to three repairs. Claude can set a probe aside as
  unrelated to the port, but each one is listed for a person to review.
- **Evals** that ask whether the agent is worth its extra steps. They compare it
  with a single Claude session that has only the plugin, on 24 tasks with hidden
  test cases.

**Status:** the agent and evals are built, but only the evals' pilot has been
run, and both arms solved all of it, so there is no evidence so far that the
agent beats the plugin alone. The result of the full comparison will be reported
here either way.

The harness is for the `main` branch of
[jython/jython](https://github.com/jython/jython) and adds nothing to that
repository.

| Part | Purpose |
|---|---|
| `guide.md` | How to build, test and contribute; loaded at the start of each session |
| `skills/` | Porting from CPython, implementing an opcode, adding a Python example test |
| `hooks/` | Guard generated and reference files, the CPython version, and the testing bar |
| `tools/` | `pydiff.py` (compare Jython with CPython), `cpython_target.py`, `bar_guard.py` |
| `agent/`, `evals/` | An agent that ports or finishes a method unsupervised, and the evals that measure it |

It acts only in a checkout that has `core/core.gradle` and whose
`unit-tests.yml` names Python 3.11. Anywhere else, Jython 2 (`master`)
included, the hooks do nothing and the tools refuse to run. The skills are
still listed there.

## Prerequisites

- `git` and `python3` (3.9 or later) on PATH.
- CPython 3.11, named in `~/.gradle/gradle.properties` as
  `jython.cpython=/path/to/python3.11`.
- A JDK 17, which Gradle compiles with.
- A CPython checkout beside the Jython one, at `../cpython`, on a 3.11 tag.

## Install

Clone this repository, then from the Jython checkout:

    claude plugin marketplace add /path/to/jython-ai-harness
    claude plugin install jython@jython-ai-harness --scope local

Local scope enables it for that checkout only, in
`.claude/settings.local.json`; repeat the second command in each worktree.
`main` does not ignore that file, so add it to `.git/info/exclude`.

To try it for one session: `claude --plugin-dir /path/to/jython-ai-harness`.

Do not use it on the Jython branch `basic_ai_harness`, which has its own copy
of the hooks: both would run.

### Permissions

To run the usual commands without a prompt, merge this into the checkout's
`.claude/settings.local.json`, with the real path:

    {
      "permissions": {
        "allow": [
          "Bash(./gradlew :core:*)",
          "Bash(./gradlew -q :core:*)",
          "Bash(python3 \"/path/to/jython-ai-harness/tools/pydiff.py\":*)",
          "Bash(python3 \"/path/to/jython-ai-harness/tools/cpython_target.py\":*)"
        ],
        "additionalDirectories": ["../cpython"]
      }
    }

## The port agent

`agent/` brings one method of a built-in type, or one builtin function, into line
with CPython without supervision, whether it is missing or partly wrong. It is
built on the Claude Agent SDK and is not part of the plugin.

    uv run python -m agent.port str.partition --billing plan --jython ~/src/jython

1. Code checks whether the target exists and finds the C to port.
2. A Claude session writes probes from the C. If the target exists and at least
   10 usable probes all match CPython, the agent stops and lists them: there is
   nothing to do, if you agree that they are enough.
3. A second session, which is not shown the probes, ports or finishes the target
   in an isolated copy of the checkout, following the `port-from-cpython` skill.
4. Code runs the unit tests, `bar_guard.py` and every probe on CPython and
   Jython. Claude's opinion of its own work decides nothing.
5. Failures go back to the porting session, at most three times.

A port that passes becomes the local branch `port/TARGET`. Your working tree is
not touched and nothing is pushed. Probes that Claude called unrelated to the
port are listed for you to review. Reports and transcripts are kept in
`~/.cache/jython-port-agent/reports`.

It needs [uv](https://docs.astral.sh/uv/) and, on Linux, `bubblewrap` and
`socat` for the sandbox that Claude's commands run in. Run `./gradlew
:core:test` once in the checkout first, because the copies build offline.

### Billing

`--billing` is required, so that usage never comes from the wrong place:

- `plan` uses your claude.ai sign-in and its usage limits, for personal use
  only. It refuses to start if an API key or similar credential would override
  the sign-in, and stops rather than continue on paid usage credits.
- `api` uses `ANTHROPIC_API_KEY`. `--max-usd` sets a ceiling based on the SDK's
  cost estimate, which can differ from the bill.

### Does it help?

`evals/` compares the agent (after) with one Claude session that has only the
plugin (before), on 24 targets with hidden cases answered by CPython: 12 that
exist but are partly wrong, and 12 that are missing. Only the pilot has been run,
and both arms solved all of it: there is no evidence yet that the agent is better.

    uv run python -m evals.run --pilot --billing plan --dry-run   # no usage
    uv run python -m evals.run --pilot --billing plan             # 6 runs
    uv run python -m evals.run --reduced --billing plan           # 48 runs
    uv run python -m evals.compare evals/results/reduced

Add `--jython DIR` to `evals.run` and `evals.grade` unless you are in the Jython
checkout. Repeat a command to carry on after a usage limit, or after
`--max-runs N`. An experiment keeps the Jython commit it started from (`--base`,
or `HEAD`), so you can update the checkout meanwhile. The pilot uses 3 targets of
its own and shows what a run costs; choose between `--reduced` and `--full` (144
runs) from that, before looking at which arm is ahead. Both arms get the same
model, effort, tools, sandbox, turns and time.

To find something out before measuring, such as whether a target is too easy, run
chosen targets once, in one arm if you like. These runs don't count towards a
measurement:

    uv run python -m evals.run --tasks list.sort --arm baseline --name check --billing plan

A port is *solved* when every hidden case matches, the unit tests pass in a
fresh checkout, `bar_guard.py` finds nothing and only `core/src/` and
`build-tools/` changed. Some cases of a partly wrong target pass from the start,
and breaking one means it is not solved. The secondary score is the share of the
cases failing at the start that now pass. A run in which the agent stops early,
finding nothing to do, is graded like any other. Failures of the API or the
machine are kept apart in `errors.jsonl` and retried. Don't tune the agent on
these tasks and then quote their results: that needs new tasks.

`uv run python -m evals.grade --self-check` tests the grader without Claude, on
the known-good and deliberately wrong patches in `evals/references`. They apply
to one Jython commit, at present `5d5b0d2fb`: pass it as `--base`.

## Changing the harness

With a marketplace added from a local path, Claude Code reads these files in
place: edits apply at the next session, or after `/reload-plugins`. Check them
with:

    uv run python -m unittest discover tests
    claude plugin validate --strict .

When Jython's target version changes, update `SUPPORTED` in
`tools/checkout.py` along with the guide and skills.

## Origin

Extracted from the `basic_ai_harness` branch of fwierzbicki/jython at commit
a7ce8b650.

## License

MIT-0 (MIT No Attribution): see `LICENSE.txt`. Jython itself has its own license.
