"""Audit log writer. Every security-relevant action goes through ``audit()``."""
from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.orm import Session

from hub.core.events import bus
from hub.database.models import AuditLog
from hub.database.session import session_scope

log = logging.getLogger("hub.audit")

_SECRET_KEYS = {"api_key", "apikey", "token", "password", "secret", "authorization"}


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            k: ("***" if k.lower() in _SECRET_KEYS else _redact(v)) for k, v in value.items()
        }
    if isinstance(value, list):
        return [_redact(v) for v in value]
    if isinstance(value, str) and len(value) > 4000:
        return value[:4000] + "...[truncated]"
    return value


def audit(
    category: str,
    action: str,
    message: str = "",
    *,
    level: str = "info",
    actor: str = "system",
    agent_id: int | None = None,
    task_id: int | None = None,
    details: dict[str, Any] | None = None,
    db: Session | None = None,
) -> None:
    entry = AuditLog(
        category=category,
        action=action,
        level=level,
        actor=actor,
        message=message,
        agent_id=agent_id,
        task_id=task_id,
        details=_redact(details or {}),
    )
    if db is not None:
        db.add(entry)
        db.flush()
    else:
        with session_scope() as s:
            s.add(entry)
            s.flush()
            s.expunge(entry)
    getattr(log, "warning" if level == "warning" else "error" if level == "error" else "info")(
        "%s.%s %s", category, action, message
    )
    bus.publish(
        "log.created",
        {
            "id": entry.id,
            "category": category,
            "action": action,
            "level": level,
            "message": message,
            "agent_id": agent_id,
            "task_id": task_id,
        },
    )
