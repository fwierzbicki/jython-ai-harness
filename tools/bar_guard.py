# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Report changes that lower the testing bar instead of meeting it.

Usage: python3 bar_guard.py [--staged | --worktree] [--base REV]

Compares BASE (default HEAD) with the index (--staged, the default) or the
working tree (--worktree) and lists each sign that a test was weakened:

  - a test disabled or made conditional (@Disabled, assume...)
  - @Test/@ParameterizedTest/@Nested methods or classes removed
  - fewer assertions in a test file than before
  - names dropped from a @ValueSource (examples no longer run)
  - a test source or Python example deleted
  - the target Python/Java version changed in CI

Exit status: 0 when nothing is found, 1 with findings, 2 on a git error.
A finding is a question for a human, not a verdict: deleting a duplicate
test is legitimate, and the commit message should say why.
"""

import argparse, re, subprocess, sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import checkout  # noqa: E402

ROOT = checkout.ROOT
TESTS = re.compile(r"core/src/\w*[tT]est/")  # test, kernelTest, concurrencyTest
WORKFLOWS = ".github/workflows/"

DISABLE = re.compile(r"@(?:[\w.]+\.)?Disabled\w*|\bassume(?:True|False|That)\s*\(|Assumptions\.")
TEST_DECL = re.compile(r"@(?:[\w.]+\.)?(?:Test|ParameterizedTest|Nested|RepeatedTest|TestFactory)\b")
ASSERTION = re.compile(r"\b(?:assert\w*\s*\(|assert\s|fail\s*\()")
VALUE_SOURCE = re.compile(r"@ValueSource\s*\(([^)]*)\)", re.S)
STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')
VERSION = re.compile(r"(?:python|java)-version")


def git(*args):
    out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True,
                         encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(out.stderr.strip())
    return out.stdout


def changes(base, staged):
    """Yield (status, path, added lines, removed lines) per changed file."""
    mode = ["--cached"] if staged else []
    status = {}
    for line in git("diff", *mode, "--name-status", "--no-renames", base).splitlines():
        code, path = line.split("\t", 1)
        status[path] = code[0]
    added, removed = {}, {}
    path = None
    for line in git("diff", *mode, "-U0", "--no-renames", base).splitlines():
        if line.startswith("+++ ") or line.startswith("--- "):
            name = line[4:]
            if name != "/dev/null":
                path = name[2:]
            continue
        if line.startswith("+"):
            added.setdefault(path, []).append(line[1:])
        elif line.startswith("-"):
            removed.setdefault(path, []).append(line[1:])
    for p, code in status.items():
        yield code, p, added.get(p, []), removed.get(p, [])


def content(rev, path, staged):
    """File text at rev, or in the index/worktree when rev is None."""
    try:
        if rev is not None:
            return git("show", f"{rev}:{path}")
        if staged:
            return git("show", f":{path}")
        return (ROOT / path).read_text(encoding="utf-8")
    except (RuntimeError, OSError):
        return ""


def value_sources(text):
    return Counter(s for block in VALUE_SOURCE.findall(text) for s in STRING.findall(block))


def count(pattern, lines):
    return sum(len(pattern.findall(line)) for line in lines)


def findings(base="HEAD", staged=True):
    for code, path, added, removed in changes(base, staged):
        if path.startswith(WORKFLOWS):
            for line in removed:
                if VERSION.search(line):
                    yield f"{path}: target version changed ({line.strip()})"
            continue
        if not TESTS.match(path):
            continue
        if code == "D":
            yield f"{path}: deleted"
            continue
        if not path.endswith(".java"):
            continue
        for line in added:
            if DISABLE.search(line):
                yield f"{path}: test disabled or made conditional: {line.strip()}"
        lost = count(TEST_DECL, removed) - count(TEST_DECL, added)
        if lost > 0:
            yield f"{path}: {lost} test declaration(s) removed"
        lost = count(ASSERTION, removed) - count(ASSERTION, added)
        if lost > 0:
            yield f"{path}: {lost} fewer assertion(s)"
        dropped = value_sources(content(base, path, staged)) - \
            value_sources(content(None, path, staged))
        if dropped:
            yield f"{path}: dropped from @ValueSource: {', '.join(sorted(dropped))}"


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    where = ap.add_mutually_exclusive_group()
    where.add_argument("--staged", action="store_true", default=True)
    where.add_argument("--worktree", action="store_true")
    ap.add_argument("--base", default="HEAD")
    args = ap.parse_args()
    checkout.require()
    try:
        found = list(findings(args.base, staged=not args.worktree))
    except RuntimeError as e:
        print(f"bar_guard: git failed: {e}", file=sys.stderr)
        return 2
    for f in found:
        print(f)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
