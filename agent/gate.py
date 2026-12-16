# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Deterministic checks on a port. Claude does not get a vote here.

Each check returns a list of Failures; an empty list is a pass. The eval's
grader uses the same checks, with its own hidden cases in place of probes.
"""

import json, re, subprocess, sys
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from .workspace import WorkspaceError

CONFORM = Path(__file__).resolve().parent / "conform.py"
ALLOWED = ("core/src/", "build-tools/")
TESTS = ("core/src/test/", "core/src/kernelTest/")
SUITES = ("kernelTest", "test")  # :core:test runs both, in this order
BUILD_TIMEOUT = 15 * 60
# A kernelTest that fails at random on untouched Jython: it checks that enough
# threads happened to collide, which says nothing about the code under test
FLAKY = re.compile(r"kernelTest: org\.python\.core\.StaticTYPETest: A race takes place\n"
                   r".*Detect < \d+ competitors")
TAIL = 4000  # characters of build output worth showing


@dataclass(frozen=True)
class Failure:
    kind: str  # "scope", "tests-missing", "build", "tests", "bar" or "probe"
    detail: str
    source: str | None = None  # the snippet, for a probe
    missing: str | None = None  # for a probe: a name it uses that Jython lacks


def scope(ws):
    changed = ws.changed()
    if not changed:
        return [Failure("scope", "Nothing was changed.")]
    return [Failure("scope", f"{path} is outside {' and '.join(ALLOWED)}")
            for path in changed if not path.startswith(ALLOWED)]


def has_tests(ws):
    if any(path.startswith(TESTS) for path in ws.changed()):
        return []
    return [Failure("tests-missing", f"No test under {' or '.join(TESTS)} was added or changed.")]


def bar(ws):
    out = ws.tool("bar_guard.py", "--worktree", "--base", ws.base)
    if out.returncode == 2:
        raise WorkspaceError(f"bar_guard: {out.stderr.strip()}")
    return [Failure("bar", line) for line in out.stdout.splitlines()]


def gradle(ws, *args):
    """Run Gradle; a hang is the port's failure, not ours."""
    try:
        return ws.gradle("-q", *args, timeout=BUILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        message = f"gradlew {' '.join(args)} ran for more than {BUILD_TIMEOUT // 60} minutes"
        return subprocess.CompletedProcess(args, 1, "", message)


def build(ws):
    out = gradle(ws, ":core:classes")
    return [] if out.returncode == 0 else [Failure("build", (out.stdout + out.stderr)[-TAIL:])]


def junit(ws):
    """Run the unit tests; one Failure per failing test."""
    failures = run_tests(ws, ":core:test")
    if failures and all(FLAKY.match(f.detail) for f in failures):
        # It stopped Gradle before the main suite
        return run_tests(ws, ":core:test", "-x", ":core:kernelTest")
    return failures


def run_tests(ws, *args):
    results = ws.jython / "core/build/test-results"

    def reports():
        return {path: path.stat().st_mtime_ns
                for suite in SUITES for path in sorted((results / suite).glob("*.xml"))}

    # A failing kernelTest stops test from running, leaving an earlier build's reports
    before = reports()
    out = gradle(ws, *args)
    if out.returncode == 0:
        return []
    failures = []
    for report, written in reports().items():
        if before.get(report) == written:
            continue
        for case in ET.parse(report).getroot().iter("testcase"):
            for bad in [*case.findall("failure"), *case.findall("error")]:
                name = f"{report.parent.name}: {case.get('classname')}: {case.get('name')}"
                failures.append(Failure("tests", f"{name}\n{(bad.get('message') or '')[:500]}"))
    return failures or [Failure("tests", (out.stdout + out.stderr)[-TAIL:])]


def conform(ws, sources):
    """Run sources on CPython and Jython: the list described in conform.py."""
    if not sources:
        return []
    out = ws.run([sys.executable, CONFORM], input=json.dumps(list(sources)))
    if out.returncode != 0:
        raise WorkspaceError(f"conform: {out.stderr.strip()}")
    return json.loads(out.stdout)


def lacking(ws, names):
    """Those of names, such as "ord" and "str.find", that Jython does not have."""
    if not names:
        return set()
    [found] = conform(ws, ["\n".join(f"x = {name}" for name in names)])
    missing = {m for line in found["got"].get("exceptions", ()) if (m := missing_name(line))}
    if "timeout" in found["got"] or not missing <= set(names):
        raise WorkspaceError(f"could not list Jython's names: {found['got']}")
    return missing


ABSENT = re.compile(r"NameError: name '(\w+)' is not defined"
                    r"|AttributeError: (?:type object '(\w+)'|'(\w+)' object)"
                    r" has no attribute '(\w+)'")


def missing_name(line):
    """The name an exception says does not exist, as "ord" or "str.find"."""
    m = ABSENT.match(line)
    return m and (m[1] or f"{m[2] or m[3]}.{m[4]}")


def blame(target, result):
    """A name, other than the target, that stops Jython running a snippet.

    Only one the snippet itself uses: otherwise the port's own code looked for
    it. bool has what int has, so bool.bit_count is the target int.bit_count.
    """
    for line in result["got"].get("exceptions", ()):
        name = missing_name(line)
        if not name or line in result["want"].get("exceptions", ()):
            continue
        same = re.sub(r"^bool\.", "int.", name) if target.startswith("int.") else name
        if same != target.removeprefix("builtins.") and mentions(name, result["source"]):
            return name
    return None


def describe(result):
    lines = []
    for side in ("want", "got"):
        shown = "; ".join(f"{what}: {' | '.join(text)[:600]}"
                          for what, text in result[side].items() if text) or "nothing"
        lines.append(f"{'CPython' if side == 'want' else 'Jython '} gives {shown}")
    return "\n".join(lines)


def probes(ws, target, sources):
    return [Failure("probe", describe(r), r["source"], blame(target, r))
            for r in conform(ws, sources) if not r["match"]]


def check(ws, target, sources=()):
    """Everything, cheapest first; probes only run against a build that works."""
    failures = scope(ws) + has_tests(ws) + bar(ws)
    broken = build(ws)
    if broken:
        return failures + broken
    return failures + junit(ws) + probes(ws, target, sources)


def mentions(target, source):
    """Whether a snippet uses the target's method or function by name."""
    return re.search(rf"\b{re.escape(target.rpartition('.')[2])}\b", source) is not None
