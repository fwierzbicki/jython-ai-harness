# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Python snippets that Jython can be fairly asked to run today."""

import json, re, subprocess

FRAME = "core/src/main/java/org/python/core/CPython311Frame.java"

# What any port inherits from the rest of Jython, whatever its quality
LIMITS = """\
- These statements run: expressions, assignment (chained and unpacking too),
  del, def, if, while and for. These do not: import, class, global, with, and
  try (nothing is ever caught). Nor do f-strings, set displays and chained
  comparison, or `not` and unary + on a variable.
- The binary operators are + - * & | ^ only, with no in-place form such as +=.
  list + list gives its items in the wrong order.
- A list or bytes has no useful repr. Inside a tuple a str prints without
  quotes and a bool as true or false, so do not gather results in a tuple: give
  each its own line. A str containing a quote, a backslash, a control character
  or a lone surrogate prints wrongly. Compare such values with == instead.
- len(dict), iterating over a dict and `in` a dict do not work. None does not
  work as a dict key, and 1.0 does not find the key 1.
- str, list, tuple and float do not convert an argument: there is no str(3),
  list("ab"), tuple([1]) or float("2.5"). slice() cannot be called at all.
- The wording of errors is wrong throughout for a wrong number of arguments, an
  unknown keyword, an argument that cannot be converted to int, and any message
  that names NoneType. A KeyError prints its key without quotes or not at all.
- Sizes beyond a Java int are not supported.
"""

# Run by the target CPython: the opcodes each source uses, or null if invalid
OPCODES = """
import codeop, dis, json, sys, types, warnings
warnings.simplefilter("ignore")
# As at the >>> prompt, a blank line (or the end) finishes a compound statement
def statements(source):
    typed = []
    for line in source.splitlines() + [""]:
        typed.append(line)
        code = codeop.compile_command("\\n".join(typed), "probe", "single")
        if code:
            yield code
            typed = []
    if typed:
        raise SyntaxError("incomplete")
def nested(code):
    yield code
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            yield from nested(const)
def ops(source):
    try:
        return sorted({i.opname + (" " + i.argrepr if i.opname == "BINARY_OP" else "")
                       for statement in statements(source) for code in nested(statement)
                       for i in dis.get_instructions(code)})
    except (SyntaxError, ValueError, OverflowError):
        return None
json.dump([ops(s) for s in json.load(sys.stdin)], sys.stdout)
"""

# Run by the target CPython: the public builtins, and methods of the types named
NAMES = """
import builtins, json, sys
names = [n for n in dir(builtins) if n[0] != "_"]
for t in sys.argv[1:]:
    names += [f"{t}.{n}" for n in dir(getattr(builtins, t)) if n[0] != "_"]
json.dump(names, sys.stdout)
"""
BINARY = {"+": "NB_ADD", "-": "NB_SUBTRACT", "*": "NB_MULTIPLY",
          "&": "NB_AND", "|": "NB_OR", "^": "NB_XOR"}


def names(cpython, types):
    """Names CPython has, as Python spells them: "ord" and "str.find"."""
    out = subprocess.run([cpython, "-c", NAMES, *types], check=True, capture_output=True,
                         text=True, encoding="utf-8")
    return json.loads(out.stdout)


def implemented(frame_source):
    """Opcodes that CPython311Frame.java handles, read from its case labels."""
    live = re.sub(r"//[^\n]*", "", frame_source)
    return set(re.findall(r"\bcase Opcode311\.([A-Z_]+)", live))


def unsupported(sources, cpython, frame_source):
    """For each source, what stops the interpreter running it ([] if nothing)."""
    out = subprocess.run([cpython, "-c", OPCODES], input=json.dumps(sources), check=True,
                         capture_output=True, text=True, encoding="utf-8")
    known = implemented(frame_source)
    result = []
    for used in json.loads(out.stdout):
        if used is None:
            result.append(["not what can be typed at a >>> prompt"])
            continue
        missing = []
        for op in used:
            name, _, arg = op.partition(" ")
            if (BINARY.get(arg) if name == "BINARY_OP" else name) not in known:
                missing.append(op)
        result.append(missing)
    return result
