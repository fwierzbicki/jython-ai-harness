# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Find the CPython the Gradle build will use and check it is the target version.

Usage: python3 cpython_target.py [GRADLE-COMMAND-LINE]

Prints the executable path and exits 0 when it runs the target version;
otherwise prints a diagnosis to stderr and exits 1. Any Python 3.8+ can run
this script: it only inspects the executable the build would choose.

The resolution order mirrors core/core.gradle (findProperty, then env):
  -Pjython.cpython=EXE on the command line, gradle.properties
  (GRADLE_USER_HOME or ~/.gradle, then the project root), JYTHON_CPYTHON,
  then "python" from PATH.
The target version is the one CI tests with (.github/workflows/unit-tests.yml).
"""

import os, shlex, shutil, subprocess, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkout  # noqa: E402

ROOT = checkout.ROOT
PROPERTY = "jython.cpython"


def from_properties(path):
    try:
        for line in path.read_text().splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == PROPERTY:
                return value.strip(), str(path)
    except OSError:
        pass
    return None


def configured(cmdline):
    """Return (executable, where it was configured)."""
    try:
        words = shlex.split(cmdline)
    except ValueError:  # quotes that only balance in the shell, as in a heredoc
        words = cmdline.split()
    for word in words:
        if word.startswith(f"-P{PROPERTY}="):
            return word.split("=", 1)[1], "-P on the command line"
    gradle_home = Path(os.environ.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    for props in (gradle_home / "gradle.properties", ROOT / "gradle.properties"):
        if found := from_properties(props):
            return found
    if env := os.environ.get("JYTHON_CPYTHON"):
        return env, "JYTHON_CPYTHON"
    return "python", "default (python on PATH)"


FIX = """\
Fix: install CPython {v} (e.g. `uv python install {v}`; `uv python find {v}`
prints its path) and add to ~/.gradle/gradle.properties:
    jython.cpython=/path/to/python{v}"""


def resolve(cmdline=""):
    """Return (path, None) for a usable CPython, or (None, diagnosis)."""
    want = checkout.target_version()
    exe, where = configured(cmdline)
    path = shutil.which(exe)
    if path is None:
        return None, f"CPython '{exe}' ({where}) was not found.\n" + FIX.format(v=want)
    out = subprocess.run([path, "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
                         capture_output=True, text=True)
    have = out.stdout.strip()
    if have != want:
        return None, (
            f"CPython '{exe}' ({where}) is version {have or '?'}; the build needs {want}.\n"
            f"Another version generates Opcode{have.replace('.', '')} instead of "
            f"Opcode{want.replace('.', '')} and core fails to compile.\n" + FIX.format(v=want))
    return path, None


def main():
    checkout.require()
    path, problem = resolve(" ".join(sys.argv[1:]))
    if problem:
        print(problem, file=sys.stderr)
        return 1
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
