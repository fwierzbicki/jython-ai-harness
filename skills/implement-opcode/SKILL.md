---
name: implement-opcode
description: Teach the bytecode interpreter (CPython311Frame) an opcode or opcode variant it lacks. Use on "unknown opcode", on MissingFeature naming an opcode or BINARY_OP argument, or when Python that CPython 3.11 runs fails in Jython's eval loop.
---

# Implement an opcode

Jython executes CPython 3.11 bytecode in `CPython311Frame.eval`, one `case`
per opcode in `core/src/main/java/org/python/core/CPython311Frame.java`. The
spec is `TARGET(<NAME>)` in `../cpython/Python/ceval.c` (3.11 has no
`bytecodes.c`), with stack effects documented in `../cpython/Doc/library/dis.rst`.

1. **Pin down the opcode.** Disassemble the failing Python with
   `python3.11 -m dis`, and read its `TARGET` block in `ceval.c` in full,
   including the macros it uses (`POP`, `PEEK`, `JUMPBY`, `DISPATCH`) and
   any inline cache it skips (`JUMPBY(INLINE_CACHE_ENTRIES_...)`).
   Done when you can draw the stack before and after, and name every C API
   function the block calls.

2. **Make it red.** Follow the `jython:python-example-test` skill with a small
   example that reaches the opcode. Done when `CPython311CodeTest` fails on
   that opcode.

3. **Write the case** in CPython's order within the switch (the cases follow
   `ceval.c` to aid comparison). Match the neighbouring cases:
   - a stack diagram comment (`// w | v | -> | w[v] |`), using `s[--sp]`,
     `s[sp++]`, `s[sp - 1]` as mapped in the comment above the switch;
   - `ip += Opcode311.INLINE_CACHE_ENTRIES_<NAME>;` wherever CPython skips
     a cache, or every later instruction is misread;
   - semantics through the abstract API (`PyNumber`, `PySequence`,
     `Abstract`, `Callables`, `Comparison`), never through a type's own
     methods. When the C function it calls has no Java counterpart yet,
     port that function first with the `jython:port-from-cpython` skill.
   - A variant still unsupported (e.g. one `BINARY_OP` argument) throws
     `MissingFeature`, so the gap is named, not mis-executed.

4. **Make it green** and widen the check: the example test, then
   `./gradlew :core:test`, then `python3 "${CLAUDE_PLUGIN_ROOT}/tools/pydiff.py"` on a few variants
   (edge values, error cases). Done when all three agree with CPython.
