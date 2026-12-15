# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Build isolated workspaces in which Claude ports one target.

A workspace is a directory holding

    jython/       a clone of one commit: no other history, branch or remote
    cpython/      the reference sources, likewise (a real clone, because
                  guard_edits.py resolves symlinks before judging a path)
    plugin/       this plugin as users install it, without agent/ or evals/
    gradle-home/  an offline Gradle home seeded from the user's own

so a run can neither see another run's work nor the hidden eval cases, and
cannot touch the checkouts it was made from.
"""

import hashlib, os, shutil, subprocess, sys, tempfile
from dataclasses import dataclass
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
PLUGIN_PARTS = (".claude-plugin", "guide.md", "hooks", "skills", "tools")
DEFAULT_PARENT = Path.home() / ".cache" / "jython-port-agent"

BWRAP = shutil.which("bwrap") if sys.platform.startswith("linux") else None

# Any gradlew the agent types works offline, whatever its arguments
OFFLINE = "gradle.startParameter.offline = true\n"


class WorkspaceError(Exception):
    """The workspace could not be built: a setup problem, not a model failure."""


def git(*args, cwd=None):
    out = subprocess.run(["git", *map(str, args)], cwd=cwd, capture_output=True,
                         text=True, encoding="utf-8")
    if out.returncode != 0:
        raise WorkspaceError(f"git {args[0]}: {out.stderr.strip()}")
    return out.stdout


def clone_commit(source, rev, dest):
    """Clone exactly one commit of a local repository, leaving no remote."""
    sha = git("rev-parse", "--verify", f"{rev}^{{commit}}", cwd=source).strip()
    git("init", "-q", "-b", "work", dest)
    git("fetch", "-q", "--depth", "1", "--no-tags",
        "--upload-pack", "git -c uploadpack.allowAnySHA1InWant=true upload-pack",
        Path(source).resolve().as_uri(), sha, cwd=dest)
    git("reset", "-q", "--hard", "FETCH_HEAD", cwd=dest)
    (dest / ".git" / "FETCH_HEAD").unlink(missing_ok=True)  # names the source
    return sha


def seed_gradle_home(source, dest, dist):
    """Copy what an offline build needs: the distribution, jars and settings."""
    dists = Path(source) / "wrapper" / "dists" / dist
    modules = Path(source) / "caches" / "modules-2"
    for needed in (dists, modules):
        if not needed.is_dir():
            raise WorkspaceError(f"{needed} is missing: run ./gradlew :core:test once "
                                 "in the Jython checkout to fill the Gradle cache.")
    copy_tree(dists, dest / "wrapper" / "dists" / dist)
    copy_tree(modules, dest / "caches" / "modules-2")
    (dest / "init.d").mkdir(parents=True)
    (dest / "tmp").mkdir()
    (dest / "init.d" / "offline.gradle").write_text(OFFLINE)
    keep = []
    try:
        for line in (Path(source) / "gradle.properties").read_text().splitlines():
            # Only these two: the file may also hold credentials
            name, _, value = (part.strip() for part in line.partition("="))
            if name in ("jython.cpython", "org.gradle.java.home"):
                # A link's own directory may be hidden from sandboxed commands
                keep.append(f"{name}={Path(value).resolve() if Path(value).exists() else value}")
    except OSError:
        pass
    # A daemon would outlive the sandboxed command that started it
    keep.append("org.gradle.daemon=false")
    (dest / "gradle.properties").write_text("\n".join(keep) + "\n")


def copy_tree(source, dest):
    """Copy a directory, sharing blocks where the file system can."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform.startswith("linux"):
        done = subprocess.run(["cp", "-a", "--reflink=auto", str(source), str(dest)],
                              capture_output=True, text=True)
        if done.returncode != 0:
            raise WorkspaceError(done.stderr.strip())
    else:
        shutil.copytree(source, dest, symlinks=True)


def distribution(jython):
    """Name of the Gradle distribution directory the wrapper asks for."""
    text = (jython / "gradle/wrapper/gradle-wrapper.properties").read_text()
    for line in text.splitlines():
        if line.startswith("distributionUrl="):
            return line.rsplit("/", 1)[1].removesuffix(".zip")
    raise WorkspaceError("gradle-wrapper.properties names no distribution")


@dataclass(frozen=True)
class Workspace:
    top: Path
    base: str  # full SHA of the Jython commit it started from

    @property
    def jython(self):
        return self.top / "jython"

    @property
    def cpython(self):
        return self.top / "cpython"

    @property
    def plugin(self):
        return self.top / "plugin"

    @property
    def gradle_home(self):
        return self.top / "gradle-home"

    @property
    def tmp(self):
        """Scratch space for this workspace's sessions alone. It is outside top
        because Claude Code replaces a long TMPDIR with one that runs share."""
        name = hashlib.sha256(str(self.top).encode()).hexdigest()[:12]
        return Path(tempfile.gettempdir()).resolve() / f"jpa-{name}"

    def env(self):
        """Variables that point the tools, the hooks and Gradle at this workspace."""
        return {"CLAUDE_PROJECT_DIR": str(self.jython),
                "GRADLE_USER_HOME": str(self.gradle_home),
                # Java ignores TMPDIR, and a sandboxed command cannot write to /tmp
                "JAVA_TOOL_OPTIONS": f"-Djava.io.tmpdir={self.gradle_home / 'tmp'}"}

    def run(self, argv, timeout=None, env=None, **kwargs):
        """Run a command in the workspace's Jython checkout.

        Builds and tests run code that Claude wrote, so where bubblewrap is
        installed they get no network and can write only to the workspace.
        """
        argv = [str(a) for a in argv]
        if BWRAP and argv[0] != "git":
            argv = [BWRAP, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                    "--tmpfs", "/tmp", "--bind", str(self.top), str(self.top),
                    "--unshare-net", "--unshare-pid", "--die-with-parent", *argv]
        keep = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_"))}
        return subprocess.run(argv, cwd=self.jython, text=True, encoding="utf-8",
                              errors="replace", capture_output=True, timeout=timeout,
                              env={**keep, **self.env(), **(env or {})}, **kwargs)

    def tool(self, name, *args, timeout=None, **kwargs):
        """Run one of the harness's tools (our copy, which Claude cannot edit)."""
        return self.run([sys.executable, HARNESS / "tools" / name, *args],
                        timeout=timeout, **kwargs)

    def gradle(self, *args, timeout=None):
        name = "gradlew.bat" if os.name == "nt" else "gradlew"
        return self.run([self.jython / name, "--console=plain", *args], timeout=timeout)

    def patch(self):
        """Everything that differs from the base, committed or not, as a patch."""
        index = {"GIT_INDEX_FILE": str(self.top / "patch-index")}
        for args in (["read-tree", self.base], ["add", "-A"]):
            self.check_git(args, index)
        return self.check_git(["diff", "--cached", "--binary", "--no-renames", self.base], index)

    def changed(self):
        """Paths that differ from the base."""
        self.patch()  # brings the index up to date
        out = self.check_git(["diff", "--cached", "--name-only", "--no-renames", "-z", self.base],
                             {"GIT_INDEX_FILE": str(self.top / "patch-index")})
        return [p for p in out.split("\0") if p]

    def apply(self, patch):
        if patch:
            out = self.run(["git", "apply", "--binary", "-"], input=patch)
            if out.returncode != 0:
                raise WorkspaceError(f"git apply: {out.stderr.strip()}")

    def check_git(self, args, env=None):
        out = self.run(["git", *args], env=env)
        if out.returncode != 0:
            raise WorkspaceError(f"git {args[0]}: {out.stderr.strip()}")
        return out.stdout

    def remove(self):
        shutil.rmtree(self.top, ignore_errors=True)
        shutil.rmtree(self.tmp, ignore_errors=True)


def create(name, jython, cpython=None, rev="HEAD", parent=DEFAULT_PARENT):
    """Build a workspace called name from local checkouts; return it."""
    jython = Path(jython).resolve()
    cpython = Path(cpython).resolve() if cpython else jython.parent / "cpython"
    top = Path(parent).resolve() / name
    if top.exists():
        raise WorkspaceError(f"{top} already exists")
    top.mkdir(parents=True)
    try:
        base = clone_commit(jython, rev, top / "jython")
        clone_commit(cpython, "HEAD", top / "cpython")
        (top / "plugin").mkdir()
        for part in PLUGIN_PARTS:
            if (HARNESS / part).is_dir():
                shutil.copytree(HARNESS / part, top / "plugin" / part,
                                ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(HARNESS / part, top / "plugin" / part)
        home = os.environ.get("GRADLE_USER_HOME") or Path.home() / ".gradle"
        seed_gradle_home(home, top / "gradle-home", distribution(top / "jython"))
        ws = Workspace(top, base)
        ws.tmp.mkdir(mode=0o700)
    except BaseException:
        shutil.rmtree(top, ignore_errors=True)
        raise
    return ws
