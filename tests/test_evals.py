# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Test the eval runner and report offline, with scripted runs."""

import argparse, contextlib, io, json, sys, tempfile, unittest, unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from agent import port, session, workspace
    from evals import compare, grade, run, tasks
except ImportError as e:
    raise unittest.SkipTest(f"run with `uv run`: {e}")


def row(task, arm, rep=0, solved=True, **kwargs):
    return {"task": task, "arm": arm, "rep": rep, "stratum": "finish", "solved": solved,
            "claimed": True, "stopped": None, "passed": 12 if solved else 6, "cases": 12,
            "fixed": 6 if solved else 0, "to_fix": 6, "broken": 0, "early": False,
            "tests_added": 2, "cost_usd": 1.0, "tokens": 1000, "turns": 10, "seconds": 60.0,
            "rounds": 0, "failures": [], **kwargs}


class TasksTest(unittest.TestCase):

    def test_shape(self):
        every = tasks.load()
        counted = [t for t in every if run.SIZES["full"][0](t)]
        for chosen, size in ((counted, 12), ([t for t in every if t.reduced], 6)):
            for stratum in ("finish", "write"):
                self.assertEqual(size, sum(t.stratum == stratum for t in chosen))
        pilot = [t for t in every if t.pilot]
        self.assertEqual(3, len(pilot))
        self.assertEqual({"finish", "write"}, {t.stratum for t in pilot})
        self.assertFalse(any(t.reduced for t in pilot))  # it must not preview what counts
        wrong = {p.stem for p in grade.WRONG.glob("*.patch")}
        for stratum in ("finish", "write"):
            self.assertLessEqual(2, sum(t.stratum == stratum and t.target in wrong for t in every))
        for t in every:
            with self.subTest(t.target):
                self.assertGreaterEqual(len(t.cases), 12)
                self.assertEqual(len(t.cases), len(set(t.cases)))
                self.assertTrue((grade.REFERENCES / f"{t.target}.patch").is_file())
                port.parse(t.target)


class GradeTest(unittest.TestCase):

    def grade(self, *passing, before):
        """Grade a patch after which only the passing cases match."""
        task = tasks.Task("str.find", "finish", False, False, ("1", "2", "3", "4"))
        ws = unittest.mock.MagicMock()
        with unittest.mock.patch.object(workspace, "create", return_value=ws), \
                unittest.mock.patch.multiple(
                    grade.gate, scope=lambda ws: [], bar=lambda ws: [], build=lambda ws: [],
                    junit=lambda ws: [], conform=lambda ws, cases: [
                        {"source": c, "match": c in passing} for c in cases]):
            return grade.grade(task, "", None, before)

    def test_scores(self):
        g = self.grade("1", "2", "3", "4", before=["2", "3", "4"])
        self.assertEqual((True, 3, 3, 0), (g["solved"], g["fixed"], g["to_fix"], g["broken"]))
        # Fixing the faults does not make up for breaking what worked
        g = self.grade("2", "3", "4", before=["2", "3", "4"])
        self.assertEqual((False, 3, 3, 1), (g["solved"], g["fixed"], g["to_fix"], g["broken"]))

    def test_fairness(self):
        finish, write = (tasks.Task("x", kind, False, False, ("1", "2", "3", "4"))
                         for kind in ("finish", "write"))
        self.assertIsNone(grade.unfair(finish, ["1", "2", "3"]))
        self.assertIn("only 2", grade.unfair(finish, ["1", "2"]))
        self.assertIsNone(grade.unfair(write, ["1", "2", "3", "4"]))
        self.assertIn("['4']", grade.unfair(write, ["1", "2", "3"]))


class RunTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.args = argparse.Namespace(max_runs=None, max_usd=None, jython=None)
        self.runs = run.schedule(["a", "b"], 1)

    def loop(self, outcome):
        """Run the loop; outcome(task, arm, rep) returns a row or an exception."""
        self.tried = []

        def execute(task, arm, rep, config, out, jython, left):
            self.tried.append((task, arm, rep))
            got = outcome(task, arm, rep)
            if isinstance(got, Exception):
                raise got
            return got
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            code = run.loop(self.runs, {"a": "a", "b": "b"}, {"name": "x"}, self.out, self.args,
                            execute)
        self.printed = printed.getvalue()
        return code

    def errors(self):
        file = self.out / "errors.jsonl"
        return [json.loads(x) for x in file.read_text().splitlines()] if file.exists() else []

    def test_schedule_is_balanced(self):
        runs = run.schedule([f"t{i}" for i in range(12)], 2)
        self.assertEqual((48, 48), (len(runs), len(set(runs))))
        self.assertEqual(12, sum(arm == "agent" for _, arm, _ in runs[::2]))
        for first, second in zip(runs[::2], runs[1::2]):
            self.assertEqual((first[0], first[2]), (second[0], second[2]))

    def test_chosen_tasks(self):
        selected, reps = run.choose(None, ["list.sort", "str.casefold", "list.sort"])
        self.assertEqual((["list.sort", "str.casefold"], 1), (list(selected), reps))
        self.assertEqual((12, 2), (len(run.choose("reduced")[0]), run.choose("reduced")[1]))
        with self.assertRaisesRegex(ValueError, "no task for list.sorted"):
            run.choose(None, ["list.sorted"])
        runs = run.schedule(selected, 1, ["baseline"])
        self.assertEqual([("list.sort", "baseline", 0), ("str.casefold", "baseline", 0)],
                         sorted(runs))

    def test_only_chosen_tasks_can_have_one_arm(self):
        for argv, why in ((["--reduced", "--arm", "agent"], "needs both arms"),
                          (["--tasks", "list.sort"], "requires a --name"),
                          (["--tasks", "list.sort", "--name", "full"], "requires a --name"),
                          (["--tasks", "x", "--name", "y"], "no task for x"),
                          (["--pilot", "--tasks", "list.sort"], "not allowed with")):
            err = io.StringIO()
            with unittest.mock.patch("sys.argv", ["run", "--billing", "plan", *argv]), \
                    contextlib.redirect_stderr(err), self.assertRaises(SystemExit):
                run.main()
            self.assertIn(why, err.getvalue())

    def test_chosen_tasks_forecast_nothing(self):
        self.assertIn("--full", run.usage_summary([row("a", "agent")]))
        self.assertNotIn("--full", run.usage_summary([row("a", "agent")], forecast=False))

    def test_resumes_after_a_usage_limit(self):
        seen = []

        def limited(*key):
            seen.append(key)
            return session.UsageLimit("usage limit reached", 1_800_000_000) \
                if len(seen) == 3 else row(*key)
        self.assertEqual(run.EXIT_PAUSED, self.loop(limited))
        self.assertEqual(2, len(compare.load(self.out)))
        self.assertEqual("UsageLimit", self.errors()[0]["class"])
        self.assertIn("resets", self.printed)
        self.assertEqual(0, self.loop(lambda *key: row(*key)))
        self.assertEqual(self.runs[2:], self.tried)
        self.assertEqual(4, len(compare.load(self.out)))

    def test_service_failures_are_retried_not_scored(self):
        bad = self.runs[1]
        self.assertEqual(run.EXIT_PAUSED, self.loop(
            lambda *key: session.SessionError("500") if key == bad else row(*key)))
        self.assertNotIn(bad, {(r["task"], r["arm"], r["rep"]) for r in compare.load(self.out)})
        self.assertEqual(0, self.loop(lambda *key: row(*key)))
        self.assertEqual([bad], self.tried)

    def test_gives_up_on_a_broken_setup(self):
        self.assertEqual(2, self.loop(lambda *key: workspace.WorkspaceError("no")))
        self.assertEqual(run.GIVE_UP, len(self.tried))

    def test_max_runs(self):
        self.args.max_runs = 1
        self.assertEqual(run.EXIT_PAUSED, self.loop(lambda *key: row(*key)))
        self.assertEqual(1, len(self.tried))

    def test_max_usd_counts_discarded_runs(self):
        self.args.max_usd = 2.5
        error = session.SessionError("500")
        error.spent = 1.0
        first = self.runs[0]
        self.assertEqual(run.EXIT_PAUSED, self.loop(
            lambda *key: error if key == first else row(*key)))
        self.assertEqual(2, len(self.tried))  # 1.0 wasted + 1.0 spent leaves 0.5

    def test_max_usd_assumes_the_worst_of_an_unknown_cost(self):
        self.args.max_usd = run.ASSUMED_USD + 0.5
        self.assertEqual(run.EXIT_PAUSED, self.loop(lambda *key: row(*key, cost_usd=None)))
        self.assertEqual(1, len(self.tried))

    def test_summary_does_not_name_an_arm(self):
        self.loop(lambda *key: row(*key))
        self.assertIn("$1.00", self.printed)
        self.assertNotIn("solved", self.printed)

    def test_frozen_configuration(self):
        run.freeze(self.out, {"base": "1"})
        run.freeze(self.out, {"base": "1"})
        with self.assertRaisesRegex(session.SetupError, "base changed"):
            run.freeze(self.out, {"base": "2"})

    def test_jython_commit_is_pinned(self):
        with unittest.mock.patch.object(workspace, "git", lambda *a, cwd: a[2] + "\n"):
            self.assertEqual("HEAD^{commit}", run.pinned(self.out, None, None))
            (self.out / "config.json").write_text('{"base": "abc"}')
            self.assertEqual("abc^{commit}", run.pinned(self.out, None, None))
            self.assertEqual("def^{commit}", run.pinned(self.out, None, "def"))

    def test_untouched_cases_are_worked_out_once(self):
        with unittest.mock.patch.object(grade, "untouched", return_value={"a": ["1"]}) as work, \
                contextlib.redirect_stdout(io.StringIO()):
            for _ in range(2):
                self.assertEqual({"a": ["1"]}, run.cases_before(self.out, {}, None, "abc"))
        work.assert_called_once()

    def test_both_arms_get_the_same_request(self):
        prompts = {}

        def fake(ws, role, prompt, budget, transcript, **kwargs):
            if role == "port":
                prompts.setdefault(arm, (prompt, kwargs))
            return session.Reply("s", "PORT COMPLETE")

        def work(ws, target, budget, out, cpython, run, log, **settings):
            return port.port(ws, target, budget, out, cpython, run=run, log=log,
                             check=lambda ws, t, s: [], try_probes=lambda ws, t, s: [],
                             start=port.Start("x.c", "X", exists=False), **settings)
        task = tasks.load()[0]
        for arm in compare.ARMS:
            got = run.attempt(task, arm, None, session.Budget(), self.out, "py", False, fake, work)
            # No probe was usable, so the agent must not claim success
            self.assertEqual(arm == "baseline", got["claimed"])
        # Finding nothing to do is a claim that the target is right
        finished = port.Report("x", outcome="unchanged")
        got = run.attempt(task, "agent", None, session.Budget(), self.out, "py", False, fake,
                          lambda *args, **kwargs: finished)
        self.assertEqual((True, True), (got["claimed"], got["early"]))
        (before, options), (after, same) = prompts["baseline"], prompts["agent"]
        self.assertTrue(after.startswith(before))
        self.assertEqual(options, same)


class CompareTest(unittest.TestCase):

    CONFIG = {"name": "x", "model": "m", "effort": "high", "base": "0" * 40}

    def rows(self, baseline, agent, n=12):
        return [row(f"t{i}", arm, rep, solved=f(i))
                for i in range(n) for rep in range(2)
                for arm, f in (("baseline", baseline), ("agent", agent))]

    def test_known_difference(self):
        rows = self.rows(lambda i: i < 3, lambda i: i < 11)
        d, low, high = compare.difference(compare.by_task(rows, lambda r: float(r["solved"])))
        self.assertAlmostEqual(8 / 12, d)
        self.assertTrue(0 < low < d < high)
        text = compare.report(rows, self.CONFIG)
        self.assertIn("solved **more**", text)
        self.assertIn("| Solved | 25% | 92% | +67%", text)

    def test_identical_arms(self):
        self.assertIn("No detectable difference",
                      compare.report(self.rows(lambda i: i % 2, lambda i: i % 2), self.CONFIG))

    def test_worse(self):
        self.assertIn("solved **fewer**",
                      compare.report(self.rows(lambda i: True, lambda i: False), self.CONFIG))

    def test_early_stops_are_reported(self):
        rows = self.rows(lambda i: True, lambda i: True)
        rows += [row("t0", "agent", 2, solved=False, early=True), row("t0", "baseline", 2)]
        self.assertIn("stopped early in 1 runs, finding nothing to do; 1 of those were not solved",
                      compare.report(rows, self.CONFIG))

    def test_one_arm_is_listed_not_compared(self):
        text = compare.report([row("a", "baseline"), row("b", "baseline", solved=False)],
                              {**self.CONFIG, "arms": ["baseline"]})
        self.assertIn("# Port agent: baseline only", text)
        self.assertIn("2 tasks, 2 runs", text)
        self.assertIn("| `b` | no |", text)
        self.assertNotIn("difference", text.lower())

    def test_task_with_one_arm_is_left_out(self):
        table = compare.by_task([row("a", "agent")], lambda r: 1.0)
        self.assertEqual({}, table)


if __name__ == "__main__":
    unittest.main()
