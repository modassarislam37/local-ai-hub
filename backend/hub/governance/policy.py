"""Central permission engine. All tool calls are authorised here, never by the agent."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.core.settings_store import AUTONOMY_MODES, get_setting
from hub.database.models import Agent, PermissionPolicy, ToolDefinition
from hub.governance.paths import ApprovedDir

DEFAULT_ALLOWED_COMMANDS = ["ls", "wc", "head", "tail", "grep", "du", "file", "stat", "date",
                            "pwd", "echo", "sort", "uniq", "diff"]

ALLOW = "allow"
APPROVAL = "require_approval"
DENY = "deny"


@dataclass
class Decision:
    outcome: str  # allow | require_approval | deny
    reason: str
    mode: str


def effective_mode(db: Session, agent: Agent | None, task_mode: str | None = None) -> str:
    for m in (task_mode, agent.autonomy_mode if agent else None, get_setting("autonomy_mode", db)):
        if m in AUTONOMY_MODES:
            return m
    return "supervised"


def approved_dirs(db: Session, agent: Agent | None = None) -> list[ApprovedDir]:
    rows = db.scalars(select(PermissionPolicy).where(
        PermissionPolicy.kind == "directory", PermissionPolicy.enabled.is_(True),
        PermissionPolicy.agent_id.is_(None))).all()
    dirs = [ApprovedDir(Path(r.value), r.access) for r in rows]
    if agent and agent.allowed_directories:
        narrowed = []
        for raw in agent.allowed_directories:
            p = Path(raw)
            for d in dirs:  # an agent can only narrow, never widen, the global allowlist
                if p == d.path or d.path in p.parents:
                    narrowed.append(ApprovedDir(p, d.access))
                    break
        dirs = narrowed
    return dirs


def allowed_commands(db: Session) -> set[str]:
    rows = db.scalars(select(PermissionPolicy).where(
        PermissionPolicy.kind == "command", PermissionPolicy.enabled.is_(True))).all()
    return {r.value for r in rows}


def decide(db: Session, agent: Agent | None, tool: ToolDefinition | None, mode: str) -> Decision:
    if tool is None:
        return Decision(DENY, "unknown tool", mode)
    if not tool.enabled:
        return Decision(DENY, f"tool '{tool.name}' is disabled", mode)
    if agent is not None and tool.name not in (agent.tools or []):
        return Decision(DENY, f"tool '{tool.name}' is not assigned to agent '{agent.name}'", mode)
    pre = set(agent.preapproved_tools or []) if agent else set()
    if mode == "supervised":
        return Decision(APPROVAL, "supervised mode: every tool call needs approval", mode)
    if mode == "controlled":
        if tool.risk_level == "high":
            return Decision(APPROVAL, "high-risk tool always requires approval in controlled mode", mode)
        if tool.risk_level == "low" or tool.name in pre:
            return Decision(ALLOW, f"auto-approved ({tool.risk_level} risk"
                            + (", pre-approved)" if tool.name in pre else ")"), mode)
        return Decision(APPROVAL, f"{tool.risk_level}-risk tool requires approval", mode)
    if mode == "restricted":
        if tool.name in pre:
            return Decision(ALLOW, "restricted mode: tool pre-approved for this agent", mode)
        return Decision(DENY, "restricted mode: tool not pre-approved for this agent", mode)
    return Decision(DENY, f"unknown autonomy mode '{mode}'", mode)
