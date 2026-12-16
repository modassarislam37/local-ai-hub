"""Data layer API: doctor, backups, the receipt ledger, dispatches, conversation usage and forks."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.api.routes_auth import require_admin
from hub.api.serialize import conversation_dict
from hub.core.audit import audit
from hub.database import dispatch as dispatches
from hub.database import ledger, maintenance, usage
from hub.database.models import Conversation, Dispatch, LedgerReceipt, User
from hub.database.session import get_db

router = APIRouter(tags=["data"])


# --------------------------------------------------------------------------- doctor / maintenance
@router.get("/api/data/doctor")
async def doctor(full: bool = False, _: User | None = Depends(require_admin)):
    return await asyncio.to_thread(maintenance.doctor, full)


@router.post("/api/data/fix")
async def fix(_: User | None = Depends(require_admin)):
    out = await asyncio.to_thread(maintenance.fix)
    audit("system", "data_fix", "doctor repairs run", details=out)
    return out


class RestoreBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    confirm: bool = False


@router.post("/api/data/restore")
async def restore(body: RestoreBody, _: User | None = Depends(require_admin)):
    if not body.confirm:
        raise HTTPException(422, "Restoring replaces all current data. Send confirm: true to proceed.")
    try:
        out = await asyncio.to_thread(maintenance.restore, body.name)
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit("system", "restore", f"database restored from {body.name} (safety backup {out['safety_backup']})",
          level="warning", details=out)
    return out


@router.get("/api/data/backups")
def backups(_: User | None = Depends(require_admin)):
    return maintenance.list_backups()


@router.post("/api/data/backups")
async def make_backup(_: User | None = Depends(require_admin)):
    path = await asyncio.to_thread(maintenance.backup, "manual")
    audit("system", "backup", f"database backup written to {path.name}")
    return {"name": path.name, "bytes": path.stat().st_size}


# --------------------------------------------------------------------------- ledger
@router.get("/api/ledger")
def list_receipts(limit: int = Query(100, ge=1, le=1000), before_id: int | None = None,
                  event_type: str | None = None, dispatch_id: str | None = None, decision: str | None = None,
                  _: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    q = select(LedgerReceipt).order_by(LedgerReceipt.id.desc()).limit(limit)
    if before_id:
        q = q.where(LedgerReceipt.id < before_id)
    if event_type:
        q = q.where(LedgerReceipt.event_type == event_type)
    if dispatch_id:
        q = q.where(LedgerReceipt.dispatch_id == dispatch_id)
    if decision:
        q = q.where(LedgerReceipt.decision == decision)
    return [ledger.receipt_dict(r) for r in db.scalars(q)]


@router.get("/api/ledger/verify")
def verify(_: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    return ledger.verify(db).as_dict()


@router.get("/api/ledger/stats")
def stats(_: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    """Calls, failures, tokens and average latency per provider/model, from the receipts."""
    rows = db.execute(select(
        LedgerReceipt.provider, LedgerReceipt.model, func.count(),
        func.sum(func.iif(LedgerReceipt.status == "failed", 1, 0)),
        func.sum(func.iif(LedgerReceipt.decision == "investigate", 1, 0)),
        func.coalesce(func.sum(LedgerReceipt.input_tokens), 0),
        func.coalesce(func.sum(LedgerReceipt.output_tokens), 0),
        func.avg(LedgerReceipt.duration_ms),
    ).where(LedgerReceipt.event_type == "model.call").group_by(LedgerReceipt.provider, LedgerReceipt.model)
        .order_by(func.count().desc()))
    return [{"provider": p, "model": m, "calls": n, "failed": f, "investigate": inv, "input_tokens": ti,
             "output_tokens": to, "avg_ms": round(avg or 0), "success_rate": round((n - f) / n, 3) if n else None}
            for p, m, n, f, inv, ti, to, avg in rows]


@router.post("/api/ledger/seal")
def seal(_: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    return {"seal": ledger.seal(db), **ledger.verify_seals(db)}


@router.get("/api/ledger/seals")
def seals(_: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    return ledger.verify_seals(db)


# --------------------------------------------------------------------------- smart router / semantic search
@router.get("/api/router/explain")
def explain_route(text: str = Query(..., max_length=4000), db: Session = Depends(get_db)):
    """What the virtual model `auto` would pick for this text, and why."""
    from hub.orchestration import smart_router

    return smart_router.explain(db, text)


@router.get("/api/semantic/status")
def semantic_status(db: Session = Depends(get_db)):
    from hub.memory import semantic

    return semantic.status(db)


@router.post("/api/semantic/reindex")
async def semantic_reindex(_: User | None = Depends(require_admin)):
    from hub.memory import semantic

    return await semantic.index_pending(limit=500)


# --------------------------------------------------------------------------- dispatches
@router.get("/api/dispatches")
def list_dispatches(state: str | None = None, kind: str | None = None, limit: int = Query(100, ge=1, le=500),
                    db: Session = Depends(get_db)):
    q = select(Dispatch).order_by(Dispatch.id.desc()).limit(limit)
    if state:
        q = q.where(Dispatch.state == state)
    if kind:
        q = q.where(Dispatch.kind == kind)
    return [dispatches.dispatch_dict(d) for d in db.scalars(q)]


@router.get("/api/dispatches/{dispatch_id}")
def get_dispatch(dispatch_id: str, db: Session = Depends(get_db)):
    d = dispatches.get(db, dispatch_id)
    if d is None:
        raise HTTPException(404, "dispatch not found")
    receipts = db.scalars(select(LedgerReceipt).where(LedgerReceipt.dispatch_id == dispatch_id)
                          .order_by(LedgerReceipt.id))
    return {**dispatches.dispatch_dict(d), "receipts": [ledger.receipt_dict(r) for r in receipts]}


# --------------------------------------------------------------------------- conversations: usage, lineage, fork
class ForkBody(BaseModel):
    upto_message_id: int | None = None
    title: str | None = Field(default=None, max_length=200)


class ConvFlags(BaseModel):
    pinned: bool | None = None
    archived: bool | None = None


def _conv(db: Session, conv_id: int) -> Conversation:
    c = db.get(Conversation, conv_id)
    if c is None or c.api_key_id is not None:  # API conversations stay private to their API
        raise HTTPException(404, "conversation not found")
    return c


@router.get("/api/conversations/{conv_id}/usage")
def conversation_usage(conv_id: int, db: Session = Depends(get_db)):
    c = _conv(db, conv_id)
    return {"conversation_id": c.id, "message_count": c.message_count, "input_tokens": c.input_tokens,
            "output_tokens": c.output_tokens, "by_model": usage.usage_for(db, c.id)}


@router.get("/api/conversations/{conv_id}/lineage")
def conversation_lineage(conv_id: int, db: Session = Depends(get_db)):
    return usage.lineage(db, _conv(db, conv_id))


@router.post("/api/conversations/{conv_id}/fork")
def fork_conversation(conv_id: int, body: ForkBody, db: Session = Depends(get_db)):
    try:
        new = usage.fork(db, _conv(db, conv_id), upto_message_id=body.upto_message_id, title=body.title)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    db.commit()
    return conversation_dict(new, with_messages=True)


class CompressBody(BaseModel):
    keep_last: int = Field(default=6, ge=2, le=100)


@router.post("/api/conversations/{conv_id}/compress")
async def compress_conversation(conv_id: int, request: Request, body: CompressBody | None = None,
                                db: Session = Depends(get_db)):
    """Summarise the older part into a new, linked conversation that continues from the summary."""
    from hub.memory import compress
    from hub.providers.base import ProviderError
    from hub.providers.router import NoModelAvailable

    _conv(db, conv_id)
    db.close()
    user = getattr(request.state, "user", None)
    try:
        return await compress.compress(conv_id, keep_last=(body or CompressBody()).keep_last,
                                       user_id=user.id if user else None)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except (ProviderError, NoModelAvailable) as exc:
        raise HTTPException(409, str(exc)) from exc


@router.patch("/api/conversations/{conv_id}/flags")
def set_flags(conv_id: int, body: ConvFlags, db: Session = Depends(get_db)):
    c = _conv(db, conv_id)
    if body.pinned is not None:
        c.pinned = body.pinned
    if body.archived is not None:
        c.archived = body.archived
    db.commit()
    return conversation_dict(c)
