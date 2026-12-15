# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Port one Python method or builtin to Jython 3, and check it against CPython.

Usage: uv run python -m agent.port TARGET --billing {plan,api} [--jython DIR]

TARGET is a method of a built-in type (str.partition) or a function
(builtins.chr). Claude ports it in an isolated workspace; a second session that
never sees the port writes probes from the CPython sources; and this program,
not Claude, decides whether the result passes. A port that does becomes a
branch, port/TARGET, in your Jython checkout. Your working tree is not touched
and nothing is pushed.

Exit status: 0 ported, 1 not ported (see the report), 2 setup or service failure.
"""

import argparse, json, re, subprocess, sys, time, uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import gate, probes, session, workspace

ROUNDS = 3  # repairs after the first attempt
MAX_PROBES = 40

# type name -> (C file, C name prefix, Java class)
TYPES = {"str": ("Objects/unicodeobject.c", "unicode", "PyUnicode"),
         "list": ("Objects/listobject.c", "list", "PyList"),
         "dict": ("Objects/dictobject.c", "dict", "PyDict"),
         "tuple": ("Objects/tupleobject.c", "tuple", "PyTuple"),
         "bytes": ("Objects/bytesobject.c", "bytes", "PyBytes"),
         "int": ("Objects/longobject.c", "int", "PyLong"),
         "float": ("Objects/floatobject.c", "float", "PyFloat"),
         "slice": ("Objects/sliceobject.c", "slice", "PySlice"),
         "builtins": ("Python/bltinmodule.c", "builtin", "BuiltinsModule")}

# Both eval arms start from this text
TASK = """\
Port `{target}` from CPython 3.11 to this Jython 3 checkout, so that using it at
the Jython REPL behaves exactly as in CPython 3.11, including the types and
messages of the exceptions it raises. Add JUnit tests for it.

The CPython 3.11 sources are in ../cpython. Gradle works offline here. Leave the
finished work uncommitted in the working tree. Nobody is available to answer
questions. When you stop, make the last line of your reply either
`PORT COMPLETE` or `PORT INCOMPLETE: ` and the reason."""

HINTS = """

Starting points found by searching for the name; check them yourself.
C: {c}
Java: {java}

Use the jython:port-from-cpython skill, but skip its step 5 (the reviewer):
independent probes will be run against your port once you stop, and you will
hear about any that behave differently from CPython."""

PROBE = """\
You are looking for inputs on which a port of CPython 3.11's `{target}` is most
likely to be wrong. You cannot see the port. Read the C implementation (start
at {c}) and the tests that cover it in Lib/test, then write up to {count}
snippets that between them reach every branch and every error the C code can
raise: argument conversion, negative and huge-but-valid values, empty inputs,
None and other defaults, keyword use, subtypes such as bool, non-BMP text, and
the order in which errors are checked.

Each snippet is typed at a >>> prompt, one statement per line, in a session of
its own. It must use `{name}` and make its result visible by ending in an
expression or an exception. Do not say what the result should be: CPython will
be asked. The interpreter under test is incomplete, so a snippet is only useful
if it avoids these limits:

{limits}"""

PROBE_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["snippets"],
    "properties": {"snippets": {"type": "array", "items": {"type": "string"}}}}

REPAIR = """\
Your port of `{target}` was checked and is not finished. Fix the cause of each
item in the code under test; never weaken a test to make it pass.

{failures}

Turn each genuine difference from CPython into a JUnit test as well. If a
numbered probe fails only because of a part of Jython unrelated to `{target}`,
leave that part alone and say so on a line of its own: `UNRELATED <number>:
<reason>`. A person will review those. End as before with `PORT COMPLETE` or
`PORT INCOMPLETE: ` and the reason."""


@dataclass
class Report:
    target: str
    outcome: str = "failed"  # "ported", "failed" or "stopped"
    claimed: bool = False  # what Claude said of its own work
    rounds: int = 0
    stopped: str | None = None
    failures: list = field(default_factory=list)
    unrelated: list = field(default_factory=list)  # probes Claude dismissed
    probes: list = field(default_factory=list)
    rejected: list = field(default_factory=list)  # probes that could not be used


def claimed_complete(text):
    lines = [line.strip().strip("`*") for line in (text or "").splitlines() if line.strip()]
    return bool(lines) and lines[-1] == "PORT COMPLETE"


def parse(target):
    owner, _, name = target.partition(".")
    if owner not in TYPES or not re.fullmatch(r"[a-z]\w*", name):
        raise session.SetupError(f"{target!r} is not a method of {', '.join(TYPES)} "
                                 "that can be ported (write it as str.partition).")
    return owner, name


def preflight(ws, target):
    """Check that there is something to port, and find where to start reading."""
    owner, name = parse(target)
    for failure in gate.build(ws):
        raise session.SetupError(f"Jython does not build before any change:\n{failure.detail}")
    expression = name if owner == "builtins" else f"{owner}.{name}"
    [found] = gate.conform(ws, [f"x = {expression}"])
    if found["want"]["exceptions"]:
        raise session.SetupError(f"CPython 3.11 has no {target}.")
    if not found["got"]["exceptions"]:
        raise session.SetupError(f"Jython already has {target}.")
    c_file, prefix, java = TYPES[owner]
    pattern = re.compile(rf"^(?:static .*\b)?({prefix}_{name}(?:_impl)?)\s*\(", re.M)
    c = search(ws.cpython / c_file, pattern)
    main = ws.jython / "core/src/main/java/org/python/core" / f"{java}.java"
    j = search(main, re.compile(rf"^ +[\w<>\[\], ]+\s(?:{owner}_)?({name})\(", re.M))
    return {"c": ", ".join(f"{c_file}:{n}" for n in c) or c_file,
            "java": (f"{java}.java:" + ", ".join(map(str, j)) + " (not exposed to Python)"
                     if j else f"no {name} in {java}.java")}


def search(path, pattern):
    """Line numbers of the matches of pattern in a file."""
    text = path.read_text(encoding="utf-8", errors="replace")
    return [text.count("\n", 0, m.start(1)) + 1 for m in pattern.finditer(text)]


def usable(ws, target, snippets, cpython):
    """Split snippets into those that can judge the port and those that cannot."""
    sources = list(dict.fromkeys(s.strip() for s in snippets if s.strip()))[:MAX_PROBES]
    if not sources:
        return [], []
    frame = (ws.jython / probes.FRAME).read_text(encoding="utf-8")
    good, bad = [], []
    for source, missing in zip(sources, probes.unsupported(sources, cpython, frame)):
        if missing:
            bad.append({"source": source, "why": ", ".join(missing)})
        elif not gate.mentions(target, source):
            bad.append({"source": source, "why": "does not use the target"})
        else:
            good.append(source)
    return good, bad


def format_failures(failures):
    """The text Claude sees, and the probes by the numbers it gives them."""
    parts, numbered = [], {}
    for n, f in enumerate(failures, 1):
        if f.source is not None:
            numbered[n] = f
            parts.append(f"{n}. Probe behaves differently:\n{f.source}\n{f.detail}")
        else:
            parts.append(f"{n}. {f.kind}: {f.detail}")
    return "\n\n".join(parts), numbered


def dismissed(text, numbered):
    found = {}
    for m in re.finditer(r"^\W*UNRELATED\W+(\d+)\W*:\s*(.+)$", text or "", re.M):
        if int(m[1]) in numbered:
            found[numbered[int(m[1])].source] = m[2].strip()
    return found


def port(ws, target, budget, out, cpython, run=session.run, check=gate.check, hints=None,
         log=print, **settings):
    """Work on target until the gate passes, repairs run out, or the budget does.

    run and check are parameters so that tests can stand in for Claude and Gradle.
    """
    report = Report(target)
    hints = hints or preflight(ws, target)
    settings = {**settings, "cpython": cpython}

    log(f"{target}: porting")
    reply = run(ws, "port", TASK.format(target=target) + HINTS.format(**hints), budget,
                out / "port.jsonl", **settings)
    report.claimed = claimed_complete(reply.text)

    if not reply.stopped and not budget.exhausted():
        log(f"{target}: writing probes")
        prompt = PROBE.format(target=target, name=target.rpartition(".")[2], c=hints["c"],
                              count=MAX_PROBES, limits=probes.LIMITS)
        answer = run(ws, "probe", prompt, budget, out / "probe.jsonl",
                     schema=PROBE_SCHEMA, **settings)
        snippets = (answer.data or {}).get("snippets", [])
        report.probes, report.rejected = usable(ws, target, snippets, cpython)
        log(f"{target}: {len(report.probes)} probes, {len(report.rejected)} unusable")

    unrelated = {}
    while True:
        sources = [p for p in report.probes if p not in unrelated]
        failures = check(ws, sources)
        report.failures = [asdict(f) for f in failures]
        report.stopped = reply.stopped or budget.exhausted()
        if not failures or report.stopped or report.rounds == ROUNDS:
            break
        report.rounds += 1
        log(f"{target}: repair {report.rounds}, {len(failures)} to fix")
        text, numbered = format_failures(failures)
        reply = run(ws, "port", REPAIR.format(target=target, failures=text), budget,
                    out / "port.jsonl", resume=reply.session_id, **settings)
        report.claimed = claimed_complete(reply.text)
        unrelated.update(dismissed(reply.text, numbered))

    report.unrelated = [{"source": s, "reason": why} for s, why in unrelated.items()]
    if not report.probes and not report.failures:
        report.failures = [asdict(gate.Failure("probe", "No usable probe was written, so "
                                               "nothing independent checked this port."))]
    report.outcome = ("ported" if not report.failures
                      else "stopped" if report.stopped else "failed")
    return report


def deliver(ws, target, jython):
    """Commit the port on a new branch of the user's checkout, by plumbing alone:
    neither their working tree nor their index is involved."""
    branch = f"port/{target}"
    index = ws.top / "deliver-index"

    def git(*args, stdin=None):
        env = {**session.os.environ, "GIT_INDEX_FILE": str(index)}
        out = subprocess.run(["git", *args], cwd=jython, env=env, input=stdin, text=True,
                             encoding="utf-8", capture_output=True)
        if out.returncode != 0:
            raise workspace.WorkspaceError(f"git {args[0]}: {out.stderr.strip()}")
        return out.stdout.strip()

    git("read-tree", ws.base)
    git("apply", "--cached", "--binary", "-", stdin=ws.patch())
    name = target.removeprefix("builtins.")
    commit = git("commit-tree", git("write-tree"), "-p", ws.base, "-m",
                 f"Implement {name}()")
    git("branch", branch, commit)
    return branch


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("target")
    ap.add_argument("--billing", choices=("plan", "api"), required=True)
    ap.add_argument("--max-usd", type=float, help="stop at this estimated cost (API billing)")
    ap.add_argument("--jython", type=Path, default=Path.cwd(), help="your Jython checkout")
    ap.add_argument("--keep", action="store_true", help="keep the workspace")
    args = ap.parse_args()
    run_id = f"{args.target}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
    out = workspace.DEFAULT_PARENT / "reports" / run_id
    ws = None
    try:
        parse(args.target)
        session.check_billing(args.billing)
        taken = subprocess.run(["git", "rev-parse", "-q", "--verify", f"port/{args.target}"],
                               cwd=args.jython, capture_output=True)
        if taken.returncode == 0:
            raise session.SetupError(f"branch port/{args.target} already exists.")
        ws = workspace.create(run_id, args.jython)
        target = ws.tool("cpython_target.py")
        if target.returncode != 0:
            raise session.SetupError(target.stderr.strip())
        budget = session.Budget(usd=args.max_usd)
        out.mkdir(parents=True)
        report = port(ws, args.target, budget, out, target.stdout.strip(),
                      api=args.billing == "api")
        (out / "port.patch").write_text(ws.patch(), encoding="utf-8")
        (out / "report.json").write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")
        branch = deliver(ws, args.target, args.jython) if report.outcome == "ported" else None
    except (session.SetupError, session.SessionError, workspace.WorkspaceError) as e:
        print(f"{args.target}: {e}", file=sys.stderr)
        return 2
    finally:
        if ws and not args.keep:
            ws.remove()
    print(f"{args.target}: {report.outcome}" + (f" on branch {branch}" if branch else ""))
    for f in report.failures:
        print(f"- {f['kind']}: {f['source'] or ''}\n  {f['detail']}")
    for u in report.unrelated:
        print(f"- for you to review, dismissed as unrelated: {u['source']!r}: {u['reason']}")
    print(f"Report: {out}")
    return 0 if branch else 1


if __name__ == "__main__":
    sys.exit(main())
