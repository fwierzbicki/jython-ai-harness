# PreToolUse hook (Bash): before any gradlew command, check the build will
# find CPython of the target version. A wrong version fails late and
# confusingly (Opcode3xx mismatch), so stop it here with the fix.
import json, re, sys
from pathlib import Path

# gradlew in command position: at the start, or after ; & | ( or a newline
GRADLEW = re.compile(r"(?:^|[;&|(\n])\s*(?:\S*[/\\])?gradlew(?:\.bat)?(?:\s|$)")

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import checkout  # noqa: E402
import cpython_target  # noqa: E402


def main():
    command = json.load(sys.stdin).get("tool_input", {}).get("command", "")
    if not GRADLEW.search(command) or "--version" in command or "--help" in command:
        return
    if not checkout.supported():
        return
    _, problem = cpython_target.resolve(command)
    if problem:
        json.dump({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": problem}}, sys.stdout)


main()
