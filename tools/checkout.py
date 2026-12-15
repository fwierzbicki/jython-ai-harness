# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Locate the Jython checkout being worked on, and say whether it is ours.

The harness lives outside the checkout. ROOT is the top level of the git
working tree holding CLAUDE_PROJECT_DIR (set when Claude Code runs a hook) or
else the current directory. This harness is for Jython 3 targeting Python
3.11: elsewhere (Jython 2, another target version, another project) hooks
stay silent and tools refuse to run.
"""

import os, re, subprocess, sys
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
SUPPORTED = "3.11"


def find_root():
    start = Path(os.environ.get("CLAUDE_PROJECT_DIR") or Path.cwd()).resolve()
    try:
        out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=start,
                             capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return start
    return Path(out.stdout.strip()).resolve() if out.returncode == 0 else start


ROOT = find_root()


def target_version():
    """The Python version CI tests with, or None if it cannot be read."""
    try:
        text = (ROOT / ".github/workflows/unit-tests.yml").read_text(encoding="utf-8")
    except OSError:
        return None
    m = re.search(r"python-version:\s*['\"]?([\d.]+)", text)
    return m.group(1) if m else None


def supported():
    return (ROOT / "core" / "core.gradle").is_file() and target_version() == SUPPORTED


def require():
    """Exit with status 2 unless run in a checkout this harness supports."""
    if not supported():
        print(f"{ROOT} is not a Jython 3 checkout targeting Python {SUPPORTED}; "
              "run this from inside one.", file=sys.stderr)
        sys.exit(2)
