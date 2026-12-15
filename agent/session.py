# Copyright (c) 2026 Frank Wierzbicki
# SPDX-License-Identifier: MIT-0
"""Run Claude sessions in a workspace: the only module that calls the SDK.

The port agent and the eval's baseline both come through here, so they get the
same model, tools, sandbox and limits.
"""

import dataclasses, json, os, subprocess, sys, time
from dataclasses import dataclass, field
from pathlib import Path

import anyio
import claude_agent_sdk as sdk

MODEL = "claude-opus-5-5"
EFFORT = "high"
PORT_TOOLS = ["Read", "Edit", "Write", "Glob", "Grep", "Bash", "Skill", "Agent"]
READ_TOOLS = ["Read", "Glob", "Grep"]

# Credentials that Claude Code prefers to, or that replace, a plan sign-in
OVERRIDES = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE",
             "ANTHROPIC_BASE_URL", "ANTHROPIC_FEDERATION_RULE_ID",
             "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")


class SetupError(Exception):
    """Nothing ran: something must be fixed first."""


class SessionError(Exception):
    """The API or the SDK failed. This says nothing about the model's work."""


class UsageLimit(SessionError):
    """The plan's usage limit or the credit ran out; resets_at may be None."""

    def __init__(self, message, resets_at=None):
        super().__init__(message)
        self.resets_at = resets_at


@dataclass
class Budget:
    """Turns and time shared by all the sessions that work on one task."""

    turns: int = 150
    seconds: float = 45 * 60
    usd: float | None = None  # only meaningful with API billing
    turns_used: int = 0
    started: float = field(default_factory=time.monotonic)
    sessions: dict = field(default_factory=dict)  # id -> latest running totals

    def turns_left(self):
        return self.turns - self.turns_used

    def seconds_left(self):
        return self.seconds - (time.monotonic() - self.started)

    def spent(self):
        return sum(s["cost_usd"] or 0 for s in self.sessions.values())

    def exhausted(self):
        if self.turns_left() <= 0:
            return "turns"
        if self.seconds_left() <= 0:
            return "time"
        if self.usd is not None and self.spent() >= self.usd:
            return "usd"
        return None

    def record(self, session_id, turns, cost, models):
        """Note a finished call. A resumed session reports its running totals,
        so the latest replaces the last and nothing is counted twice."""
        self.turns_used += turns or 0
        self.sessions[session_id] = {"cost_usd": cost, "models": models or {}}


@dataclass
class Reply:
    session_id: str | None
    text: str
    data: object = None  # structured output
    stopped: str | None = None  # "turns", "time", "usd" or "refusal"


def check_billing(mode, env=os.environ):
    """Make sure sessions will be billed the way the user asked."""
    if mode == "api":
        if not env.get("ANTHROPIC_API_KEY"):
            raise SetupError("--billing api needs ANTHROPIC_API_KEY.")
        return
    found = [name for name in OVERRIDES if env.get(name)]
    if found:
        raise SetupError(f"--billing plan would be overridden by {', '.join(found)}. "
                         "Unset it, or use --billing api.")
    cli = Path(sdk.__file__).parent / "_bundled" / "claude"
    out = subprocess.run([str(cli) if cli.exists() else "claude", "auth", "status"],
                         capture_output=True, text=True)
    try:
        status = json.loads(out.stdout)
    except ValueError:
        status = {}
    if not status.get("loggedIn") or status.get("authMethod") != "claude.ai":
        raise SetupError("--billing plan needs a claude.ai sign-in: run `claude` and /login.")


def options(ws, role, budget, *, model=MODEL, effort=EFFORT, resume=None, schema=None,
            cpython=None, api=False):
    """SDK options for a role: "port" edits the checkout, "probe" only reads CPython."""
    port = role == "port"
    readable = [str(ws.jython), str(ws.cpython), str(ws.plugin), str(ws.gradle_home),
                str(ws.tmp)]
    if cpython:  # the interpreter the build runs, which may be under the home directory
        readable.append(str(Path(cpython).resolve().parent.parent))
    # Reads: file tools need approval outside the working directories, which
    # "dontAsk" refuses, and the sandbox hides the rest from Bash. Don't add
    # blockReadsOutsideWorkingDirectories: it also refuses any command that
    # Claude Code cannot analyse, harmless or not.
    hidden = [str(Path.home()), str(ws.tmp.parent)]
    settings = {
        "permissions": {"blockWritesOutsideWorkingDirectories": True},
        "attribution": {"commit": "", "pr": ""}}
    # The plugin's tools use the system's python3, not the one uv runs us with
    path = [d for d in os.environ.get("PATH", "").split(os.pathsep)
            if Path(d) != Path(sys.prefix) / "bin"]
    env = {**ws.env(), "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
           "CLAUDE_CODE_TMPDIR": str(ws.tmp),
           "PATH": os.pathsep.join(path), "VIRTUAL_ENV": ""}
    if api:
        env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"  # keep the key from Bash commands
    return sdk.ClaudeAgentOptions(
        model=model, effort=effort, resume=resume, env=env,
        cwd=str(ws.jython if port else ws.cpython),
        add_dirs=[str(ws.cpython), str(ws.plugin), str(ws.gradle_home),
                  str(ws.tmp)] if port else [],
        tools=PORT_TOOLS if port else READ_TOOLS,
        allowed_tools=[f"Edit(/{ws.jython}/**)", f"Edit(/{ws.tmp}/**)",
                       "Bash", "Skill", "Agent"] if port else [],
        permission_mode="dontAsk",
        system_prompt={"type": "preset", "preset": "claude_code"},
        plugins=[{"type": "local", "path": str(ws.plugin)}] if port else [],
        setting_sources=[], strict_mcp_config=True, settings=json.dumps(settings),
        sandbox={"enabled": True, "failIfUnavailable": True, "autoAllowBashIfSandboxed": True,
                 "allowUnsandboxedCommands": False, "network": {"allowedDomains": []},
                 "filesystem": {"denyRead": hidden, "allowRead": readable,
                                "allowWrite": [str(ws.gradle_home), str(ws.tmp)],
                                "denyWrite": [str(ws.cpython), str(ws.plugin)]}},
        max_turns=max(1, budget.turns_left()),
        max_budget_usd=None if budget.usd is None else max(0.01, budget.usd - budget.spent()),
        output_format={"type": "json_schema", "schema": schema} if schema else None,
        stderr=lambda line: None)


def jsonable(value):
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {"type": type(value).__name__,
                **{f.name: jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}}
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    return value if isinstance(value, (str, int, float, bool, type(None))) else repr(value)


def check_limit(info):
    """Stop at the plan's limit, even when usage credits would carry on past it."""
    if info.status == "rejected" or info.raw.get("isUsingOverage"):
        raise UsageLimit("usage limit reached", info.resets_at)


async def _run(prompt, opts, budget, transcript, query):
    final, last_text, session_id = None, "", None
    stopped = None
    try:
        with anyio.move_on_after(max(1, budget.seconds_left())) as clock:
            async for message in query(prompt=prompt, options=opts):
                with open(transcript, "a", encoding="utf-8") as f:
                    f.write(json.dumps(jsonable(message)) + "\n")
                if isinstance(message, sdk.RateLimitEvent):
                    check_limit(message.rate_limit_info)
                elif isinstance(message, sdk.AssistantMessage):
                    session_id = message.session_id or session_id
                    if message.error in ("rate_limit", "billing_error"):
                        raise UsageLimit(message.error)
                    served = message.model or ""
                    if not served.startswith("<") and not served.startswith(opts.model):
                        raise SessionError(f"asked for {opts.model}, served by {served}")
                    if not message.parent_tool_use_id:
                        last_text = "".join(b.text for b in message.content
                                            if isinstance(b, sdk.TextBlock)) or last_text
                elif isinstance(message, sdk.ResultMessage):
                    final = message
        if clock.cancelled_caught:
            stopped = "time"
    except sdk.ResultError as e:
        if final is None:  # the SDK raised in place of yielding the result
            d = e.data or {}
            final = sdk.ResultMessage(
                subtype=e.subtype or "", duration_ms=0, duration_api_ms=0, is_error=True,
                num_turns=d.get("num_turns", 0), session_id=e.session_id or session_id or "",
                stop_reason=d.get("stop_reason"), total_cost_usd=d.get("total_cost_usd"),
                result=e.result, errors=e.errors, api_error_status=e.api_error_status,
                terminal_reason=e.terminal_reason, model_usage=d.get("modelUsage"))
    except sdk.ClaudeSDKError as e:
        raise SessionError(f"{type(e).__name__}: {e}") from e

    if final is None:
        if stopped:
            budget.record(session_id, 0, None, None)
            return Reply(session_id, last_text, stopped=stopped)
        raise SessionError("the session ended without a result")
    budget.record(final.session_id, final.num_turns, final.total_cost_usd, final.model_usage)
    reply = Reply(final.session_id, final.result or last_text, final.structured_output)
    if final.stop_reason == "refusal":
        reply.stopped = "refusal"
    elif final.subtype == "error_max_turns":
        reply.stopped = "turns"
    elif final.subtype == "error_max_budget_usd":
        reply.stopped = "usd"
    elif final.is_error:
        detail = f"{final.terminal_reason or final.subtype}: {final.result or final.errors}"
        if final.api_error_status in (402, 429):
            raise UsageLimit(detail)
        raise SessionError(detail)
    return reply


def run(ws, role, prompt, budget, transcript, *, query=sdk.query, **kwargs):
    """Run one prompt to completion and return the Reply.

    Raises UsageLimit or SessionError when the service, not the model, stopped it.
    """
    opts = options(ws, role, budget, **kwargs)
    Path(transcript).parent.mkdir(parents=True, exist_ok=True)
    return anyio.run(_run, prompt, opts, budget, transcript, query)
