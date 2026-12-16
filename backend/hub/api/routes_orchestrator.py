"""Orchestrator routes: virtual model names backed by fallback / round-robin chains."""
from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.api.schemas import RouteCreate, RouteTest, RouteUpdate
from hub.api.serialize import iso
from hub.core.audit import audit
from hub.database.models import ModelRecord, ModelRoute, Provider
from hub.database.session import get_db
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.router import NoModelAvailable

router = APIRouter(prefix="/api/routes", tags=["orchestrator"])


def route_dict(db: Session, r: ModelRoute) -> dict:
    targets = []
    for t in r.targets or []:
        p = db.get(Provider, t.get("provider_id")) if t.get("provider_id") else None
        if p is None:  # provider-less target: find where the model lives
            rec = db.scalars(select(ModelRecord).where(ModelRecord.name == t["model"])).first()
            p = rec.provider if rec else None
        targets.append({**t, "provider_name": p.name if p else None, "is_cloud": bool(p and p.is_cloud),
                        "status": p.status if p else "missing"})
    return {"id": r.id, "name": r.name, "description": r.description, "strategy": r.strategy,
            "targets": targets, "enabled": r.enabled, "created_at": iso(r.created_at),
            "updated_at": iso(r.updated_at)}


def _check_name(db: Session, name: str, route_id: int | None = None) -> None:
    if db.scalar(select(ModelRecord).where(ModelRecord.name == name)):
        raise HTTPException(422, f"'{name}' is already the name of a real model; pick another route name")


@router.get("")
def list_routes(db: Session = Depends(get_db)):
    return [route_dict(db, r) for r in db.scalars(select(ModelRoute).order_by(ModelRoute.id))]


@router.post("", status_code=201)
def create_route(body: RouteCreate, db: Session = Depends(get_db)):
    _check_name(db, body.name)
    r = ModelRoute(**body.model_dump(exclude={"targets"}),
                   targets=[t.model_dump() for t in body.targets])
    db.add(r)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "a route with this name exists") from exc
    audit("system", "route_created", f"orchestrator route '{r.name}' ({r.strategy}) → "
          + " → ".join(t["model"] for t in r.targets))
    return route_dict(db, r)


@router.patch("/{route_id}")
def update_route(route_id: int, body: RouteUpdate, db: Session = Depends(get_db)):
    r = _get(db, route_id)
    data = body.model_dump(exclude_unset=True)
    if "name" in data:
        _check_name(db, data["name"], route_id)
    if "targets" in data:
        data["targets"] = [t.model_dump() for t in body.targets or []]
    for k, v in data.items():
        setattr(r, k, v)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "a route with this name exists") from exc
    audit("system", "route_updated", f"orchestrator route '{r.name}' updated", details={"fields": sorted(data)})
    return route_dict(db, r)


@router.delete("/{route_id}", status_code=204)
def delete_route(route_id: int, db: Session = Depends(get_db)):
    r = _get(db, route_id)
    db.delete(r)
    db.commit()
    audit("system", "route_deleted", f"orchestrator route '{r.name}' deleted")


@router.post("/{route_id}/test")
async def test_route(route_id: int, body: RouteTest, db: Session = Depends(get_db)):
    """Send a real prompt through the route and report which target answered."""
    r = _get(db, route_id)
    try:
        route = model_router.resolve(db, model=r.name)
    except NoModelAvailable as exc:
        return {"ok": False, "error": str(exc)}
    start = time.perf_counter()
    try:
        res = await model_router.chat(route, [ChatMessage("user", body.prompt)],
                                      ChatOptions(max_tokens=200, think=False, timeout=120),
                                      purpose=f"route test:{r.name}")
    except ProviderError as exc:
        return {"ok": False, "error": f"every target failed; last error: {exc}"}
    return {"ok": True, "reply": res.content, "served_by": res.raw.get("served_by"),
            "duration_ms": round((time.perf_counter() - start) * 1000)}


def _get(db: Session, route_id: int) -> ModelRoute:
    r = db.get(ModelRoute, route_id)
    if r is None:
        raise HTTPException(404, "route not found")
    return r
