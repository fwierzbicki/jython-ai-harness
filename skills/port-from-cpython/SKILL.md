---
name: port-from-cpython
description: Implement or extend a Python built-in type, method, function or module in core/ by porting its CPython 3.11 behaviour. Use when adding a method to str/int/list/dict etc., a builtin, an exception, a module, or an abstract-API function (PyNumber, PySequence, Abstract) that Jython lacks.
---

# Port from CPython

CPython 3.11 is the specification: Jython's behaviour, error types and error
messages should be indistinguishable from it. Jython 2 code in `src/` is prior
art for the Java side only; its semantics are Python 2 (str/bytes, int/long),
so where it disagrees with CPython 3.11, CPython wins.

1. **Read the spec.** Find the C implementation in `../cpython` (types in
   `Objects/<type>object.c`, builtins in `Python/bltinmodule.c`, the abstract
   API in `Objects/abstract.c`, modules in `Modules/`) and the tests that pin
   its edge cases in `../cpython/Lib/test/test_<topic>.py`. Read the Jython 2
   counterpart in `src/org/python/` if one exists.
   Done when you can list the argument forms, return values, and each error
   (type and exact message) the C code raises.

2. **Find its home in `core/`.** Read the class you are extending and one
   finished neighbour before writing; the conventions live there:
   - a type is `Py<Name>.java` holding
     `public static final PyType TYPE = PyType.fromSpec(new TypeSpec("name", MethodHandles.lookup()))`,
     with `.add(Feature...)` or `.remove(Feature...)` for its flags;
   - special methods are private methods named as in Python (`__len__`,
     `__add__`), found by name, whose signatures must match their constant
     in `kernel/SpecialMethod.java`;
   - other methods carry `@PythonMethod` and the parameter annotations in
     `types/Exposed.java` (`@Default`, `@Name`, `@PositionalOnly`, ...);
   - `str`, `int` and `float` have a second version of each method for the
     Java class they adopt (`String self`, ...). Exactly one is the primary;
     the other says `primary = false`, and annotations on its parameters are
     ignored. Compare `strip` in `PyUnicode.java`;
   - arithmetic for `float`, `int` and `str` is generated: change
     `build-tools/python/lib/core/<Type>.py` or the hand-written half in
     `core/src/main/javaTemplate/`, never the output under `build/`.
   A method that is already exposed may still be wrong. The usual fault is an
   optional argument with no `@Default` on the primary, which makes it
   required ("find() takes 3 arguments (2 given)"). Try every argument form
   from step 1 with `pydiff` and treat each difference as part of the port.
   Done when you know which file each piece goes in and what already works.

3. **Write the tests first** in the matching JUnit class under
   `core/src/test/java/org/python/` (or a new `<Name>Test.java` beside it),
   covering the cases from step 1, including the errors. Done when they fail.

4. **Port it.** Keep the C function's structure where Java allows, so a
   reader can follow the two side by side, and mark each port:
   `// Compare CPython <c_function> in <file>.c`. Raise the same exception
   type with the same message text: `throw PyErr.format(PyExc.<Type>, ...)`.
   Done when the new tests pass.

5. **Have a fresh reviewer try to break it.** Your tests encode your own
   reading of the C code, so passing them shows only that you agree with
   yourself. Skip this step for a port with no branching (a one-line
   delegation); otherwise give a reviewer that has none of your context
   (in Claude Code, a subagent) this brief, with the paths filled in:

   > You are checking a Java port of CPython 3.11 behaviour for divergence.
   > Specification: `<C function(s)>` in `../cpython/<file>.c`.
   > Port: `<method(s)>` in `core/src/main/java/<path>.java`.
   > Existing tests: `<test file>`. Read all three; change nothing.
   > Find inputs where the port behaves differently from CPython: a different
   > result, exception type or message, or a case CPython handles that the
   > port does not. Look hardest at argument conversion (`__index__`,
   > subclasses of int/str, bool), negative and huge values, empty inputs,
   > `None` defaults, overflow, and the order in which errors are checked.
   > Report each as a Python snippet, the output CPython 3.11 gives, and
   > the line of Java you expect to differ. Report nothing you cannot tie
   > to a line of the C source.

   Check every reported case yourself, with `python3.11 -c` for the CPython
   side and a test or `pydiff` for the Jython side. A confirmed divergence
   becomes a test, red first, then a fix; a refuted one is dropped. Run one
   more round only if the first confirmed something.
   Done when each reported case is confirmed (and tested) or refuted.

6. **Verify against CPython.** Run `./gradlew :core:test`, then
   `python3 "${CLAUDE_PLUGIN_ROOT}/tools/pydiff.py" -c '...'` on the cases where the interpreter can
   already reach the code. Done when both pass and every case from steps 1
   and 5 is covered by a test.
