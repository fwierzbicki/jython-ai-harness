# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Run the before/after experiment. Every run uses your plan's limits or credit.

Usage: uv run python -m evals.run --billing {plan,api} SIZE [--max-runs N]
       uv run python -m evals.run --billing {plan,api} --tasks TARGET ... --name NAME
           [--arm {baseline,agent}]

SIZE is --pilot (3 tasks of its own, 1 repeat), --reduced (12 tasks, 2 repeats) or --full
(24 tasks, 3 repeats). Each repeat of a task runs both arms: "baseline", one
session with the plugin, and "agent". Run the same command again to carry on
after a usage limit, --max-runs or Ctrl-C.

--tasks runs the targets named, once, to find something out before measuring,
such as whether a task is too easy; --arm then runs only one arm. Neither is
available with a SIZE, so that a measurement always has both arms of all its
tasks. Don't count these runs towards one.

The first run freezes the experiment's configuration, so that a change to the
agent or the tasks cannot be mixed into it unnoticed. It also pins the Jython
commit (--base, or HEAD), which later runs use even if the checkout moves on.
--dry-run builds the workspaces and prints the session options without
calling Claude.
"""

import argparse, hashlib, json, random, shutil, subprocess, sys, time, uuid
from datetime import datetime
from pathlib import Path

from agent import port, session, workspace
from evals import compare, grade, tasks

RESULTS = Path(__file__).resolve().parent / "results"
SIZES = {"pilot": (lambda t: t.pilot, 1), "reduced": (lambda t: t.reduced, 2),
         "full": (lambda t: not t.pilot, 3)}
TURNS, SECONDS = 150, 45 * 60  # for each run, in either arm
GIVE_UP = 3  # consecutive failures outside the model
EXIT_PAUSED = 3
ASSUMED_USD = 5.0  # for a session cut off before it reported its cost


class SpendLimit(session.SessionError):
    """--max-usd was reached during a run, which is discarded."""


def fingerprint():
    """A hash of everything here that can affect a result."""
    digest = hashlib.sha256()
    for part in ("agent", "evals", "hooks", "skills", "tools", "guide.md", "uv.lock"):
        root = workspace.HARNESS / part
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file())
        for file in files:
            path = file.relative_to(workspace.HARNESS)
            if "__pycache__" not in path.parts and path.parts[:2] not in (
                    ("evals", "results"), ("evals", "compare.py")):
                digest.update(f"{path}\0".encode() + file.read_bytes() + b"\0")
    return digest.hexdigest()


def freeze(out, config):
    """Save the configuration, or check that it has not changed."""
    file = out / "config.json"
    if not file.exists():
        out.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps(config, indent=2), encoding="utf-8")
        return
    saved = json.loads(file.read_text(encoding="utf-8"))
    changed = sorted(k for k in config.keys() | saved.keys() if config.get(k) != saved.get(k))
    if changed:
        raise session.SetupError(
            f"{', '.join(changed)} changed since {out} was started, so new runs would not be "
            "comparable. Undo the change, or start again with another --name.")


def pinned(out, jython, rev):
    """The commit to use: the experiment's own if it has started, else rev or HEAD."""
    file = out / "config.json"
    if rev is None and file.exists():
        rev = json.loads(file.read_text(encoding="utf-8"))["base"]
    return workspace.git("rev-parse", "--verify", f"{rev or 'HEAD'}^{{commit}}",
                         cwd=jython).strip()


def choose(size, named=None):
    """The tasks to run, {target: task}, and how many times."""
    every = {t.target: t for t in tasks.load()}
    if not named:
        chosen, reps = SIZES[size]
        return {name: t for name, t in every.items() if chosen(t)}, reps
    unknown = sorted(set(named) - set(every))
    if unknown:
        raise ValueError(f"no task for {', '.join(unknown)}; there are: {', '.join(every)}")
    return {name: every[name] for name in sorted(set(named))}, 1


def cases_before(out, selected, jython, base):
    """{target: its cases that fail untouched}, worked out once for an experiment."""
    file = out / "untouched.json"
    if not file.exists():
        print("Running the cases on an untouched checkout", flush=True)
        found = grade.untouched(list(selected.values()), jython, base)
        file.write_text(json.dumps(found, indent=2), encoding="utf-8")
    return json.loads(file.read_text(encoding="utf-8"))


def schedule(names, reps, wanted=compare.ARMS):
    """All runs, with tasks shuffled and the arm that goes first alternating."""
    rng = random.Random(0)
    runs = []
    for rep in range(reps):
        order = sorted(names)
        rng.shuffle(order)
        for i, task in enumerate(order):
            arms = compare.ARMS if (i + rep) % 2 == 0 else compare.ARMS[::-1]
            runs += [(task, arm, rep) for arm in arms if arm in wanted]
    return runs


def attempt(task, arm, ws, budget, out, cpython, api, run=session.run, work=port.port):
    """One arm's work on one task; returns what it claims and how it ended."""
    if arm == "agent":
        r = work(ws, task.target, budget, out, cpython, run=run, log=lambda m: None, api=api)
        (out / "report.json").write_text(json.dumps(port.asdict(r), indent=2), encoding="utf-8")
        # The agent's word is its gate's verdict, not Claude's
        return {"claimed": r.outcome in ("ported", "unchanged"), "stopped": r.stopped,
                "rounds": r.rounds, "early": r.outcome == "unchanged"}
    reply = run(ws, "port", port.TASK.format(target=task.target), budget, out / "port.jsonl",
                cpython=cpython, api=api)
    return {"claimed": port.claimed_complete(reply.text), "stopped": reply.stopped, "rounds": 0,
            "early": False}


def append(file, row):
    with open(file, "a", encoding="utf-8") as f:
        f.write(json.dumps(row) + "\n")


def execute(task, arm, rep, config, out, jython, usd_left):
    """Do and grade one run; return its row."""
    traces = out / "traces" / f"{task.target}-{arm}-{rep}"
    shutil.rmtree(traces, ignore_errors=True)  # left by an attempt that failed
    traces.mkdir(parents=True)
    ws = workspace.create(f"run-{task.target}-{uuid.uuid4().hex[:8]}", jython, rev=config["base"])
    budget = session.Budget(TURNS, SECONDS, usd_left)
    try:
        cpython = ws.tool("cpython_target.py").stdout.strip()
        try:
            result = attempt(task, arm, ws, budget, traces, cpython, config["billing"] == "api")
        except session.SessionError as e:
            e.spent = None  # the session that failed did not say
            raise
        except Exception as e:
            e.spent = budget.spent()
            raise
        seconds = time.monotonic() - budget.started
        if result["stopped"] == "usd":
            error = SpendLimit("--max-usd reached")
            error.spent = budget.spent()
            raise error
        patch = ws.patch()
    finally:
        ws.remove()
    (traces / "port.patch").write_text(patch, encoding="utf-8")
    graded = grade.grade(task, patch, jython, config["untouched"][task.target], config["base"])
    (traces / "grade.json").write_text(json.dumps(graded, indent=2), encoding="utf-8")
    costs = [s["cost_usd"] for s in budget.sessions.values()]
    return {"task": task.target, "arm": arm, "rep": rep, "stratum": task.stratum, **result,
            **{k: graded[k] for k in ("solved", "passed", "cases", "fixed", "to_fix",
                                        "broken", "tests_added")},
            "failures": [f.split(":")[0] for f in graded["failures"]],
            "cost_usd": None if None in costs else sum(costs),
            "tokens": tokens(budget), "turns": budget.turns_used, "seconds": seconds}


def tokens(budget):
    total = 0
    for s in budget.sessions.values():
        for usage in s["models"].values():
            total += sum(v for k, v in usage.items()
                         if k.lower().endswith("tokens") and "max" not in k.lower()
                         and isinstance(v, (int, float)))
    return total


def usage_summary(rows, forecast=True):
    """What runs cost, deliberately without which arm did better.

    forecast adds what a measurement would cost: not for runs of chosen tasks.
    """
    known = [r for r in rows if r["cost_usd"] is not None]
    if not known:
        return "No usage to report yet."
    n = len(known)
    cost, minutes = (sum(r["cost_usd"] for r in known) / n, sum(r["seconds"] for r in known) / n / 60)
    lines = [f"Per run, over {n}: ${cost:.2f} API-equivalent (an estimate, not a bill), "
             f"{sum(r['tokens'] for r in known) / n / 1e6:.2f}M tokens, {minutes:.0f} minutes."]
    for size, runs in (("--reduced", 48), ("--full", 144)) if forecast else ():
        lines.append(f"{size}: {runs} runs, about ${runs * cost:.0f} and {runs * minutes / 60:.0f} hours.")
    return "\n".join(lines)


def dry_run(config, jython):
    """Show each arm's isolation and options; check that nothing has leaked in."""
    ok = True
    for arm in config["arms"]:
        ws = workspace.create(f"dry-{arm}-{uuid.uuid4().hex[:8]}", jython, rev=config["base"])
        try:
            cpython = ws.tool("cpython_target.py").stdout.strip()
            print(f"== {arm}: {ws.top}")
            for role in ("port",) if arm == "baseline" else ("port", "probe"):
                opts = session.options(ws, role, session.Budget(TURNS, SECONDS), cpython=cpython)
                print(f"-- {role}")
                for key in ("model", "effort", "cwd", "add_dirs", "tools", "allowed_tools",
                            "permission_mode", "setting_sources", "plugins", "sandbox",
                            "settings", "max_turns"):
                    print(f"   {key}: {getattr(opts, key)}")
            leaks = [str(p) for name in ("agent", "evals", "references")
                     for p in ws.plugin.rglob(name)]
            leaks += ws.check_git(["remote"]).split()
            commits = ws.check_git(["rev-list", "--all", "--count"]).strip()
            fine = not leaks and commits == "1" and not ws.changed()
            ok &= fine
            print(f"-- isolation: {'ok' if fine else 'LEAK'} ({commits} commit, leaks: {leaks})")
        finally:
            ws.remove()
    print("No session was started.")
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    size = ap.add_mutually_exclusive_group(required=True)
    for name in SIZES:
        size.add_argument(f"--{name}", action="store_const", const=name, dest="size")
    size.add_argument("--tasks", nargs="+", metavar="TARGET", help="run these once; needs --name")
    ap.add_argument("--arm", choices=compare.ARMS, help="with --tasks, run only this arm")
    ap.add_argument("--billing", choices=("plan", "api"), required=True)
    ap.add_argument("--max-usd", type=float, help="required with --billing api")
    ap.add_argument("--max-runs", type=int, help="stop after this many runs")
    ap.add_argument("--name", help="experiment name (default: its size)")
    ap.add_argument("--jython", type=Path, default=Path.cwd())
    ap.add_argument("--base", help="Jython commit to start from (default: HEAD; an experiment "
                    "already started keeps its own)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    if args.billing == "api" and args.max_usd is None:
        ap.error("--billing api requires --max-usd")
    if args.billing == "plan" and args.max_usd is not None:
        ap.error("--max-usd is for --billing api; use --max-runs to limit plan usage")
    if args.arm and not args.tasks:
        ap.error("--arm is for --tasks: a measurement needs both arms")
    if args.tasks and (not args.name or args.name in SIZES):
        ap.error("--tasks requires a --name of its own")

    try:
        selected, reps = choose(args.size, args.tasks)
    except ValueError as e:
        ap.error(str(e))
    arms = [args.arm] if args.arm else list(compare.ARMS)
    out = RESULTS / (args.name or args.size)
    try:
        base = pinned(out, args.jython, args.base)
        config = {"name": out.name, "tasks": sorted(selected), "reps": reps, "arms": arms,
                  "chosen": bool(args.tasks), "base": base,
                  "model": session.MODEL, "effort": session.EFFORT, "turns": TURNS,
                  "seconds": SECONDS, "billing": args.billing, "harness": fingerprint()}
        if args.dry_run:
            return dry_run(config, args.jython)
        session.check_billing(args.billing)
        if shutil.which("bwrap") is None or shutil.which("socat") is None:
            if sys.platform.startswith("linux"):
                raise session.SetupError("The sandbox needs bubblewrap and socat: "
                                         "sudo apt-get install bubblewrap socat")
        freeze(out, config)
        config["untouched"] = cases_before(out, selected, args.jython, base)
    except (session.SetupError, workspace.WorkspaceError) as e:
        print(e, file=sys.stderr)
        return 2
    return loop(schedule(selected, reps, arms), selected, config, out, args)


def charge(usd):
    """What to count against --max-usd, erring towards stopping early."""
    return ASSUMED_USD if usd is None else usd


def loop(runs, selected, config, out, args, execute=execute):
    results, errors = out / "results.jsonl", out / "errors.jsonl"
    rows = compare.load(out)
    done = {(r["task"], r["arm"], r["rep"]) for r in rows}
    wasted = sum(charge(json.loads(line)["spent"]) for line in
                 errors.read_text(encoding="utf-8").splitlines()) if errors.exists() else 0
    todo = [r for r in runs if r not in done]
    failures = 0
    print(f"{out.name}: {len(done)} of {len(runs)} runs done")
    for count, (name, arm, rep) in enumerate(todo):
        if args.max_runs is not None and count >= args.max_runs:
            print(f"Stopped after --max-runs {args.max_runs}. Run again to carry on.")
            return EXIT_PAUSED
        left = None
        if args.max_usd is not None:
            left = args.max_usd - wasted - sum(charge(r["cost_usd"]) for r in rows)
            if left <= max((charge(r["cost_usd"]) for r in rows), default=0):
                print(f"${left:.2f} of --max-usd is left, less than a run has cost. Stopping.")
                return EXIT_PAUSED
        print(f"[{len(done) + count + 1}/{len(runs)}] {name} {arm} #{rep + 1}", flush=True)
        try:
            row = execute(selected[name], arm, rep, config, out, args.jython, left)
        except (session.SessionError, workspace.WorkspaceError, OSError,
                subprocess.SubprocessError) as e:
            spent = getattr(e, "spent", 0)
            wasted += charge(spent)
            append(errors, {"task": name, "arm": arm, "rep": rep, "class": type(e).__name__,
                            "detail": str(e)[:1000], "spent": spent})
            if isinstance(e, (session.UsageLimit, SpendLimit)):
                when = getattr(e, "resets_at", None)
                print(f"{e}. This run was discarded"
                      + (f"; the limit resets {datetime.fromtimestamp(when):%a %H:%M}" if when else "")
                      + ". Run again to carry on.")
                return EXIT_PAUSED
            failures += 1
            print(f"  not counted: {type(e).__name__}: {e}")
            if failures == GIVE_UP:
                print(f"{GIVE_UP} failures in a row outside the model; see {errors}.")
                return 2
            continue
        failures = 0
        append(results, row)
        rows.append(row)
    if len(rows) < len(runs):
        print(f"{len(runs) - len(rows)} runs failed outside the model. Run again to retry them.")
        return EXIT_PAUSED
    print(usage_summary(rows, forecast=not config.get("chosen")))
    if config["name"] != "pilot":
        print(f"Finished. Now: uv run python -m evals.compare {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
