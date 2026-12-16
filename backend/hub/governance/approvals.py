"""Approval requests: created by the orchestrator, decided by the user."""
from __future__ import annotations

import asyncio
from typing import Any

from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.events import bus
from hub.core.timeutil import utcnow
from hub.database.models import ApprovalRequest
from hub.database.session import session_scope

_waiters: dict[int, asyncio.Event] = {}


def approval_dict(a: ApprovalRequest) -> dict[str, Any]:
    return {"id": a.id, "task_id": a.task_id, "step_id": a.step_id, "agent_id": a.agent_id,
            "tool_name": a.tool_name, "args": a.args, "risk_level": a.risk_level,
            "reason": a.reason, "status": a.status, "note": a.note,
            "created_at": a.created_at.isoformat(),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None}


def create(db: Session, *, task_id: int | None, step_id: int | None, agent_id: int | None,
           tool_name: str, args: dict, risk_level: str, reason: str) -> ApprovalRequest:
    a = ApprovalRequest(task_id=task_id, step_id=step_id, agent_id=agent_id, tool_name=tool_name,
                        args=args, risk_level=risk_level, reason=reason)
    db.add(a)
    db.flush()
    audit("approval", "requested", f"{tool_name} needs approval: {reason}", agent_id=agent_id,
          task_id=task_id, details={"approval_id": a.id, "args": args}, db=db)
    bus.publish("approval.created", approval_dict(a))
    return a


def decide(approval_id: int, approve: bool, note: str | None = None, actor: str = "user") -> ApprovalRequest:
    with session_scope() as db:
        a = db.get(ApprovalRequest, approval_id)
        if a is None:
            raise LookupError("approval not found")
        if a.status != "pending":
            raise ValueError(f"approval already {a.status}")
        a.status = "approved" if approve else "rejected"
        a.note = note
        a.decided_at = utcnow()
        audit("approval", a.status, f"{a.tool_name} {a.status} by {actor}", actor=actor,
              agent_id=a.agent_id, task_id=a.task_id,
              details={"approval_id": a.id, "note": note, "args": a.args}, db=db)
        db.flush()
        data = approval_dict(a)
    bus.publish("approval.decided", data)
    ev = _waiters.get(approval_id)
    if ev:
        ev.set()
    return a


def expire_for_task(db: Session, task_id: int, status: str = "expired") -> None:
    for a in db.query(ApprovalRequest).filter_by(task_id=task_id, status="pending"):
        a.status = status
        a.decided_at = utcnow()
        bus.publish("approval.decided", approval_dict(a))
        ev = _waiters.get(a.id)
        if ev:
            ev.set()


async def wait(approval_id: int, timeout: float) -> str:
    """Wait for a decision. Returns approved | rejected | expired | timeout."""
    ev = _waiters.setdefault(approval_id, asyncio.Event())
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    try:
        while True:
            with session_scope() as db:
                a = db.get(ApprovalRequest, approval_id)
                status = a.status if a else "expired"
            if status != "pending":
                return status
            remaining = deadline - loop.time()
            if remaining <= 0:
                with session_scope() as db:
                    a = db.get(ApprovalRequest, approval_id)
                    if a and a.status == "pending":
                        a.status = "expired"
                        a.decided_at = utcnow()
                return "timeout"
            try:  # poll as a fallback in case the decision came from another process
                await asyncio.wait_for(ev.wait(), timeout=min(remaining, 2.0))
            except asyncio.TimeoutError:
                pass
    finally:
        _waiters.pop(approval_id, None)
