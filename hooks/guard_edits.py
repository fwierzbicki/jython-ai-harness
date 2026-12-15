# PreToolUse hook (Edit|Write|MultiEdit|NotebookEdit): steer edits to live source.
#   build output        -> deny: it is regenerated; edit the generator or template
#   ../cpython          -> deny: the reference implementation is read-only
#   Jython 2 legacy dirs -> ask: normally read as prior art, not edited
#   this harness         -> ask: it sets the rules the agent works under
import json, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import checkout  # noqa: E402

ROOT = checkout.ROOT
CPYTHON = ROOT.parent / "cpython"
LEGACY = {"src", "Lib", "lib-python", "Demo", "Doc", "Misc", "ast", "grammar",
          "installer", "maven", "tests"}


def decide(path):
    if path.is_relative_to(CPYTHON):
        return "deny", ("../cpython is the read-only CPython reference. "
                        "Port the behaviour into core/src/main/java instead.")
    if path.is_relative_to(checkout.HARNESS):
        return "ask", ("This changes the agent harness itself (its guide, guards or tools), "
                       "not Jython.")
    if not path.is_relative_to(ROOT):
        return None
    parts = path.relative_to(ROOT).parts
    if "build" in parts:
        return "deny", ("Files under build/ are generated and overwritten by the next build. "
                        "Edit the source named in the Generated code section of the guide.")
    if parts and parts[0] in LEGACY:
        return "ask", (f"{parts[0]}/ is Jython 2 legacy, outside the build. "
                       "New work goes in core/; legacy is read as prior art.")
    return None


def main():
    if not checkout.supported():
        return
    event = json.load(sys.stdin)
    tool_input = event.get("tool_input", {})
    raw = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not raw:
        return
    path = (Path(event.get("cwd", ROOT)) / raw).resolve()
    verdict = decide(path)
    if verdict:
        decision, reason = verdict
        json.dump({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason}}, sys.stdout)


main()
