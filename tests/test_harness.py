# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Run the hooks and tools as Claude Code does, against temporary checkouts."""

import json, os, re, subprocess, sys, tempfile, unittest
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
TEST = "core/src/test/java/org/python/core/FooTest.java"
CONTEXT_LIMIT = 10_000  # characters a SessionStart hook may add

JAVA = """class FooTest {
    @Test
    void one() {
        assertEquals(1, 1);
        assertEquals(2, 2);
    }
    @ValueSource(strings = {"a", "b"})
    void two() {}
}
"""


class HarnessTest(unittest.TestCase):

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = Path(tmp.name).resolve()
        self.repo = self.top / "jython"
        self.gradle_home = self.top / "gradle"
        self.gradle_home.mkdir()

    def write(self, path, text):
        file = self.repo / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def git(self, *args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                        "-c", "commit.gpgsign=false", *args],
                       cwd=self.repo, check=True, capture_output=True)

    def checkout(self, version="3.11", core=True):
        self.repo.mkdir()
        self.git("init", "-q")
        self.write(".github/workflows/unit-tests.yml", f"python-version: '{version}'\n")
        if core:
            self.write("core/core.gradle", "")
        self.write(TEST, JAVA)
        self.git("add", ".")
        self.git("commit", "-q", "-m", "base")

    def run_script(self, script, *args, stdin="", **env):
        base = {k: v for k, v in os.environ.items()
                if k not in ("CLAUDE_PROJECT_DIR", "JYTHON_CPYTHON")}
        return subprocess.run([sys.executable, str(HARNESS / script), *args],
                              input=stdin, cwd=self.repo, capture_output=True, text=True,
                              env={**base, "GRADLE_USER_HOME": str(self.gradle_home), **env})

    def hook(self, name, **tool_input):
        """The hookSpecificOutput of a hook, or None if it was silent."""
        event = json.dumps({"cwd": str(self.repo), "tool_input": tool_input})
        out = self.run_script(f"hooks/{name}.py", stdin=event,
                              CLAUDE_PROJECT_DIR=str(self.repo))
        self.assertEqual((out.returncode, out.stderr), (0, ""))
        return json.loads(out.stdout)["hookSpecificOutput"] if out.stdout else None

    def decision(self, name, **tool_input):
        out = self.hook(name, **tool_input)
        return out and out["permissionDecision"]

    def use_cpython(self, version):
        """Configure a stand-in CPython that reports the given version."""
        exe = self.top / "fakepython"
        exe.write_text(f"#!/bin/sh\necho {version}\n")
        exe.chmod(0o755)
        (self.gradle_home / "gradle.properties").write_text(f"jython.cpython={exe}\n")
        return exe

    def test_edits(self):
        self.checkout()
        for path, want in [
                ("core/build/x/Opcode311.java", "deny"),
                (str(self.top / "cpython/Python/ceval.c"), "deny"),
                ("src/org/python/core/PyList.java", "ask"),
                (str(HARNESS / "guide.md"), "ask"),
                ("core/src/main/java/org/python/core/PyList.java", None),
                (str(self.top / "elsewhere.txt"), None)]:
            with self.subTest(path):
                self.assertEqual(self.decision("guard_edits", file_path=path), want)

    @unittest.skipIf(os.name == "nt", "stand-in CPython is a shell script")
    def test_gradle(self):
        self.checkout()
        self.use_cpython("3.14")
        self.assertEqual(self.decision("check_gradle", command="./gradlew test"), "deny")
        self.assertIsNone(self.decision("check_gradle", command="cat gradlew"))
        heredoc = "python3 - <<'E'\n1  # it's\nE\n./gradlew test"
        self.assertEqual(self.decision("check_gradle", command=heredoc), "deny")
        self.assertEqual(self.run_script("tools/cpython_target.py").returncode, 1)
        exe = self.use_cpython("3.11")
        self.assertIsNone(self.decision("check_gradle", command="./gradlew test"))
        self.assertEqual(self.run_script("tools/cpython_target.py").stdout.strip(), str(exe))

    def test_commit(self):
        self.checkout()
        commit = "git commit -m x"
        for name, text, want in [
                ("more", JAVA.replace("void two() {}", "void two() { assertTrue(true); }"), None),
                ("disabled", JAVA.replace("@Test", "@Disabled @Test"), "ask"),
                ("assertion", JAVA.replace("        assertEquals(2, 2);\n", ""), "ask"),
                ("example", JAVA.replace('"a", "b"', '"a"'), "ask")]:
            with self.subTest(name):
                self.write(TEST, text)
                self.git("add", ".")
                self.assertEqual(self.decision("check_commit", command=commit), want)
                self.assertEqual(self.run_script("tools/bar_guard.py").returncode,
                                 1 if want else 0)
        self.assertIsNone(self.decision("check_commit", command="git status"))

    def test_bar_covers_every_test_suite(self):
        self.checkout()
        for suite in ("kernelTest", "concurrencyTest"):
            path = f"core/src/{suite}/java/org/python/kernel/FooTest.java"
            with self.subTest(suite):
                self.write(path, JAVA)
                self.git("add", ".")
                self.git("commit", "-q", "-m", suite)
                self.write(path, JAVA.replace("@Test", "@Disabled @Test"))
                self.git("add", ".")
                self.assertIn("disabled", self.run_script("tools/bar_guard.py").stdout)

    def pydiff(self, code):
        """Run code in a new process that has imported pydiff for this checkout."""
        return subprocess.run(
            [sys.executable, "-c", f"import sys; sys.path.insert(0, {str(HARNESS / 'tools')!r})\n"
             f"import pydiff\n{code}"], cwd=self.repo, capture_output=True, text=True,
            env={**os.environ, "CLAUDE_PROJECT_DIR": str(self.repo),
                 "GRADLE_USER_HOME": str(self.gradle_home)})

    def test_pydiff_classpath(self):
        self.checkout()
        self.write("core/core.gradle", "dependencies {\n"
                   "    implementation 'org.x:lib:1.2'\n    // implementation 'org.x:old:1'\n"
                   "    implementation project()\n    runtimeOnly 'org.x:run:1'\n"
                   "    implementation 'org.x:lib:1.2'\n}\n")
        show = "print(pydiff.classpath().split(pydiff.os.pathsep)[2:])"
        self.assertIn("lib-1.2.jar is not in", self.pydiff(show).stderr)
        folder = self.gradle_home / "caches/modules-2/files-2.1/org.x/lib/1.2"
        for sha, name in (("a1", "lib-1.2-sources.jar"), ("b2", "lib-1.2.jar")):
            (folder / sha).mkdir(parents=True)
            (folder / sha / name).write_text("")
        self.assertEqual(f"{[str(folder / 'b2/lib-1.2.jar')]}", self.pydiff(show).stdout.strip())

    def test_pydiff_finds_the_end_of_the_banner(self):
        self.checkout()
        banner = "Jython 3 (prototype) using x\\nCtrl-D to exit.\\n"
        for before in ("", "OpenJDK 64-Bit Server VM warning: x\\n", "a\\nb\\n"):
            for output, want in ((">>> 1\\n>>> \\n", "['1']"),
                                 (">>> Ctrl-D to exit.\\n>>> \\n", "['Ctrl-D to exit.']")):
                out = self.pydiff(f'print(pydiff.jython_stdout("{before}{banner}{output}"))')
                self.assertEqual(want, out.stdout.strip(), out.stderr)

    def test_pydiff_ignores_start_up_notices(self):
        self.checkout()
        out = self.pydiff('print(pydiff.jython_exceptions("Picked up JAVA_TOOL_OPTIONS: -Dx\\n'
                          'SLF4J(W): No SLF4J providers were found.\\nTypeError: x\\n"))')
        self.assertEqual("['TypeError: x']", out.stdout.strip(), out.stderr)

    def test_guide(self):
        self.checkout()
        out = self.hook("session_start")
        self.assertEqual(out["hookEventName"], "SessionStart")
        text = out["additionalContext"]
        self.assertLess(len(text), CONTEXT_LIMIT)
        self.assertNotIn("${", text)
        tools = set(re.findall(r'python3 "([^"]+)"', text))
        self.assertEqual({Path(t).name for t in tools},
                         {"pydiff.py", "cpython_target.py", "bar_guard.py"})
        for tool in tools:
            self.assertTrue(Path(tool).is_file(), tool)

    def test_references(self):
        """Skills and tools named in the guide and skills exist."""
        for doc in [HARNESS / "guide.md", *HARNESS.glob("skills/*/SKILL.md")]:
            text = doc.read_text(encoding="utf-8")
            for skill in re.findall(r"`jython:([\w-]+)`", text):
                self.assertTrue((HARNESS / "skills" / skill / "SKILL.md").is_file(), skill)
            for tool in re.findall(r"\$\{CLAUDE_PLUGIN_ROOT\}/([\w/.]+)", text):
                self.assertTrue((HARNESS / tool).is_file(), tool)

    def assert_inactive(self):
        self.write(TEST, JAVA.replace("@Test", "@Disabled"))
        self.git("add", ".")
        self.use_cpython("2.7")
        self.assertIsNone(self.hook("session_start"))
        self.assertIsNone(self.hook("guard_edits", file_path="src/x.java"))
        self.assertIsNone(self.hook("check_gradle", command="./gradlew test"))
        self.assertIsNone(self.hook("check_commit", command="git commit -m x"))
        for tool, args in [("cpython_target", []), ("bar_guard", []), ("pydiff", ["-c", "1"])]:
            out = self.run_script(f"tools/{tool}.py", *args)
            self.assertEqual(out.returncode, 2, tool)
            self.assertIn("not a Jython 3 checkout", out.stderr)

    def test_inactive_on_jython2(self):
        self.checkout(core=False)
        self.assert_inactive()

    def test_inactive_on_other_target(self):
        self.checkout(version="3.15")
        self.assert_inactive()


if __name__ == "__main__":
    unittest.main()
