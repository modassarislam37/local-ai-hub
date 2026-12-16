"""Restricted command execution.

* No shell: argv is executed directly, so pipes, redirects, ``;``, ``$()`` are inert.
* The executable must be on the command allowlist (bare name, resolved via a fixed PATH).
* Working directory must be an approved directory.
* Any argument that looks like a path must resolve inside an approved directory.
* Minimal environment, timeout, output cap; the process is killed on timeout/cancel.
"""
from __future__ import annotations

import asyncio
import os
import shutil

from pydantic import Field

from hub.governance.paths import PermissionDenied, resolve_path
from hub.tools.base import Tool, ToolArgs, ToolContext, ToolError

SAFE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin:/opt/homebrew/bin:/usr/local/bin"
_DANGEROUS_FLAGS = {"-exec", "-execdir", "-delete", "--exec"}


class RunCommand(Tool):
    name = "run_command"
    description = ("Run an allowlisted command (no shell) in an approved directory. "
                   "Provide the command as a list of arguments, e.g. [\"ls\", \"-la\"].")
    risk_level = "high"
    mutating = True  # commands are treated as side-effecting; never auto-retried
    timeout_seconds = 30.0

    class Args(ToolArgs):
        argv: list[str] = Field(min_length=1, max_length=50, description="command and arguments")
        cwd: str | None = Field(default=None, description="working directory (approved)")

    def check(self, args, ctx: ToolContext) -> None:
        exe = args.argv[0]
        if "/" in exe or exe not in ctx.allowed_commands:
            raise PermissionDenied(f"command not allowlisted: {exe}")
        if args.cwd:
            cwd = resolve_path(args.cwd, ctx.directories)
            if not cwd.is_dir():
                raise PermissionDenied("cwd is not a directory")
        for a in args.argv[1:]:
            if "\x00" in a or len(a) > 4096:
                raise PermissionDenied("invalid argument")
            if a in _DANGEROUS_FLAGS:
                raise PermissionDenied(f"argument not allowed: {a}")
            if a.startswith("-") and "=" in a:
                val = a.split("=", 1)[1]
                if "/" in val or val.startswith("~") or val.startswith(".."):
                    resolve_path(val, ctx.directories)
            elif "/" in a or a.startswith("~") or a.startswith(".."):
                resolve_path(a, ctx.directories)

    async def run(self, args, ctx):
        self.check(args, ctx)
        exe = shutil.which(args.argv[0], path=SAFE_PATH)
        if exe is None:
            raise ToolError(f"command not found: {args.argv[0]}")
        cwd = str(resolve_path(args.cwd, ctx.directories)) if args.cwd else str(ctx.directories[0].path)
        limit = int(ctx.limits.get("command_output_limit", 20000))
        env = {"PATH": SAFE_PATH, "LANG": os.environ.get("LANG", "en_US.UTF-8"), "HOME": cwd}
        proc = await asyncio.create_subprocess_exec(
            exe, *args.argv[1:], cwd=cwd, env=env, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
        try:
            out, err = await proc.communicate()
        except asyncio.CancelledError:
            proc.kill()
            await proc.wait()
            raise
        return {"argv": args.argv, "cwd": cwd, "exit_code": proc.returncode,
                "stdout": out.decode(errors="replace")[:limit],
                "stderr": err.decode(errors="replace")[:limit],
                "truncated": len(out) > limit or len(err) > limit}

    async def verify(self, args, result, ctx):
        ok = result.get("exit_code") == 0
        return {"passed": ok, "checks": [f"exit code 0: {ok} (got {result.get('exit_code')})"]}
