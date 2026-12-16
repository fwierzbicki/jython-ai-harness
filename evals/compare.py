# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Report an experiment: the plugin alone (before) against the agent (after).

Usage: uv run python -m evals.compare RESULTS_DIR [--partial]

Prints Markdown. The unit of comparison is the task: repeats are averaged
within it, and the 95% interval resamples tasks, since repeats of one task are
not independent evidence. --partial allows an unfinished experiment; its
numbers are for debugging, not for deciding when to stop.
"""

import argparse, json, random, sys
from collections import defaultdict
from pathlib import Path
from statistics import mean

ARMS = ("baseline", "agent")
SAMPLES = 10_000


def load(directory):
    file = directory / "results.jsonl"
    if not file.exists():
        return []
    return [json.loads(line) for line in file.read_text(encoding="utf-8").splitlines()]


def by_task(rows, value):
    """{task: {arm: mean of value over repeats}}, for tasks with both arms."""
    cells = defaultdict(lambda: defaultdict(list))
    for row in rows:
        v = value(row)
        if v is not None:
            cells[row["task"]][row["arm"]].append(v)
    return {t: {a: mean(v) for a, v in arms.items()}
            for t, arms in cells.items() if set(arms) == set(ARMS)}


def difference(table):
    """Mean of agent - baseline over tasks, and its 95% bootstrap interval."""
    deltas = [arms["agent"] - arms["baseline"] for _, arms in sorted(table.items())]
    rng = random.Random(0)
    means = sorted(mean(rng.choices(deltas, k=len(deltas))) for _ in range(SAMPLES))
    return mean(deltas), means[int(0.025 * SAMPLES)], means[int(0.975 * SAMPLES) - 1]


METRICS = [
    ("Solved", lambda r: float(r["solved"]), "{:.0%}", "{:+.0%}"),
    ("Failing cases fixed", lambda r: r["fixed"] / r["to_fix"], "{:.0%}", "{:+.0%}"),
    ("Broke a passing case", lambda r: float(r["broken"] > 0), "{:.0%}", "{:+.0%}"),
    ("False success", lambda r: float(r["claimed"] and not r["solved"]), "{:.0%}", "{:+.0%}"),
    ("Hit a limit", lambda r: float(bool(r["stopped"])), "{:.0%}", "{:+.0%}"),
    ("Tests added", lambda r: r["tests_added"], "{:.1f}", "{:+.1f}"),
    ("Cost, API-equivalent $", lambda r: r["cost_usd"], "{:.2f}", "{:+.2f}"),
    ("Minutes", lambda r: r["seconds"] / 60, "{:.1f}", "{:+.1f}"),
    ("Turns", lambda r: r["turns"], "{:.0f}", "{:+.0f}"),
]


def verdict(low, high):
    if low <= 0 <= high:
        return "**No detectable difference** in tasks solved: the interval includes zero."
    return ("The agent solved **more** tasks than the plugin alone." if low > 0
            else "The agent solved **fewer** tasks than the plugin alone.")


def table(rows):
    lines = ["| | Before: plugin | After: agent | Difference (95% interval) |",
             "|---|---|---|---|"]
    for name, value, fmt, delta in METRICS:
        cells = by_task(rows, value)
        if not cells:
            lines.append(f"| {name} | - | - | - |")
            continue
        d, low, high = difference(cells)
        before, after = (mean(c[a] for c in cells.values()) for a in ARMS)
        lines.append(f"| {name} | {fmt.format(before)} | {fmt.format(after)} | "
                     f"{delta.format(d)} ({delta.format(low)} to {delta.format(high)}) |")
    return "\n".join(lines)


def one_arm(rows):
    """A table of runs when only one arm was run, so nothing can be compared."""
    lines = ["| Task | Solved | Cases | Broken | Says it is done | Cost, API-equivalent $ "
             "| Minutes |", "|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (r["task"], r["rep"])):
        cost = "-" if r["cost_usd"] is None else f"{r['cost_usd']:.2f}"
        lines.append(f"| `{r['task']}` | {'yes' if r['solved'] else 'no'} | "
                     f"{r['passed']}/{r['cases']} | {r['broken']} | "
                     f"{'yes' if r['claimed'] else 'no'} | {cost} | {r['seconds'] / 60:.0f} |")
    return "\n".join(lines)


def report(rows, config, errors=0, partial=False):
    tasks = by_task(rows, lambda r: 1.0)
    out = [f"# Port agent: before and after ({config['name']})", ""]
    if partial:
        out += ["> Unfinished experiment. Do not draw conclusions or decide when to stop "
                "from these numbers.", ""]
    out += [f"{len({r['task'] for r in rows})} tasks, {len(rows)} runs, {config['model']} at "
            f"{config['effort']} effort, Jython {config['base'][:9]}. {errors} attempts failed "
            "for reasons outside the model and are not counted.", ""]
    if len(config.get("arms", ARMS)) == 1:
        return "\n".join([f"# Port agent: {config['arms'][0]} only ({config['name']})", "",
                          *out[2:], one_arm(rows), "",
                          "Only one arm was run, so this compares nothing."])
    if not tasks:
        return "\n".join(out + ["No task has results for both arms."])
    _, low, high = difference(by_task(rows, METRICS[0][1]))
    out += [verdict(low, high), "", table(rows), ""]
    for stratum, title in (("finish", "Exists, partly wrong"), ("write", "Missing")):
        part = [r for r in rows if r["stratum"] == stratum]
        if by_task(part, lambda r: 1.0):
            out += [f"## {title}", "", table(part), ""]
    out += ["## By task", "", "| Task | Before: solved | After: solved |", "|---|---|---|"]
    solved = defaultdict(lambda: defaultdict(list))
    for r in rows:
        solved[r["task"]][r["arm"]].append(r["solved"])
    for task, arms in sorted(solved.items()):
        out.append(f"| `{task}` | " + " | ".join(
            f"{sum(arms[a])}/{len(arms[a])}" for a in ARMS) + " |")
    early = [r for r in rows if r["early"]]
    out += ["", f"The agent stopped early in {len(early)} runs, finding nothing to do; "
            f"{sum(not r['solved'] for r in early)} of those were not solved."]
    costs = [r for r in rows if r["cost_usd"] is None]
    if costs:
        out += ["", f"{len(costs)} runs stopped on time reported no cost and are left out "
                "of the cost row."]
    return "\n".join(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("results", type=Path)
    ap.add_argument("--partial", action="store_true")
    args = ap.parse_args()
    config = json.loads((args.results / "config.json").read_text(encoding="utf-8"))
    rows = load(args.results)
    missing = len(config["tasks"]) * config["reps"] * len(config.get("arms", ARMS)) - len(rows)
    if missing and not args.partial:
        print(f"{missing} runs are still to do; finish them, or pass --partial.", file=sys.stderr)
        return 2
    errors = args.results / "errors.jsonl"
    count = len(errors.read_text(encoding="utf-8").splitlines()) if errors.exists() else 0
    print(report(rows, config, count, bool(missing)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
