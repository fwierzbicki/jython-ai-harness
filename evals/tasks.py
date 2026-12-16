# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""The eval's tasks: load them and check that they can be graded fairly.

A case is a short Python session. CPython says what it should do, so no
expected answer is written down. Cases avoid what a port inherits from the rest
of Jython (agent/probes.py lists it), so that a good port can pass them all.
evals/references holds one for each task that does.
"""

import re, tomllib
from dataclasses import dataclass
from pathlib import Path

DIR = Path(__file__).resolve().parent / "tasks"


@dataclass(frozen=True)
class Task:
    target: str
    stratum: str  # "finish": it exists but is partly wrong; "write": it is missing
    reduced: bool  # in the 12-task subset
    pilot: bool  # for trying the machinery only: never in an experiment that counts
    cases: tuple


def load(directory=DIR):
    tasks = []
    for file in sorted(directory.glob("*.toml")):
        d = tomllib.loads(file.read_text(encoding="utf-8"))
        cases = tuple(c.strip() for c in re.split(r"\n\s*\n", d.pop("cases").strip()))
        task = Task(cases=cases, **d)
        if task.target != file.stem:
            raise ValueError(f"{file.name} is for {task.target}")
        tasks.append(task)
    return tasks

