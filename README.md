# jython-ai-harness

An AI harness for developing Jython 3, the `main` branch of
[jython/jython](https://github.com/jython/jython), packaged as a plugin for
Claude Code. It adds nothing to the Jython repository.

| Part | Purpose |
|---|---|
| `guide.md` | How to build, test and contribute; loaded at the start of each session |
| `skills/` | Porting from CPython, implementing an opcode, adding a Python example test |
| `hooks/` | Guard generated and reference files, the CPython version, and the testing bar |
| `tools/` | `pydiff.py` (compare Jython with CPython), `cpython_target.py`, `bar_guard.py` |

It acts only in a checkout that has `core/core.gradle` and whose
`unit-tests.yml` names Python 3.11. Anywhere else, Jython 2 (`master`)
included, the hooks do nothing and the tools refuse to run. The skills are
still listed there.

## Prerequisites

- `git` and `python3` (3.9 or later) on PATH.
- CPython 3.11, named in `~/.gradle/gradle.properties` as
  `jython.cpython=/path/to/python3.11`.
- A JDK 17 to run Gradle.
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

## Changing the harness

With a marketplace added from a local path, Claude Code reads these files in
place: edits apply at the next session, or after `/reload-plugins`. Check them
with:

    python3 -m unittest discover tests
    claude plugin validate --strict .

When Jython's target version changes, update `SUPPORTED` in
`tools/checkout.py` along with the guide and skills.

## Origin

Extracted from the `basic_ai_harness` branch of fwierzbicki/jython at commit
a7ce8b650.

## License

MIT-0 (MIT No Attribution): see `LICENSE.txt`. Jython itself has its own license.
