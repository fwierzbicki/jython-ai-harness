# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Test the eval runner and report offline, with scripted runs."""

import argparse, contextlib, io, json, sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    from agent import port, session, workspace
    from evals import compare, grade, run, tasks
except ImportError as e:
    raise unittest.SkipTest(f"run with `uv run`: {e}")


def row(task, arm, rep=0, solved=True, **kwargs):
    return {"task": task, "arm": arm, "rep": rep, "stratum": "expose", "solved": solved,
            "claimed": True, "stopped": None, "passed": 12 if solved else 6, "cases": 12,
            "tests_added": 2, "cost_usd": 1.0, "tokens": 1000, "turns": 10, "seconds": 60.0,
            "rounds": 0, "failures": [], **kwargs}


class TasksTest(unittest.TestCase):

    def test_shape(self):
        every = tasks.load()
        self.assertEqual(24, len(every))
        for chosen, size in ((every, 12), ([t for t in every if t.reduced], 6)):
            for stratum in ("expose", "write"):
                self.assertEqual(size, sum(t.stratum == stratum for t in chosen))
        self.assertEqual(3, sum(t.pilot for t in every))
        for t in every:
            with self.subTest(t.target):
                self.assertGreaterEqual(len(t.cases), 12)
                self.assertEqual(len(t.cases), len(set(t.cases)))
                self.assertTrue((grade.REFERENCES / f"{t.target}.patch").is_file())
                port.parse(t.target)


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
        self.assertTrue(got["claimed"])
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

    def test_task_with_one_arm_is_left_out(self):
        table = compare.by_task([row("a", "agent")], lambda r: 1.0)
        self.assertEqual({}, table)


if __name__ == "__main__":
    unittest.main()
