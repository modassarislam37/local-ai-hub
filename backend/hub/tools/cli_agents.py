"""Hand work to the official Claude Code and Codex CLIs, which run on your own subscription.

The hub never reads or reuses the CLIs' login tokens. It runs the official program, which
signs in the way its vendor intended (Claude Pro/Max via Claude Code, ChatGPT via Codex).
API-key variables are removed from the environment so the subscription is used, not
pay-per-use billing. Use these tools for your own work; do not expose a subscription-backed
agent to other people through an API (use provider API keys for that).

Safety:
* high risk: every call needs approval unless you pre-approve it for an agent;
* runs only inside a read-write approved directory;
* read-only by default (Claude Code ``plan`` mode, Codex ``read-only`` sandbox); edits only with
  ``allow_edits`` (Claude ``acceptEdits``, Codex ``workspace-write``). Permission bypass is never used;
* argv only (no shell), timeout, output cap, process killed on cancel.
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
from pathlib import Path

from pydantic import Field

from hub.governance.paths import PermissionDenied, resolve_path
from hub.tools.base import Tool, ToolArgs, ToolContext, ToolError

_HOME = Path.home()
SEARCH_PATH = os.pathsep.join(str(p) for p in (
    _HOME / ".local/bin", _HOME / ".claude/local", _HOME / ".npm-global/bin", _HOME / ".bun/bin",
    _HOME / ".volta/bin", Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/usr/bin"), Path("/bin")))
# Never forward these: the CLIs would switch to pay-per-use API billing (or leak the key).
_STRIP_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY",
              "OPENAI_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX")


def find_cli(name: str) -> str | None:
    return shutil.which(name, path=SEARCH_PATH)


def cli_env() -> dict[str, str]:
    keep = ("HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TMPDIR", "SHELL", "TERM")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PATH"] = SEARCH_PATH
    env.setdefault("HOME", str(_HOME))
    return env


async def _run(argv: list[str], cwd: str, timeout: int, stdin: bytes | None = None) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        *argv, cwd=cwd, env=cli_env(), stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout=timeout)
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.wait()
        raise
    return proc.returncode or 0, out.decode(errors="replace"), err.decode(errors="replace")


class _CliArgs(ToolArgs):
    prompt: str = Field(min_length=1, max_length=100_000, description="the task for the coding agent")
    workdir: str = Field(description="read-write approved directory to work in")
    allow_edits: bool = Field(default=False, description="let it change files in workdir (default read-only)")
    timeout: int = Field(default=600, ge=30, le=1800, description="seconds")


class _CliTool(Tool):
    risk_level = "high"
    mutating = True  # it may edit files when allow_edits is set; never auto-retried
    timeout_seconds = 1810.0
    cli: str

    def check(self, args, ctx: ToolContext) -> None:
        d = resolve_path(args.workdir, ctx.directories, write=True)
        if not d.is_dir():
            raise PermissionDenied("workdir is not a directory")
        if find_cli(self.cli) is None:
            raise ToolError(f"the '{self.cli}' CLI is not installed (searched {SEARCH_PATH})")

    async def verify(self, args, result, ctx):
        ok = result.get("exit_code") == 0 and not result.get("is_error")
        return {"passed": ok, "checks": [f"{self.cli} finished without error: {ok}"]}


class ClaudeCode(_CliTool):
    name = "claude_code"
    description = ("Delegate a coding or analysis task to Claude Code, running on the user's Claude "
                   "subscription, inside an approved folder. Read-only unless allow_edits is true.")
    cli = "claude"

    class Args(_CliArgs):
        model: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9.\-\[\]]*$", max_length=60,
                                  description="e.g. sonnet or opus; default = your Claude Code default")
        max_turns: int = Field(default=20, ge=1, le=200)

    async def run(self, args, ctx):
        cwd = str(resolve_path(args.workdir, ctx.directories, write=True))
        argv = [find_cli("claude") or "claude", "-p", "--output-format", "json",
                "--permission-mode", "acceptEdits" if args.allow_edits else "plan",
                "--max-turns", str(args.max_turns), "--no-session-persistence"]
        if args.model:
            argv += ["--model", args.model]
        # The prompt goes in on stdin, so it can never be parsed as a CLI flag.
        code, out, err = await _run(argv, cwd, args.timeout, stdin=args.prompt.encode())
        limit = int(ctx.limits.get("command_output_limit", 20000))
        try:
            data = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except (json.JSONDecodeError, IndexError):
            data = {}
        if not data:
            return {"exit_code": code, "is_error": True, "result": out[:limit], "stderr": err[:limit], "cwd": cwd}
        return {"exit_code": code, "is_error": bool(data.get("is_error")), "result": str(data.get("result", ""))[:limit],
                "turns": data.get("num_turns"), "duration_ms": data.get("duration_ms"),
                "stderr": err[:2000], "cwd": cwd, "edits_allowed": args.allow_edits}


class Codex(_CliTool):
    name = "codex"
    description = ("Delegate a coding or analysis task to OpenAI Codex CLI, running on the user's ChatGPT "
                   "sign-in, inside an approved folder. Read-only sandbox unless allow_edits is true.")
    cli = "codex"

    class Args(_CliArgs):
        model: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9.\-_]*$", max_length=60)

    async def run(self, args, ctx):
        cwd = str(resolve_path(args.workdir, ctx.directories, write=True))
        with tempfile.TemporaryDirectory() as tmp:
            last = Path(tmp) / "last.txt"
            argv = [find_cli("codex") or "codex", "exec", "--skip-git-repo-check", "-C", cwd,
                    "--sandbox", "workspace-write" if args.allow_edits else "read-only",
                    "--output-last-message", str(last)]
            if args.model:
                argv += ["-m", args.model]
            argv.append("-")  # read the prompt from stdin
            code, out, err = await _run(argv, cwd, args.timeout, stdin=args.prompt.encode())
            final = last.read_text(errors="replace") if last.is_file() else ""
        limit = int(ctx.limits.get("command_output_limit", 20000))
        return {"exit_code": code, "is_error": code != 0, "result": (final or out)[:limit],
                "log": (out + err)[-limit:], "cwd": cwd, "edits_allowed": args.allow_edits}
