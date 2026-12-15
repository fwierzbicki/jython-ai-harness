# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Python snippets that Jython can be fairly asked to run today."""

import json, re, subprocess

FRAME = "core/src/main/java/org/python/core/CPython311Frame.java"

# What any port inherits from the rest of Jython, whatever its quality
LIMITS = """\
- Only expression statements and simple assignments run. There is no def,
  lambda, class, for, import, try, f-string, chained comparison or chained
  assignment, and no dict display of two or more constant keys.
- The binary operators are + - * & | ^ only.
- A list, tuple or bytes has no useful repr, and a non-ASCII str prints
  escaped. Compare a list, tuple or str with ==, and index a bytes.
- bytes == bytes, len(dict), dict iteration, type(x), and calling a type such
  as int(...) or list(...) do not work. float and None do not work as dict keys.
- The wording of errors is wrong throughout for a wrong number of arguments, an
  unknown keyword, an argument that cannot be converted to int, and any message
  that names NoneType.
- Sizes beyond a Java int are not supported.
"""

# Run by the target CPython: the opcodes each source uses, or null if invalid
OPCODES = """
import dis, json, sys, warnings
warnings.simplefilter("ignore")
def ops(source):
    try:
        return sorted({i.opname + (" " + i.argrepr if i.opname == "BINARY_OP" else "")
                       for line in source.splitlines()
                       for i in dis.get_instructions(compile(line, "probe", "single"))})
    except (SyntaxError, ValueError):
        return None
json.dump([ops(s) for s in json.load(sys.stdin)], sys.stdout)
"""
BINARY = {"+": "NB_ADD", "-": "NB_SUBTRACT", "*": "NB_MULTIPLY",
          "&": "NB_AND", "|": "NB_OR", "^": "NB_XOR"}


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
            result.append(["not a series of one-line statements"])
            continue
        missing = []
        for op in used:
            name, _, arg = op.partition(" ")
            if (BINARY.get(arg) if name == "BINARY_OP" else name) not in known:
                missing.append(op)
        result.append(missing)
    return result
