# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Grade a port by applying its patch to a fresh checkout.

Usage: uv run python -m evals.grade --self-check [--jython DIR] [TARGET ...]

A port is solved when every hidden case behaves as in CPython, the unit tests
pass, bar_guard finds nothing and only core/src/ and build-tools/ changed.
Nothing left in the workspace where Claude worked is trusted or needed.

--self-check proves the grader on known answers, without Claude: an untouched
checkout must fail every case of every task, each reference port must be
solved, and each deliberately wrong one must not be.
"""

import argparse, re, sys, uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from agent import gate, probes, workspace
from evals import tasks

REFERENCES = Path(__file__).resolve().parent / "references"
WRONG = REFERENCES / "wrong"
TEST = re.compile(r"^\+.*@(?:Test|ParameterizedTest)\b", re.M)
WORKERS = 3


def grade(task, patch, jython, rev="HEAD"):
    """Return the grade of one patch as a dict that can be stored as JSON."""
    ws = workspace.create(f"grade-{task.target}-{uuid.uuid4().hex[:8]}", jython, rev=rev)
    try:
        ws.apply(patch)
        failures = gate.scope(ws) + gate.bar(ws)
        broken = gate.build(ws)
        results = []
        if not broken:
            broken = gate.junit(ws)
            results = gate.conform(ws, task.cases)
        failures += broken
        return {"solved": not failures and all(r["match"] for r in results),
                "passed": sum(r["match"] for r in results), "cases": len(task.cases),
                "tests_added": len(TEST.findall(patch)),
                "failures": [f"{f.kind}: {f.detail}" for f in failures],
                "mismatches": [r for r in results if not r["match"]]}
    finally:
        ws.remove()


def check_cases(selected, jython):
    """Problems with the cases themselves, found without any port."""
    ws = workspace.create(f"grade-untouched-{uuid.uuid4().hex[:8]}", jython)
    problems = []
    try:
        cpython = ws.tool("cpython_target.py").stdout.strip()
        frame = (ws.jython / probes.FRAME).read_text(encoding="utf-8")
        for failure in gate.build(ws):
            raise workspace.WorkspaceError(failure.detail)
        for task in selected:
            lacking = probes.unsupported(task.cases, cpython, frame)
            for source, missing in zip(task.cases, lacking):
                if missing:
                    problems.append(f"{task.target}: needs {missing}: {source!r}")
                if not gate.mentions(task.target, source):
                    problems.append(f"{task.target}: does not use the target: {source!r}")
            for r in gate.conform(ws, task.cases):
                if r["match"]:
                    problems.append(f"{task.target}: passes with no port: {r['source']!r}")
    finally:
        ws.remove()
    return problems


def self_check(selected, jython):
    ok = True
    problems = check_cases(selected, jython)
    for p in problems:
        print(f"CASE   {p}")
    print(f"untouched: {len(selected)} tasks, {sum(len(t.cases) for t in selected)} cases, "
          f"{len(problems)} problems")
    ok = not problems
    jobs = [(t, REFERENCES / f"{t.target}.patch", True) for t in selected]
    jobs += [(t, WRONG / f"{t.target}.patch", False) for t in selected
             if (WRONG / f"{t.target}.patch").exists()]
    with ThreadPoolExecutor(WORKERS) as pool:
        grades = pool.map(lambda j: grade(j[0], j[1].read_text(encoding="utf-8"), jython), jobs)
        for (task, path, want), g in zip(jobs, grades):
            right = g["solved"] == want
            ok &= right
            print(f"{'ok    ' if right else 'WRONG '} {path.relative_to(REFERENCES)}: "
                  f"{'solved' if g['solved'] else 'not solved'}, {g['passed']}/{g['cases']} cases")
            if not right:
                print("\n".join(g["failures"] + [gate.describe(m) for m in g["mismatches"]]))
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--self-check", action="store_true", required=True)
    ap.add_argument("--jython", type=Path, default=Path.cwd())
    ap.add_argument("targets", nargs="*")
    args = ap.parse_args()
    selected = [t for t in tasks.load() if not args.targets or t.target in args.targets]
    return 0 if self_check(selected, args.jython) else 1


if __name__ == "__main__":
    sys.exit(main())
