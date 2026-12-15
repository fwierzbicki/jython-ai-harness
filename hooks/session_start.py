# SessionStart hook: give the agent guide.md, since a plugin cannot supply a
# CLAUDE.md or AGENTS.md. Tool paths in it become absolute.
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import checkout  # noqa: E402


def main():
    if not checkout.supported():
        return
    guide = (checkout.HARNESS / "guide.md").read_text(encoding="utf-8")
    json.dump({"hookSpecificOutput": {
        "hookEventName": "SessionStart",
        "additionalContext":
            guide.replace("${CLAUDE_PLUGIN_ROOT}", checkout.HARNESS.as_posix())}},
        sys.stdout)


main()
