# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Test the port agent offline: nothing here starts Claude, Gradle or Jython."""

import dataclasses, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

try:
    import claude_agent_sdk as sdk
    from agent import gate, port, probes, session, workspace
except ImportError as e:
    raise unittest.SkipTest(f"run with `uv run`: {e}")

MISSING = port.Start("Objects/unicodeobject.c:1", "PyUnicode.java:1", exists=False,
                     names=("len", "str.find"))
EXISTS = dataclasses.replace(MISSING, exists=True)


def git(cwd, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                           "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout


def make_workspace(top):
    """A workspace around a tiny repository, without a build."""
    repo = top / "jython"
    (repo / "core/src/main").mkdir(parents=True)
    (repo / "core/src/main/A.java").write_text("class A {}\n")
    (repo / "README").write_text("hello\n")
    git(top, "init", "-q", "jython")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    for name in ("cpython", "plugin", "gradle-home"):
        (top / name).mkdir()
    return workspace.Workspace(top, git(repo, "rev-parse", "HEAD").strip())


def result(**kwargs):
    return sdk.ResultMessage(**{
        "subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False,
        "num_turns": 3, "session_id": "s1", "total_cost_usd": 0.5, "result": "PORT COMPLETE",
        "model_usage": {}, **kwargs})


def assistant(text="hi", **kwargs):
    return sdk.AssistantMessage(**{"content": [sdk.TextBlock(text)], "model": session.MODEL,
                                   "session_id": "s1", **kwargs})


def limit(status="rejected", **raw):
    return sdk.RateLimitEvent(rate_limit_info=sdk.RateLimitInfo(status, 1_800_000_000, raw=raw),
                              uuid="u", session_id="s1")


def query(*messages):
    """A stand-in for sdk.query: yields messages, or raises one that is an error."""
    async def fake(prompt, options):
        for m in messages:
            if isinstance(m, Exception):
                raise m
            yield m
    return fake


class Temp(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.ws = make_workspace(self.top)


class SessionTest(Temp):

    def run_session(self, *messages, budget=None):
        self.budget = budget or session.Budget()
        return session.run(self.ws, "port", "go", self.budget, self.top / "t.jsonl",
                           query=query(*messages))

    def test_success(self):
        reply = self.run_session(assistant(), result())
        self.assertEqual(("s1", "PORT COMPLETE", None),
                         (reply.session_id, reply.text, reply.stopped))
        self.assertEqual((3, 0.5), (self.budget.turns_used, self.budget.spent()))
        lines = (self.top / "t.jsonl").read_text().splitlines()
        self.assertEqual(["AssistantMessage", "ResultMessage"],
                         [json.loads(line)["type"] for line in lines])

    def test_resumed_session_cost_is_not_counted_twice(self):
        budget = session.Budget()
        self.run_session(result(total_cost_usd=0.5), budget=budget)
        self.run_session(result(total_cost_usd=0.8), budget=budget)
        self.assertEqual((6, 0.8), (budget.turns_used, budget.spent()))

    def test_caps_stop_the_model(self):
        for subtype, stopped in (("error_max_turns", "turns"), ("error_max_budget_usd", "usd")):
            reply = self.run_session(result(subtype=subtype, is_error=True))
            self.assertEqual(stopped, reply.stopped)
        self.assertEqual("refusal", self.run_session(result(stop_reason="refusal")).stopped)

    def test_raised_result(self):
        error = sdk.ResultError("limit", {"subtype": "error_max_turns", "num_turns": 9,
                                          "session_id": "s1", "total_cost_usd": 2.0})
        self.assertEqual("turns", self.run_session(error).stopped)
        self.assertEqual((9, 2.0), (self.budget.turns_used, self.budget.spent()))

    def test_time_runs_out(self):
        async def slow(prompt, options):
            yield assistant("working")
            await session.anyio.sleep(30)
        budget = session.Budget(seconds=0)  # the session still gets one second
        reply = session.run(self.ws, "port", "go", budget, self.top / "t.jsonl", query=slow)
        self.assertEqual(("time", "working"), (reply.stopped, reply.text))
        self.assertIsNone(budget.sessions["s1"]["cost_usd"])

    def test_usage_limits(self):
        for message in (limit(), limit("allowed", isUsingOverage=True),
                        assistant(error="rate_limit"), assistant(error="billing_error"),
                        result(is_error=True, api_error_status=429)):
            with self.subTest(message=message), self.assertRaises(session.UsageLimit):
                self.run_session(message)
        self.assertIsNone(self.run_session(limit("allowed_warning"), result()).stopped)

    def test_service_failures_are_not_the_models(self):
        for messages in ([result(is_error=True, subtype="error_during_execution")],
                         [sdk.ProcessError("crash", 1)], [assistant()],
                         [assistant(model="claude-haiku-5-5"), result()]):
            with self.subTest(messages=messages), self.assertRaises(session.SessionError) as c:
                self.run_session(*messages)
            self.assertNotIsInstance(c.exception, session.UsageLimit)

    def test_options(self):
        port_options = session.options(self.ws, "port", session.Budget(turns=7))
        self.assertEqual((session.MODEL, "dontAsk", [], True, 7), (
            port_options.model, port_options.permission_mode, port_options.setting_sources,
            port_options.strict_mcp_config, port_options.max_turns))
        self.assertTrue(port_options.sandbox["failIfUnavailable"])
        self.assertFalse(port_options.sandbox["allowUnsandboxedCommands"])
        self.assertFalse({"WebSearch", "WebFetch"} & set(port_options.tools))
        # A bare Read rule would open the hidden cases to the file tools
        self.assertFalse({"Read", "Glob", "Grep"} & set(port_options.allowed_tools))
        self.assertNotIn("blockReads", port_options.settings)
        files = port_options.sandbox["filesystem"]
        self.assertEqual([str(Path.home()), tempfile.gettempdir()], files["denyRead"])
        self.assertIn(str(self.ws.tmp), files["allowRead"])
        self.assertEqual(str(self.ws.tmp), port_options.env["CLAUDE_CODE_TMPDIR"])
        probe = session.options(self.ws, "probe", session.Budget())
        self.assertEqual(["Read", "Glob", "Grep"], probe.tools)
        # Not seeing the port is what makes the probes independent
        self.assertEqual(([], [], str(self.ws.cpython)),
                         (probe.add_dirs, probe.plugins, probe.cwd))

    def test_billing(self):
        with self.assertRaisesRegex(session.SetupError, "needs ANTHROPIC_API_KEY"):
            session.check_billing("api", {})
        session.check_billing("api", {"ANTHROPIC_API_KEY": "k"})
        for name in session.OVERRIDES:
            with self.assertRaisesRegex(session.SetupError, name):
                session.check_billing("plan", {name: "1"})

        def status(**fields):
            return mock.patch.object(session.subprocess, "run", return_value=mock.Mock(
                stdout=json.dumps(fields)))
        with status(loggedIn=True, authMethod="claude.ai"):
            session.check_billing("plan", {})
        for fields in ({"loggedIn": False}, {"loggedIn": True, "authMethod": "console"}):
            with status(**fields), self.assertRaisesRegex(session.SetupError, "sign-in"):
                session.check_billing("plan", {})


class PortTest(Temp):
    """The loop, with a scripted Claude and a scripted gate."""

    SNIPPETS = tuple(f'"a".partition("{i}")' for i in range(port.MIN_PROBES))

    def port(self, replies, verdicts, snippets=SNIPPETS, budget=None, start=MISSING, before=()):
        self.calls, self.checked = [], []
        replies, verdicts = iter(replies), iter(verdicts)

        def run(ws, role, prompt, budget, transcript, **kwargs):
            self.calls.append((role, prompt, kwargs))
            if role == "probe":
                return session.Reply("p", "", {"snippets": list(snippets)})
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        def check(ws, target, sources):
            self.checked.append(list(sources))
            return next(verdicts)

        with mock.patch.object(port, "usable", lambda ws, t, s, c: (list(s), [])):
            return port.port(self.ws, "str.partition", budget or session.Budget(), self.top,
                             "python3.11", run=run, check=check, start=start,
                             try_probes=lambda ws, t, s: list(before), log=lambda m: None)

    DONE = session.Reply("s1", "All good.\nPORT COMPLETE")
    BAD = gate.Failure("tests", "FooTest: one")

    def test_passes_first_time(self):
        r = self.port([self.DONE], [[]])
        self.assertEqual(("ported", True, 0), (r.outcome, r.claimed, r.rounds))
        self.assertEqual(["probe", "port"], [c[0] for c in self.calls])

    def test_nothing_to_do(self):
        r = self.port([], [], start=EXISTS)
        self.assertEqual(("unchanged", list(self.SNIPPETS)), (r.outcome, r.probes))
        self.assertEqual(["probe"], [c[0] for c in self.calls])  # no porting session

    def test_existing_target_is_finished(self):
        wrong = gate.Failure("probe", "differs", self.SNIPPETS[0])
        r = self.port([self.DONE], [[]], start=EXISTS, before=[wrong])
        self.assertEqual(("ported", True, [wrong.source]), (r.outcome, r.existed, r.wrong_before))
        prompt = self.calls[1][1]
        self.assertIn("already exists in Jython", prompt)
        self.assertNotIn(wrong.source, prompt)  # or the port could simply fit the probes

    def test_too_few_probes_do_not_mean_finished(self):
        r = self.port([self.DONE], [[]], start=EXISTS, snippets=self.SNIPPETS[1:])
        self.assertEqual("ported", r.outcome)
        # Nor do enough to begin with, once some are set aside
        absent = gate.Failure("probe", "differs", self.SNIPPETS[0], missing="ord")
        r = self.port([self.DONE], [[]], start=EXISTS, before=[absent])
        self.assertEqual(["probe", "port"], [c[0] for c in self.calls])
        self.assertEqual([{"source": absent.source, "why": "Jython has no ord"}], r.rejected)

    def test_probe_needing_another_name_is_set_aside(self):
        absent = gate.Failure("probe", "differs", self.SNIPPETS[0], missing="ord")
        r = self.port([self.DONE], [[absent]])
        self.assertEqual(("ported", 0, 1), (r.outcome, r.rounds, len(r.rejected)))
        self.assertNotIn(absent.source, r.probes)

    def test_every_probe_set_aside_is_not_a_pass(self):
        absent = gate.Failure("probe", "differs", self.SNIPPETS[0], missing="ord")
        r = self.port([self.DONE], [[absent]], snippets=self.SNIPPETS[:1])
        self.assertEqual("failed", r.outcome)

    def test_probes_can_use_up_the_budget(self):
        r = self.port([], [], budget=session.Budget(turns=0))
        self.assertEqual(("stopped", "turns"), (r.outcome, r.stopped))

    def test_both_arms_task_fits_either_kind(self):
        self.assertIn("may be missing, or exist", port.TASK)
        self.assertIn("Change code that other methods share", port.TASK)
        names = self.port([self.DONE], [[]]) and self.calls[0][1]
        self.assertIn("only these exist\n  (and `str.partition`, when finished): len, str.find.",
                      names)

    def test_repairs_in_the_same_session(self):
        r = self.port([self.DONE, self.DONE], [[self.BAD], []])
        self.assertEqual(("ported", 1), (r.outcome, r.rounds))
        role, prompt, kwargs = self.calls[-1]
        self.assertEqual(("port", "s1"), (role, kwargs["resume"]))
        self.assertIn("FooTest: one", prompt)

    def test_rounds_run_out(self):
        r = self.port([self.DONE] * 4, [[self.BAD]] * 4)
        # Claude says it is complete; the gate disagrees, and the gate decides
        self.assertEqual(("failed", True, 3), (r.outcome, r.claimed, r.rounds))
        self.assertEqual("tests", r.failures[0]["kind"])

    def test_a_cap_ends_the_work(self):
        r = self.port([session.Reply("s1", "", stopped="turns")], [[self.BAD]])
        self.assertEqual(("stopped", "turns", 0), (r.outcome, r.stopped, r.rounds))
        self.assertEqual(2, len(self.calls))

    def test_service_failure_propagates(self):
        with self.assertRaises(session.SessionError):
            self.port([session.SessionError("500")], [])

    def test_dismissed_probe_is_reported(self):
        source = self.SNIPPETS[0]
        probe = gate.Failure("probe", "differs", source)
        reply = session.Reply("s1", "UNRELATED 2: shared argument parser\nPORT COMPLETE")
        r = self.port([self.DONE, reply], [[self.BAD, probe], []],
                      snippets=[source])
        self.assertEqual("ported", r.outcome)
        self.assertEqual([[source], []], self.checked)
        self.assertEqual([{"source": source, "reason": "shared argument parser"}], r.unrelated)

    def test_only_probes_can_be_dismissed(self):
        self.assertEqual({}, port.dismissed("UNRELATED 1: no", {}))

    def test_no_probes_is_not_a_pass(self):
        r = self.port([self.DONE], [[]], snippets=())
        self.assertEqual("failed", r.outcome)

    def test_claim(self):
        for text, want in (("PORT COMPLETE", True), ("x\n`PORT COMPLETE`\n", True),
                           ("PORT INCOMPLETE: no", False), ("PORT COMPLETE\nbut", False),
                           ("", False), (None, False)):
            self.assertEqual(want, port.claimed_complete(text), text)

    def test_target(self):
        self.assertEqual(("str", "partition"), port.parse("str.partition"))
        for bad in ("partition", "set.add", "str.", "str.a b", "str.__len__"):
            with self.subTest(bad), self.assertRaises(session.SetupError):
                port.parse(bad)


class WorkspaceTest(Temp):

    def test_scope_sees_committed_and_untracked_files(self):
        self.assertEqual("scope", gate.scope(self.ws)[0].kind)  # nothing changed
        (self.ws.jython / "core/src/main/B.java").write_text("class B {}\n")
        self.assertEqual([], gate.scope(self.ws))
        self.assertEqual("tests-missing", gate.has_tests(self.ws)[0].kind)
        (self.ws.jython / "README").write_text("changed\n")
        git(self.ws.jython, "commit", "-q", "-a", "-m", "sneaky")
        self.assertEqual(["README is outside core/src/ and build-tools/"],
                         [f.detail for f in gate.scope(self.ws)])

    def test_kernel_tests_count_as_tests(self):
        path = self.ws.jython / "core/src/kernelTest/java/NewTest.java"
        path.parent.mkdir(parents=True)
        path.write_text("class NewTest {}\n")
        self.assertEqual([], gate.has_tests(self.ws))

    def test_junit_names_this_builds_failures(self):
        results = self.ws.jython / "core/build/test-results"

        def report(suite, case, text):
            file = results / suite / f"TEST-{case}.xml"
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f'<testsuite><testcase classname="{case}" name="t()">'
                            f'<failure message="{text}"/></testcase></testsuite>')

        def build(returncode):
            def fake(ws, *args):
                report("kernelTest", "KernelT", "new")
                return subprocess.CompletedProcess(args, returncode, "output", "")
            return mock.patch.object(gate, "gradle", fake)
        report("test", "PyListT", "old")
        report("kernelTest", "KernelT", "old")
        with build(1):
            self.assertEqual(["kernelTest: KernelT: t()\nnew"],
                             [f.detail for f in gate.junit(self.ws)])
        with build(0):
            self.assertEqual([], gate.junit(self.ws))
        with mock.patch.object(gate, "gradle", lambda ws, *a:
                               subprocess.CompletedProcess(a, 1, "no toolchain", "")):
            self.assertEqual(["no toolchain"], [f.detail for f in gate.junit(self.ws)])

    def test_random_race_failure_is_ignored(self):
        race = gate.Failure("tests", "kernelTest: org.python.core.StaticTYPETest: A race takes "
                            "place\norg.opentest4j.AssertionFailedError: Detect < 4 competitors.")
        real = gate.Failure("tests", "kernelTest: org.python.core.TypeInitTest: x\nno")
        for first, second, want in (([], None, []), ([race], [], []), ([race], [real], [real]),
                                    ([race, real], None, [race, real])):
            results = [first] if second is None else [first, second]
            with mock.patch.object(gate, "run_tests", side_effect=results) as run:
                self.assertEqual(want, gate.junit(self.ws))
            self.assertEqual(len(results), run.call_count)

    def test_deliver_leaves_the_checkout_alone(self):
        mine = self.top / "mine"
        git(self.top, "clone", "-q", str(self.ws.jython), str(mine))
        git(mine, "config", "user.name", "t")
        git(mine, "config", "user.email", "t@example.invalid")
        (mine / "README").write_text("work in progress\n")
        git(mine, "add", "README")
        before = git(mine, "status", "--porcelain=v2", "--branch")
        (self.ws.jython / "core/src/main/B.java").write_text("class B { } // é\n",
                                                             encoding="utf-8")
        branch = port.deliver(self.ws, "str.partition", mine)
        self.assertEqual(before, git(mine, "status", "--porcelain=v2", "--branch"))
        self.assertEqual("A\tcore/src/main/B.java",
                         git(mine, "diff", "--name-status", "HEAD", branch).strip())
        self.assertEqual("Implement str.partition()",
                         git(mine, "log", "-1", "--format=%B", branch).strip())

    def test_scratch_space_is_private_and_removed(self):
        other = workspace.Workspace(self.top / "other", "")
        self.assertNotEqual(self.ws.tmp, other.tmp)
        self.ws.tmp.mkdir()
        self.ws.remove()
        self.assertFalse(self.ws.tmp.exists())

    def test_credentials_do_not_reach_the_port(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "secret"}):
            out = self.ws.run([sys.executable, "-c",
                               "import os; print(os.environ.get('ANTHROPIC_API_KEY'))"])
        self.assertEqual("None", out.stdout.strip(), out.stderr)

    def test_clone_holds_one_commit_and_no_remote(self):
        git(self.ws.jython, "commit", "-q", "--allow-empty", "-m", "later")
        dest = self.top / "clone"
        workspace.clone_commit(self.ws.jython, self.ws.base, dest)
        self.assertEqual(("1", ""), (git(dest, "rev-list", "--all", "HEAD", "--count").strip(),
                                     git(dest, "remote")))


class ProbeTest(unittest.TestCase):

    def test_unsupported(self):
        frame = ("case Opcode311.LOAD_CONST: case Opcode311.PRINT_EXPR: case Opcode311.RESUME:\n"
                 "case Opcode311.RETURN_VALUE: case Opcode311.BINARY_OP:\n"
                 "// case Opcode311.IMPORT_NAME:\n")
        self.assertEqual({"LOAD_CONST", "PRINT_EXPR", "RESUME", "RETURN_VALUE", "BINARY_OP"},
                         probes.implemented(frame))
        good, bad, broken = probes.unsupported(["1", "import os", "1 +"], sys.executable, frame)
        self.assertEqual([], good)
        self.assertIn("IMPORT_NAME", bad)
        self.assertTrue(broken)

    def unsupported(self, *sources):
        live = ("LOAD_CONST LOAD_NAME LOAD_FAST STORE_NAME STORE_FAST PRINT_EXPR RESUME "
                "RETURN_VALUE MAKE_FUNCTION GET_ITER FOR_ITER JUMP_BACKWARD BINARY_OP "
                "PUSH_NULL PRECALL CALL POP_TOP LOAD_GLOBAL").split()
        frame = "\n".join(f"case Opcode311.{op}:" for op in live)
        return probes.unsupported(sources, sys.executable, frame + "case Opcode311.NB_ADD ->")

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "opcodes are those of 3.11")
    def test_compound_statements(self):
        self.assertEqual([[]] * 4, self.unsupported(
            "def f(x):\n    return x + x\n\nf(2)", "for c in 'ab': c", "(lambda x: x)(1)",
            "x = 1\nx"))
        # As at the prompt, the next statement needs a blank line before it
        self.assertTrue(self.unsupported("for c in 'ab': c\n5")[0])

    @unittest.skipUnless(sys.version_info[:2] == (3, 11), "opcodes are those of 3.11")
    def test_opcodes_inside_functions(self):
        for source in ("def f(x): return x / 2\n\nf(2)", "(lambda: (lambda x: not x))()",
                       "def f(x):\n    x += 1\n    return x\n\nf(1)"):
            self.assertTrue(self.unsupported(source)[0], source)

    def test_names(self):
        names = probes.names(sys.executable, ["str", "int"])
        self.assertLessEqual({"ord", "str.find", "int.bit_count"}, set(names))
        self.assertFalse([n for n in names if "_" == n.rpartition(".")[2][0]])

    def test_blame(self):
        def blame(target, source, got, want=()):
            return gate.blame(target, {"source": source, "got": {"exceptions": [got]},
                                       "want": {"exceptions": list(want)}})
        no_ord = "NameError: name 'ord' is not defined"
        no_copy = "AttributeError: 'list' object has no attribute 'copy'"
        self.assertEqual("ord", blame("str.find", 'ord("a".find("a"))', no_ord))
        self.assertEqual("list.copy", blame("str.join", '"".join([].copy())', no_copy))
        # The target itself, however it is reached
        self.assertIsNone(blame("builtins.ord", 'ord("a")', no_ord))
        self.assertIsNone(blame("list.copy", "[].copy()", no_copy))
        self.assertIsNone(blame("int.bit_count", "True.bit_count()",
                                "AttributeError: 'bool' object has no attribute 'bit_count'"))
        self.assertEqual("bytes.find", blame(
            "str.find", 'b"a".find(b"a")', "AttributeError: 'bytes' object has no attribute 'find'"))
        # The port's own code looked for it, or CPython says the same
        self.assertIsNone(blame("str.join", '"".join([])', no_copy))
        self.assertIsNone(blame("str.find", '"a".find(ord)', no_ord, [no_ord]))
        self.assertIsNone(blame("str.find", '"a".find("a")', "TypeError: no"))

    def test_lacking(self):
        def conform(*lines):
            return mock.patch.object(gate, "conform", lambda ws, sources: [
                {"want": {}, "got": {"stdout": [], "exceptions": list(lines)}}])
        with conform("NameError: name 'ord' is not defined",
                     "AttributeError: type object 'str' has no attribute 'find'"):
            self.assertEqual({"ord", "str.find"},
                             gate.lacking(None, ["len", "ord", "str.find"]))
            with self.assertRaises(workspace.WorkspaceError):
                gate.lacking(None, ["ord"])

    def test_mentions(self):
        self.assertTrue(gate.mentions("str.find", '"a".find("a")'))
        self.assertFalse(gate.mentions("str.find", '"a".rfind("a")'))


if __name__ == "__main__":
    unittest.main()
