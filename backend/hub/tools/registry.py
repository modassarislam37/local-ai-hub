"""Tool registry and the single execution path used by everything that runs a tool."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.settings_store import get_setting
from hub.database.models import Agent, ToolDefinition, ToolExecution
from hub.database.session import session_scope
from hub.governance import policy
from hub.governance.paths import PermissionDenied
from hub.tools.base import Tool, ToolContext, ToolError
from hub.tools.command import RunCommand
from hub.tools.filesystem import (
    CreateFolder,
    ListApprovedDirectories,
    ListDirectory,
    ReadFile,
    SearchFileContents,
    SearchFiles,
    WriteFile,
)
from hub.tools.cli_agents import ClaudeCode, Codex
from hub.tools.hermes_tools import HERMES_TOOLS
from hub.tools.memory_tools import KnowledgeSearch, MemorySave, MemorySearch

TOOLS: dict[str, Tool] = {t.name: t for t in (
    ListApprovedDirectories(), ListDirectory(), ReadFile(), SearchFiles(), SearchFileContents(),
    CreateFolder(), WriteFile(), RunCommand(), MemorySearch(), MemorySave(), KnowledgeSearch(), *HERMES_TOOLS,
    ClaudeCode(), Codex(),
)}


def sync_definitions(db: Session) -> None:
    """Mirror code-defined tools into the tool_definitions table (keeps user's enabled flag)."""
    for t in TOOLS.values():
        row = db.get(ToolDefinition, t.name)
        if row is None:
            row = ToolDefinition(name=t.name, enabled=True)
            db.add(row)
        row.description = t.description
        row.risk_level = t.risk_level
        row.mutating = t.mutating
        row.input_schema = t.schema()
        row.timeout_seconds = t.timeout_seconds


def build_context(db: Session, agent: Agent | None, task_id: int | None) -> ToolContext:
    return ToolContext(
        agent_id=agent.id if agent else None,
        task_id=task_id,
        directories=policy.approved_dirs(db, agent),
        allowed_commands=policy.allowed_commands(db),
        limits={"file_read_limit_bytes": get_setting("file_read_limit_bytes", db),
                "command_output_limit": get_setting("command_output_limit", db),
                "tool_timeout_seconds": get_setting("tool_timeout_seconds", db)},
    )


@dataclass
class Prepared:
    tool: Tool | None
    args: Any = None
    error: str | None = None
    status: str = "ok"  # ok | invalid | denied


def prepare(name: str, raw_args: dict[str, Any], ctx: ToolContext) -> Prepared:
    """Validate untrusted model-supplied arguments and run sandbox checks. No side effects."""
    tool = TOOLS.get(name)
    if tool is None:
        return Prepared(None, error=f"unknown tool '{name}'", status="invalid")
    if not isinstance(raw_args, dict):
        return Prepared(tool, error="arguments must be a JSON object", status="invalid")
    try:
        args = tool.Args.model_validate(raw_args)
    except ValidationError as exc:
        errs = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        return Prepared(tool, error=f"invalid arguments: {errs}", status="invalid")
    try:
        tool.check(args, ctx)
    except PermissionDenied as exc:
        return Prepared(tool, args, error=str(exc), status="denied")
    except ToolError as exc:
        return Prepared(tool, args, error=str(exc), status="invalid")
    return Prepared(tool, args)


@dataclass
class Outcome:
    status: str  # succeeded | failed | denied | timeout
    result: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    verification: dict[str, Any] = field(default_factory=dict)
    duration_ms: float = 0.0
    execution_id: int | None = None


async def execute(prepared: Prepared, ctx: ToolContext, *, decision: str, step_id: int | None = None) -> Outcome:
    """Run an already-authorised tool call with timeout, verification and audit logging."""
    tool, args = prepared.tool, prepared.args
    assert tool is not None and args is not None
    timeout = float(ctx.limits.get("tool_timeout_seconds") or tool.timeout_seconds)
    if tool.timeout_seconds > Tool.timeout_seconds:  # tools that declare they need longer (web, code)
        timeout = max(timeout, tool.timeout_seconds)
    start = time.perf_counter()
    outcome: Outcome
    try:
        tool.check(args, ctx)  # re-check right before running (paths may have changed)
        result = await asyncio.wait_for(tool.run(args, ctx), timeout=timeout)
        try:
            verification = await tool.verify(args, result, ctx)
        except Exception as exc:  # noqa: BLE001
            verification = {"passed": False, "checks": [f"verification error: {exc}"]}
        outcome = Outcome("succeeded", result=result, verification=verification)
    except PermissionDenied as exc:
        outcome = Outcome("denied", error=str(exc))
    except ToolError as exc:
        outcome = Outcome("failed", error=str(exc))
    except asyncio.TimeoutError:
        outcome = Outcome("timeout", error=f"tool timed out after {timeout:.0f}s")
    except asyncio.CancelledError:
        _record(tool.name, args, ctx, Outcome("cancelled", error="cancelled"), decision, step_id, start)
        raise
    except Exception as exc:  # noqa: BLE001
        outcome = Outcome("failed", error=f"{type(exc).__name__}: {exc}")
    outcome.duration_ms = (time.perf_counter() - start) * 1000
    outcome.execution_id = _record(tool.name, args, ctx, outcome, decision, step_id, start)
    return outcome


def _record(name, args, ctx: ToolContext, outcome: Outcome, decision: str, step_id, start) -> int:
    dumped = args.model_dump()
    with session_scope() as db:
        ex = ToolExecution(tool_name=name, agent_id=ctx.agent_id, task_id=ctx.task_id, step_id=step_id,
                           args=dumped, status=outcome.status, decision=decision,
                           result=_trim(outcome.result), error=outcome.error,
                           duration_ms=(time.perf_counter() - start) * 1000)
        db.add(ex)
        db.flush()
        ex_id = ex.id
        level = "info" if outcome.status == "succeeded" else (
            "warning" if outcome.status in ("denied", "failed") else "error")
        audit("tool", f"execution_{outcome.status}",
              f"{name} {outcome.status}" + (f": {outcome.error}" if outcome.error else ""),
              level=level, agent_id=ctx.agent_id, task_id=ctx.task_id,
              details={"tool": name, "args": dumped, "decision": decision, "execution_id": ex_id},
              db=db)
    return ex_id


def _trim(result: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k, v in result.items():
        out[k] = v[:20000] + "...[truncated]" if isinstance(v, str) and len(v) > 20000 else v
    return out


def log_denied(name: str, raw_args: dict, ctx: ToolContext, reason: str, step_id: int | None = None) -> None:
    with session_scope() as db:
        db.add(ToolExecution(tool_name=name, agent_id=ctx.agent_id, task_id=ctx.task_id, step_id=step_id,
                             args=raw_args if isinstance(raw_args, dict) else {}, status="denied",
                             decision="policy", error=reason))
        audit("security", "tool_denied", f"{name} denied: {reason}", level="warning",
              agent_id=ctx.agent_id, task_id=ctx.task_id, details={"tool": name, "args": raw_args}, db=db)
