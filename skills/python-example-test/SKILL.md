---
name: python-example-test
description: Add an end-to-end test that runs a Python program on CPython 3.11 and on Jython and compares the resulting globals. Use when a behaviour of the interpreter needs a regression test, or another skill calls for a red test of executed Python.
---

# Python example test

`CPython311CodeTest` is the project's differential test. The build has CPython
compile and run each `core/src/test/pythonExample/*.py`, marshalling the module
globals it ends with (`compile_examples.py`). The test runs the same code object
on Jython and asserts every CPython global exists with an equal value.

1. **Write the example** at `core/src/test/pythonExample/<name>.py`, headed
   `# <name>.py` and a one-line purpose. Module-level code only; the evidence
   is the globals left at the end, so assign each interesting result to a
   variable. Every global left behind must be a type Jython's `marshal` reads
   (the `register(...)` calls in `org/python/modules/MarshalModule.java`: today bool, int,
   float, str, bytes, None, and tuple/list/dict of those). `del` anything else
   (functions, classes, modules, sets, complex) before the end, or the build
   fails in `compile_examples` or the test fails reading the result.
   Done when `python3.11 core/src/test/pythonExample/<name>.py` runs cleanly.

2. **Register it.** An example runs only when its name is in a `@ValueSource`
   of `core/src/test/java/org/python/core/CPython311CodeTest.java`:
   `executeSimple` for straight-line code, `executeBranchAndLoop` for jumps
   and loops, `executeComplex` when it defines functions, or a new
   parameterized method beside them for a new category.
   Done when the name appears in exactly one of those lists.

3. **Confirm it reaches the bytecode intended.** Build test resources
   (`./gradlew :core:processTestResources`) and read
   `core/build/generated/sources/pythonExample/test/__pycache__/<name>.cpython-311.dis`.
   Done when the opcodes you meant to exercise appear in the listing.

4. **Run it:** `./gradlew :core:test --tests 'org.python.core.CPython311CodeTest'`.
   Done when the new case is reported: green for a regression test, or red
   on exactly the behaviour you are about to implement.
