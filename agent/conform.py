# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Compare many snippets on CPython and Jython, reporting as JSON.

Usage: python3 conform.py < SNIPPETS.json

Reads a JSON list of Python sources and writes a list, in the same order, of
{"source", "match", "want", "got"}, where want and got hold the stdout and
exceptions of CPython and Jython. Each snippet runs in its own session.

Works on the checkout named by CLAUDE_PROJECT_DIR, which must be built.
Exit status: 0 when every snippet could be run, matching or not; 2 otherwise.
"""

import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import checkout, cpython_target, pydiff  # noqa: E402

TIMEOUT = 30  # seconds for a snippet on either side
WORKERS = 4


def check(source, exe):
    try:
        results = pydiff.compare(source, exe, TIMEOUT)
    except subprocess.TimeoutExpired as e:
        side = "cpython" if e.cmd[0] == exe else "jython"
        return {"source": source, "match": False, "want": {},
                "got": {"timeout": [f"{side} ran for more than {TIMEOUT}s"]}}
    return {"source": source,
            "match": all(want == got for _, want, got in results),
            "want": {what: want for what, want, _ in results},
            "got": {what: got for what, _, got in results}}


def main():
    checkout.require()
    exe, problem = cpython_target.resolve()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    if not (pydiff.CORE / "classes/java/main/org/python/util/Repl.class").is_file():
        print("conform: Jython is not built", file=sys.stderr)
        return 2
    sources = json.load(sys.stdin)
    with ThreadPoolExecutor(WORKERS) as pool:
        json.dump(list(pool.map(lambda s: check(s, exe), sources)), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
