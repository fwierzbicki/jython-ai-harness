# Agent guide to Jython 3

Jython 3 is Python 3.11 for the JVM, being rebuilt in `core/`. It executes
CPython 3.11 bytecode: CPython compiles, Jython interprets. CPython 3.11 is the
specification for every behaviour, error type and error message.

## Contribution policy

- Make minimal, focused changes in the style of the surrounding code; one
  topic per PR.
- Every behaviour change comes with a test.
- A failing test is fixed in the code under test. Altering or bypassing a
  test, or removing behaviour, to make it pass is not a fix.
  `python3 "${CLAUDE_PLUGIN_ROOT}/tools/bar_guard.py"` lists staged
  changes that look like that (disabled tests, lost assertions, dropped
  examples); a commit with any of them says why in its message.

## Live code and legacy code

Only `core/` (the runtime) and `build-tools/` (code generators) are built.
`src/`, `Lib/`, `lib-python/` and the other top-level directories are Jython 2,
kept as prior art while the runtime is ported "file by file" onto the new
foundation. Read them for ideas; write new code in `core/src/main/java`.

`core` is a Java module. Under `org.python`:

| Package | Holds |
|---|---|
| `core` | Built-in types (`Py<Name>.java`), builtins and the abstract API; public means client API |
| `kernel` | How `type` and `object` work; not exported, so public here means internal |
| `types` | What a type definition uses: `TypeSpec`, `Feature`, the `Exposed` annotations |
| `support` | `MissingFeature`, `InterpreterError` and other helpers |

`InternalDocs/structure.md` maps the source and `InternalDocs/type_system.md`
explains type creation: read the second before touching `kernel` or a `TYPE`.

## CPython 3.11 is required

The build runs CPython to generate opcode constants and compile test
examples, and it must be 3.11 exactly: another version generates `Opcode3xx`
for itself and `core` fails to compile. Configure it once per machine in
`~/.gradle/gradle.properties`:

    jython.cpython=/path/to/python3.11

`python3 "${CLAUDE_PLUGIN_ROOT}/tools/cpython_target.py"` reports what the
build will use and how to fix it. Read the CPython sources from a checkout at `../cpython` pinned to a
3.11 tag (`git -C ../cpython checkout v3.11.<n>`); it is reference only.

## Build and verify

- `./gradlew :core:test`: the unit tests (JUnit 5), after `:core:kernelTest`,
  which starts the type system in a fresh JVM per class. Add
  `--tests 'org.python.core.PyListTest'` for one class. After a change to
  `kernel` or to type creation, run `:core:concurrencyTest` too.
- `python3 "${CLAUDE_PLUGIN_ROOT}/tools/pydiff.py" -c 'print([1, 2][::-1])'` (or a file): runs the
  source at a >>> prompt in CPython and in the Jython REPL and diffs stdout
  and the exceptions raised. This is the fastest check that a behaviour
  matches CPython.
- `./gradlew -q --console=plain :core:repl`: the interactive REPL.

Code targets Java 17, and Gradle compiles it with a JDK 17 toolchain, so one
must be installed even if Gradle itself runs on a newer JDK. CI runs Ubuntu
and Windows, and spell-checks `core/src` and `InternalDocs` (`codespell`).

## Generated code

Never edit anything under `build/`; change its source:

| Generated | Source |
|---|---|
| `Opcode311` | `build-tools/python/tool/opcode_gen.py`, from CPython's `opcode` module |
| `PyFloatMethods`, `PyLongMethods`, `PyUnicodeMethods` | hand-written half in `core/src/main/javaTemplate/`, operations from `build-tools/python/lib/core/<Type>.py` |
| `.pyc`/`.var`/`.dis` test material | `core/src/test/pythonExample/*.py` |

A class found in `javaTemplate/` but not `src/main/java/` is not missing.

## Conventions

- Each port names its origin: `// Compare CPython PySlice_GetIndicesEx in sliceobject.c`.
- New files start with `// Copyright (c)<year> Jython Developers.` and
  `// Licensed to PSF under a contributor agreement.`
- `MissingFeature` marks a path not yet implemented; `InterpreterError` marks
  a Jython bug.
- Raise a Python exception with `throw PyErr.format(PyExc.TypeError, "...", args)`.
  There are no Java classes `TypeError`, `ValueError` and so on: catch
  `PyBaseException` and test its type.
- Commit subjects are imperative and sentence case, without a prefix:
  "Implement flow control opcodes".

## Task guides

Use the matching skill before starting the task:

- `jython:port-from-cpython`: adding or extending a type, method, builtin,
  module or abstract-API function.
- `jython:implement-opcode`: the interpreter rejects or mis-executes bytecode
  (unknown opcode, `MissingFeature` naming an opcode).
- `jython:python-example-test`: an end-to-end test running the same Python on
  CPython and Jython.

## Guards

This guide, the skills and the tools come from the jython-ai-harness plugin,
not from the Jython repository. Its hooks deny edits under `build/` and
`../cpython`, ask before edits to Jython 2 directories or to the harness, stop
`gradlew` when the configured CPython is not 3.11, and ask before a
`git commit` that `bar_guard.py` flags.
