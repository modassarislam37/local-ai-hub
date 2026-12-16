from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.api.schemas import MemoryCreate
from hub.core.audit import audit
from hub.database.models import Agent, MemoryRecord
from hub.database.session import get_db
from hub.memory import service as memory

router = APIRouter(prefix="/api/memory", tags=["memory"])


@router.get("")
def list_memory(q: str | None = None, kind: str | None = None, agent_id: int | None = None,
                task_id: int | None = None, api_key_id: int | None = None, scope: str | None = None,
                limit: int = 100, db: Session = Depends(get_db)):
    """Memory inspector. scope: hub (no API data) | api (only API data) | mind | all (default)."""
    limit = max(1, min(limit, 500))
    if q:
        hits = memory.search(db, q, agent_id=agent_id, kinds=[kind] if kind else None, limit=limit,
                             api_key_id=api_key_id, all_scopes=True)
        if scope == "hub":
            hits = [h for h in hits if h.record.api_key_id is None]
        elif scope == "api":
            hits = [h for h in hits if h.record.api_key_id is not None]
        elif scope == "mind":
            hits = [h for h in hits if h.record.source == memory.MIND_SOURCE]
        items = [memory.record_to_dict(h.record) | {"score": round(h.score, 3)} for h in hits]
        if task_id:
            items = [i for i in items if i["task_id"] == task_id]
        return items
    stmt = select(MemoryRecord).order_by(MemoryRecord.id.desc()).limit(limit)
    if kind:
        stmt = stmt.where(MemoryRecord.kind == kind)
    if agent_id:
        stmt = stmt.where(MemoryRecord.agent_id == agent_id)
    if task_id:
        stmt = stmt.where(MemoryRecord.task_id == task_id)
    if api_key_id:
        stmt = stmt.where(MemoryRecord.api_key_id == api_key_id)
    if scope == "hub":
        stmt = stmt.where(MemoryRecord.api_key_id.is_(None))
    elif scope == "api":
        stmt = stmt.where(MemoryRecord.api_key_id.is_not(None))
    elif scope == "mind":
        stmt = stmt.where(MemoryRecord.source == memory.MIND_SOURCE)
    return [memory.record_to_dict(r) for r in db.scalars(stmt)]


@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    rows = db.execute(select(MemoryRecord.kind, func.count()).group_by(MemoryRecord.kind)).all()
    return {k: n for k, n in rows}


@router.post("", status_code=201)
def create_memory(body: MemoryCreate, db: Session = Depends(get_db)):
    if body.agent_id and not db.get(Agent, body.agent_id):
        raise HTTPException(404, "agent not found")
    rec = memory.add_memory(db, **body.model_dump(), source="user")
    db.commit()
    audit("memory", "created", f"{rec.kind} memory #{rec.id} added", agent_id=rec.agent_id)
    return memory.record_to_dict(rec)


@router.get("/{memory_id}")
def get_memory(memory_id: int, db: Session = Depends(get_db)):
    return memory.record_to_dict(_get(db, memory_id))


@router.delete("/{memory_id}", status_code=204)
def delete_memory(memory_id: int, db: Session = Depends(get_db)):
    rec = _get(db, memory_id)
    db.delete(rec)
    db.commit()
    audit("memory", "deleted", f"{rec.kind} memory #{memory_id} deleted", agent_id=rec.agent_id)


def _get(db: Session, memory_id: int) -> MemoryRecord:
    r = db.get(MemoryRecord, memory_id)
    if r is None:
        raise HTTPException(404, "memory not found")
    return r
