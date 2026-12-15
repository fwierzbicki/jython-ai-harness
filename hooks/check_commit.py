# PreToolUse hook (Bash): before a git commit, ask the user when the change
# lowers the testing bar (tools/bar_guard.py lists what counts). Tightening
# the bar passes silently; loosening it needs a human's yes.
import json, re, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import checkout  # noqa: E402
import bar_guard  # noqa: E402

COMMIT = re.compile(r"(?:^|[;&|(\n])\s*git\s+(?:-C\s+\S+\s+)?commit\b")
ADD = re.compile(r"(?:^|[;&|(\n])\s*git\s+(?:-C\s+\S+\s+)?add\b")
ALL = re.compile(r"\scommit\b.*\s(?:-[a-zA-Z]*a[a-zA-Z]*|--all)\b")


def main():
    command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
    if not COMMIT.search(command) or not checkout.supported():
        return
    base = "HEAD~1" if "--amend" in command else "HEAD"
    # Changes staged in the same command, or by -a, are not in the index yet.
    staged = not (ADD.search(command) or ALL.search(command))
    try:
        found = list(bar_guard.findings(base, staged))
    except RuntimeError:
        return  # not our job to diagnose git; let the commit report it
    if found:
        json.dump({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason":
                "This commit may lower the testing bar (bar_guard.py):\n- "
                + "\n- ".join(found)
                + "\nApprove only if each is deliberate and the commit message says why."}},
            sys.stdout)


main()
