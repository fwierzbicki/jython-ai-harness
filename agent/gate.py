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
TESTS = "core/src/test/"
BUILD_TIMEOUT = 15 * 60
TAIL = 4000  # characters of build output worth showing


@dataclass(frozen=True)
class Failure:
    kind: str  # "scope", "tests-missing", "build", "tests", "bar" or "probe"
    detail: str
    source: str | None = None  # the snippet, for a probe


def scope(ws):
    changed = ws.changed()
    if not changed:
        return [Failure("scope", "Nothing was changed.")]
    return [Failure("scope", f"{path} is outside {' and '.join(ALLOWED)}")
            for path in changed if not path.startswith(ALLOWED)]


def has_tests(ws):
    if any(path.startswith(TESTS) for path in ws.changed()):
        return []
    return [Failure("tests-missing", f"No test under {TESTS} was added or changed.")]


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
    out = gradle(ws, ":core:test")
    if out.returncode == 0:
        return []
    failures = []
    for report in sorted((ws.jython / "core/build/test-results/test").glob("*.xml")):
        for case in ET.parse(report).getroot().iter("testcase"):
            for bad in [*case.findall("failure"), *case.findall("error")]:
                name = f"{case.get('classname')}: {case.get('name')}"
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


def describe(result):
    lines = []
    for side in ("want", "got"):
        shown = "; ".join(f"{what}: {' | '.join(text)[:600]}"
                          for what, text in result[side].items() if text) or "nothing"
        lines.append(f"{'CPython' if side == 'want' else 'Jython '} gives {shown}")
    return "\n".join(lines)


def probes(ws, sources):
    return [Failure("probe", describe(r), r["source"])
            for r in conform(ws, sources) if not r["match"]]


def check(ws, sources=()):
    """Everything, cheapest first; probes only run against a build that works."""
    failures = scope(ws) + has_tests(ws) + bar(ws)
    broken = build(ws)
    if broken:
        return failures + broken
    return failures + junit(ws) + probes(ws, sources)


def mentions(target, source):
    """Whether a snippet uses the target's method or function by name."""
    return re.search(rf"\b{re.escape(target.rpartition('.')[2])}\b", source) is not None
