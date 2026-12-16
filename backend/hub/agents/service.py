"""Agent configuration, lifecycle and selection."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.database.models import Agent, AgentConfigVersion, Task
from hub.providers.router import NoModelAvailable, resolve
from hub.tools.registry import TOOLS

CONFIG_FIELDS = ("name", "description", "role", "system_prompt", "provider_id", "model_name",
                 "temperature", "max_tokens", "tools", "preapproved_tools", "allowed_directories",
                 "autonomy_mode", "memory_enabled", "memory_window", "execution_mode", "max_steps",
                 "enabled")

ACTIVE_TASK_STATUSES = ("pending", "planning", "running", "awaiting_approval", "verifying")

DEFAULT_AGENT = {
    "name": "General Assistant",
    "description": "General-purpose local assistant that can read and search files in approved folders.",
    "role": "a careful, concise assistant",
    "system_prompt": ("Answer accurately and concisely. When working on tasks, ground every claim in "
                      "tool results and say clearly when something could not be done."),
    "tools": ["list_approved_directories", "list_directory", "read_file", "search_files",
              "search_file_contents", "memory_search", "knowledge_search"],
}


def validate_config(data: dict[str, Any]) -> None:
    unknown = [t for t in data.get("tools", []) + data.get("preapproved_tools", []) if t not in TOOLS]
    if unknown:
        raise ValueError(f"unknown tools: {unknown}")
    if set(data.get("preapproved_tools", [])) - set(data.get("tools", [])):
        raise ValueError("pre-approved tools must also be assigned to the agent")


def snapshot(db: Session, agent: Agent) -> None:
    n = db.scalar(select(func.count()).select_from(AgentConfigVersion)
                  .where(AgentConfigVersion.agent_id == agent.id)) or 0
    db.add(AgentConfigVersion(agent_id=agent.id, version=n + 1,
                              config={f: getattr(agent, f) for f in CONFIG_FIELDS}))


def readiness(db: Session, agent: Agent) -> tuple[bool, str]:
    if not agent.enabled:
        return False, "agent is disabled"
    try:
        route = resolve(db, agent=agent)
    except NoModelAvailable as exc:
        return False, str(exc)
    return True, f"ready on {route.provider_name}/{route.model}"


def lifecycle_status(db: Session, agent: Agent) -> str:
    """Created -> Configured -> Ready -> Running -> Completed/Failed/Stopped."""
    running = db.scalar(select(func.count()).select_from(Task).where(
        Task.agent_id == agent.id, Task.status.in_(ACTIVE_TASK_STATUSES)))
    if running:
        return "running"
    if agent.status in ("completed", "failed", "stopped"):
        return agent.status
    if not agent.system_prompt.strip() and not agent.tools:
        return "created"
    ok, _ = readiness(db, agent)
    return "ready" if ok else "configured"


def create_agent(db: Session, data: dict[str, Any]) -> Agent:
    validate_config(data)
    agent = Agent(**{k: v for k, v in data.items() if k in CONFIG_FIELDS})
    db.add(agent)
    db.flush()
    agent.status = "configured" if (agent.system_prompt or agent.tools) else "created"
    snapshot(db, agent)
    audit("agent", "created", f"agent '{agent.name}' created", agent_id=agent.id, db=db)
    return agent


def update_agent(db: Session, agent: Agent, data: dict[str, Any]) -> Agent:
    merged = {f: getattr(agent, f) for f in CONFIG_FIELDS} | data
    validate_config(merged)
    for k, v in data.items():
        if k in CONFIG_FIELDS:
            setattr(agent, k, v)
    if agent.status == "created" and (agent.system_prompt or agent.tools):
        agent.status = "configured"
    snapshot(db, agent)
    audit("agent", "updated", f"agent '{agent.name}' updated", agent_id=agent.id,
          details={"fields": sorted(data)}, db=db)
    return agent


def seed_default_agent(db: Session) -> None:
    if db.scalar(select(func.count()).select_from(Agent)) == 0:
        create_agent(db, dict(DEFAULT_AGENT))


MIND_AGENT_NAME = "Local Mind"
MIND_AGENT = {
    "name": MIND_AGENT_NAME,
    "description": ("Your Local Mind: answers from knowledge merged from your APIs and conversations, "
                    "learns reusable skills, and curates its own memory."),
    "role": "the user's personal, local knowledge assistant",
    "system_prompt": (
        "You are the user's Local Mind, running entirely on their machine. Ground answers in the "
        "retrieved memories and say when you do not know. Keep memory curated: save durable facts "
        "about the user (target 'user') and lessons for yourself (target 'memory'). When a task "
        "matches a skill, load it first; when you work out a reusable procedure, save it as a skill."),
    "tools": ["memory_search", "memory", "session_search", "skills_list", "skill_view", "skill_manage",
              "todo", "web_search", "web_extract", "list_approved_directories", "list_directory",
              "read_file", "search_files", "search_file_contents", "knowledge_search"],
    "preapproved_tools": ["memory_search", "knowledge_search", "session_search", "skills_list", "skill_view", "todo"],
}


def seed_mind_agent(db: Session) -> None:
    """Create the Local Mind agent once (deleting it later does not bring it back)."""
    from hub.core.settings_store import get_setting, set_setting
    if get_setting("mind_agent_seeded", db):
        return
    if db.scalar(select(Agent).where(Agent.name == MIND_AGENT_NAME)) is None:
        create_agent(db, dict(MIND_AGENT))
    set_setting("mind_agent_seeded", True, db)


def select_agent(db: Session, objective: str) -> Agent | None:
    """Pick the enabled agent whose name/role/description best overlaps the objective."""
    agents = list(db.scalars(select(Agent).where(Agent.enabled.is_(True)).order_by(Agent.id)))
    # The Local Mind is picked explicitly, never by keyword overlap (unless it is the only agent).
    agents = [a for a in agents if a.name != MIND_AGENT_NAME] or agents
    if not agents:
        return None
    words = set(re.findall(r"[a-z]{3,}", objective.lower()))
    best, best_score = agents[0], 0
    for a in agents:
        text = f"{a.name} {a.role} {a.description} {' '.join(a.tools or [])}".lower()
        score = len(words & set(re.findall(r"[a-z]{3,}", text)))
        if score > best_score:
            best, best_score = a, score
    return best


def set_run_outcome(db: Session, agent_id: int | None, outcome: str) -> None:
    if agent_id is None:
        return
    agent = db.get(Agent, agent_id)
    if agent is not None:
        agent.status = outcome
