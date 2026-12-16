"""Dispatch state machine with leases and heartbeats.

Adapted from VNX orchestration's runtime state machine contract (MIT): a dispatch is one unit of
orchestrated work; only listed transitions are allowed; a running dispatch holds a lease that its
heartbeat renews; the reconciler marks expired leases ``stalled`` instead of leaving them looking
busy forever; and every transition writes a receipt to the ledger.
"""
from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.core.timeutil import utcnow
from hub.database import ledger
from hub.database.engine import session_scope
from hub.database.models import Dispatch

TERMINAL = ("completed", "failed", "cancelled")
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("running", "cancelled", "failed"),
    "running": ("completed", "failed", "cancelled", "stalled"),
    "stalled": ("running", "failed", "cancelled"),
    "completed": (),
    "failed": (),
    "cancelled": (),
}


class IllegalTransition(ValueError):
    pass


def new_dispatch_id(kind: str) -> str:
    return f"{utcnow():%Y%m%d-%H%M%S}-{kind[:12]}-{secrets.token_hex(3)}"


def create(db: Session, kind: str, *, title: str = "", instruction: str = "", subject_id: int | None = None,
           agent_id: int | None = None, owner_user_id: int | None = None, parent_dispatch_id: str | None = None,
           lease_seconds: int = 300) -> Dispatch:
    d = Dispatch(dispatch_id=new_dispatch_id(kind), kind=kind, title=title[:300], instruction=instruction,
                 subject_id=subject_id, agent_id=agent_id, owner_user_id=owner_user_id,
                 parent_dispatch_id=parent_dispatch_id, lease_seconds=lease_seconds)
    db.add(d)
    db.flush()
    ledger.append("dispatch.queued", status="info", dispatch_id=d.dispatch_id, agent_id=agent_id,
                  payload={"kind": kind, "title": d.title, "subject_id": subject_id}, db=db)
    return d


def transition(db: Session, d: Dispatch, to: str, *, error: str = "", progress: str | None = None) -> Dispatch:
    if to not in TRANSITIONS.get(d.state, ()):
        raise IllegalTransition(f"dispatch {d.dispatch_id}: {d.state} -> {to} is not allowed")
    now, frm = utcnow(), d.state
    d.state = to
    if to == "running":
        d.started_at = d.started_at or now
        if frm == "stalled":
            d.attempt += 1
        _renew(d, now)
    elif to in TERMINAL:
        d.finished_at, d.lease_expires_at = now, None
    if error:
        d.error = error
    if progress is not None:
        d.progress = progress[:300]
    db.flush()
    status = "failed" if to == "failed" else "ok" if to == "completed" else "info"
    ledger.append(f"dispatch.{to}", status=status, dispatch_id=d.dispatch_id, agent_id=d.agent_id,
                  warnings=[f"was {frm}"] if frm == "stalled" else None,
                  payload={"from": frm, "attempt": d.attempt, **({"error": error[:500]} if error else {})}, db=db)
    return d


def _renew(d: Dispatch, now) -> None:  # noqa: ANN001
    d.heartbeat_at = now
    d.lease_expires_at = now + timedelta(seconds=d.lease_seconds)


def heartbeat(dispatch_id: str, progress: str | None = None) -> None:
    """Renew the lease; a stalled dispatch that beats again goes back to running."""
    with session_scope() as db:
        d = get(db, dispatch_id)
        if d is None or d.state in TERMINAL:
            return
        if d.state == "stalled":
            transition(db, d, "running")
        _renew(d, utcnow())
        if progress is not None:
            d.progress = progress[:300]


def get(db: Session, dispatch_id: str) -> Dispatch | None:
    return db.scalar(select(Dispatch).where(Dispatch.dispatch_id == dispatch_id))


def finish(dispatch_id: str, state: str, error: str = "") -> None:
    with session_scope() as db:
        d = get(db, dispatch_id)
        if d is not None and d.state not in TERMINAL:
            transition(db, d, state, error=error)


@contextmanager
def running(dispatch_id: str) -> Iterator[None]:
    """Mark the dispatch running and tag every ledger receipt written inside the block with it."""
    with session_scope() as db:
        d = get(db, dispatch_id)
        if d is not None and d.state in ("queued", "stalled"):
            transition(db, d, "running")
    token = ledger.current_dispatch.set(dispatch_id)
    try:
        yield
    finally:
        ledger.current_dispatch.reset(token)


def reconcile(db: Session) -> dict[str, int]:
    """Running dispatches whose lease expired become stalled (VNX 'mystery idle' guard)."""
    now, stalled = utcnow(), 0
    for d in db.scalars(select(Dispatch).where(Dispatch.state == "running",
                                               Dispatch.lease_expires_at < now)):
        transition(db, d, "stalled", progress=f"no heartbeat since {d.heartbeat_at:%H:%M:%S}"
                   if d.heartbeat_at else "no heartbeat")
        stalled += 1
    return {"stalled": stalled}


def recover_on_startup() -> int:
    """After a restart nothing is running any more: fail what was in flight, with a receipt each."""
    n = 0
    with session_scope() as db:
        for d in db.scalars(select(Dispatch).where(Dispatch.state.in_(("queued", "running", "stalled")))):
            transition(db, d, "failed", error="Interrupted: the hub stopped while this was in progress.")
            n += 1
    return n


def dispatch_dict(d: Dispatch) -> dict[str, Any]:
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return {"dispatch_id": d.dispatch_id, "kind": d.kind, "subject_id": d.subject_id, "title": d.title,
            "agent_id": d.agent_id, "parent_dispatch_id": d.parent_dispatch_id, "state": d.state,
            "attempt": d.attempt, "progress": d.progress, "error": d.error, "heartbeat_at": iso(d.heartbeat_at),
            "lease_expires_at": iso(d.lease_expires_at), "created_at": iso(d.created_at),
            "started_at": iso(d.started_at), "finished_at": iso(d.finished_at)}
