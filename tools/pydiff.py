# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Run Python source through CPython and the Jython REPL and compare results.

Usage: python3 pydiff.py FILE.py | -c 'SOURCE' [--no-build]

The source is fed line by line to an interactive session in each, so
expression statements echo their values as at the >>> prompt, and a
compound statement needs a blank line after it.

Two things are compared: stdout, and the sequence of exceptions raised, as
their final "Type: message" lines (traceback frames are ignored, since Jython
does not produce them yet; a Jython internal error counts as an exception).
Exit status: 0 when both match, 1 when either differs, 2 on a setup failure.

Jython is compiled first with `./gradlew -q :core:classes` (skip with
--no-build). Both sides use the CPython the build uses (see
cpython_target.py), which must be the target version.
"""

import argparse, difflib, os, re, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkout, cpython_target  # noqa: E402

ROOT = checkout.ROOT
CORE = ROOT / "core" / "build"
CLASSPATH = os.pathsep.join(
    str(CORE / p) for p in ("classes/java/main", "resources/main"))
PROMPTS = re.compile(r"^(?:(?:>>>|\.\.\.) ?)+")
BANNER_LINES = 2  # "Jython 3 (prototype) ..." and "Ctrl-D to exit."
INTERNAL = "internal error: "  # Repl prefix for InterpreterError etc.
JVM_NOTICE = "Picked up "  # the JVM announcing JAVA_TOOL_OPTIONS


def run(argv, source, timeout=None):
    return subprocess.run(argv, input=source, capture_output=True, text=True,
                          encoding="utf-8", timeout=timeout)


def jython_stdout(raw):
    lines = raw.splitlines()[BANNER_LINES:]
    lines = [PROMPTS.sub("", line) for line in lines]
    if lines and lines[-1] == "":
        lines.pop()  # newline printed at end of input
    return lines


def cpython_exceptions(raw):
    """The "Type: message" line ending each traceback (prompts removed)."""
    lines = [PROMPTS.sub("", line) for line in raw.splitlines()]
    return [line for line in lines
            if line and not line[0].isspace() and not line.startswith("Traceback ")]


def jython_exceptions(raw):
    """Exceptions as Jython reports them, each once."""
    found = []
    for line in raw.splitlines():
        line = line.removeprefix(INTERNAL)
        if line and not line.startswith(JVM_NOTICE) and (not found or found[-1] != line):
            found.append(line)
    return found


def compare(source, exe, timeout=None):
    """Run source in both; return (what, CPython lines, Jython lines) for each
    thing compared. Jython must be built, and exe be the target CPython."""
    if not source.endswith("\n"):
        source += "\n"
    cpy = run([exe, "-i", "-q"], source, timeout)
    jy = run(["java", "-cp", CLASSPATH, f"-Djython.cpython={exe}",
              "org.python.util.Repl"], source, timeout)
    return [("stdout", cpy.stdout.splitlines(), jython_stdout(jy.stdout)),
            ("exceptions", cpython_exceptions(cpy.stderr), jython_exceptions(jy.stderr))]


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("file", nargs="?", type=Path)
    group.add_argument("-c", dest="source")
    ap.add_argument("--no-build", action="store_true")
    args = ap.parse_args()
    checkout.require()
    source = args.source if args.source is not None else args.file.read_text("utf-8")

    exe, problem = cpython_target.resolve()
    if problem:
        print(problem, file=sys.stderr)
        return 2

    if not args.no_build:
        gradlew = ROOT / ("gradlew.bat" if os.name == "nt" else "gradlew")
        b = subprocess.run([str(gradlew), "-q", ":core:classes"], cwd=ROOT,
                           capture_output=True, text=True)
        if b.returncode != 0:
            print(b.stdout + b.stderr + "pydiff: build failed", file=sys.stderr)
            return 2

    same = True
    for what, want, got in compare(source, exe):
        if want == got:
            print(f"pydiff: {what} match ({len(want)} lines)")
        else:
            same = False
            print(f"--- {what} differ (CPython -> Jython) ---")
            sys.stdout.writelines(line + "\n" for line in difflib.unified_diff(
                want, got, "cpython", "jython", lineterm="", n=len(want) + len(got)))
    return 0 if same else 1


if __name__ == "__main__":
    sys.exit(main())
