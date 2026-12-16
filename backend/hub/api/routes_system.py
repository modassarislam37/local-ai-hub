from __future__ import annotations

import asyncio
import time

from fastapi import APIRouter, Depends, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

import hub
from hub.api.schemas import SettingsUpdate
from hub.api.serialize import iso, provider_dict
from hub.core.audit import audit
from hub.core.config import get_settings
from hub.core.events import bus
from hub.core.settings_store import all_settings, set_setting
from hub.database.models import (
    Agent,
    ApprovalRequest,
    AuditLog,
    MemoryRecord,
    ModelRecord,
    Provider,
    Task,
)
from hub.database.session import get_db, session_scope
from hub.orchestration.engine import ACTIVE, task_dict

router = APIRouter(tags=["system"])
STARTED = time.time()


@router.get("/api/health")
def health(db: Session = Depends(get_db)):
    db.execute(text("SELECT 1"))
    return {"status": "ok", "version": hub.__version__}


@router.get("/api/dashboard")
def dashboard(db: Session = Depends(get_db)):
    providers = list(db.scalars(select(Provider).order_by(Provider.id)))
    count = lambda q: db.scalar(select(func.count()).select_from(q)) or 0  # noqa: E731
    models_available = db.scalar(select(func.count()).select_from(ModelRecord).join(Provider).where(
        ModelRecord.available.is_(True), Provider.status == "online")) or 0
    running_tasks = list(db.scalars(select(Task).where(Task.status.in_(ACTIVE)).order_by(Task.id.desc())))
    recent = db.scalars(select(AuditLog).order_by(AuditLog.id.desc()).limit(12))
    s = get_settings()
    return {
        "providers": [provider_dict(p) for p in providers],
        "models_available": models_available,
        "agents": {"total": count(Agent), "enabled": db.scalar(
            select(func.count()).select_from(Agent).where(Agent.enabled.is_(True))) or 0,
            "running": len({t.agent_id for t in running_tasks if t.agent_id})},
        "tasks": {"active": [task_dict(t) for t in running_tasks],
                  "by_status": dict(db.execute(select(Task.status, func.count()).group_by(Task.status)).all())},
        "pending_approvals": db.scalar(select(func.count()).select_from(ApprovalRequest)
                                       .where(ApprovalRequest.status == "pending")) or 0,
        "memory_records": count(MemoryRecord),
        "recent_activity": [_log(r) for r in recent],
        "system": {"version": hub.__version__, "uptime_seconds": round(time.time() - STARTED),
                   "database": s.resolved_database_url.replace("sqlite:///", ""),
                   "bind": f"{s.host}:{s.port}", "database_ok": True},
    }


@router.get("/api/logs")
def logs(category: str | None = None, level: str | None = None, task_id: int | None = None,
         agent_id: int | None = None, q: str | None = None, before_id: int | None = None,
         limit: int = 100, db: Session = Depends(get_db)):
    stmt = select(AuditLog).order_by(AuditLog.id.desc()).limit(max(1, min(limit, 500)))
    if category:
        stmt = stmt.where(AuditLog.category == category)
    if level:
        stmt = stmt.where(AuditLog.level == level)
    if task_id:
        stmt = stmt.where(AuditLog.task_id == task_id)
    if agent_id:
        stmt = stmt.where(AuditLog.agent_id == agent_id)
    if q:
        stmt = stmt.where(AuditLog.message.ilike(f"%{q}%"))
    if before_id:
        stmt = stmt.where(AuditLog.id < before_id)
    return [_log(r, details=True) for r in db.scalars(stmt)]


def _log(r: AuditLog, details: bool = False) -> dict:
    d = {"id": r.id, "ts": iso(r.ts), "category": r.category, "action": r.action, "level": r.level,
         "actor": r.actor, "message": r.message, "agent_id": r.agent_id, "task_id": r.task_id}
    if details:
        d["details"] = r.details
    return d


@router.get("/api/settings")
def get_app_settings(db: Session = Depends(get_db)):
    s = get_settings()
    return {"values": all_settings(db),
            "environment": {"host": s.host, "port": s.port, "data_dir": str(s.data_dir),
                            "database": s.resolved_database_url.replace("sqlite:///", ""),
                            "test_provider_enabled": s.enable_test_provider,
                            "discovery_enabled": s.discovery_enabled}}


@router.patch("/api/settings")
def update_app_settings(body: SettingsUpdate, db: Session = Depends(get_db)):
    if "custom_cli_agents" in body.values:  # runs programs: only through the admin Connections endpoints
        raise HTTPException(422, "custom agents are managed on the Connections page (/api/subscriptions/custom)")
    try:
        for k, v in body.values.items():
            set_setting(k, v, db)
        db.commit()
    except KeyError as exc:
        raise HTTPException(422, f"unknown setting: {exc}") from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit("system", "settings_updated", f"settings changed: {', '.join(body.values)}",
          level="warning" if "autonomy_mode" in body.values else "info", details=body.values)
    return {"values": all_settings(db)}


@router.get("/api/remote-access")
def remote_access():
    """Addresses at which other devices can reach this hub (set up by scripts/remote-access.sh)."""
    hosts = get_settings().extra_hosts
    return {"enabled": bool(hosts), "urls": [f"https://{h}" for h in hosts],
            "api_base_urls": [f"https://{h}/v1" for h in hosts]}


@router.websocket("/ws")
async def events(ws: WebSocket):
    origin = ws.headers.get("origin")
    if origin and origin not in get_settings().allowed_origins:
        await ws.close(code=1008)
        return
    from hub.auth import service as auth_service
    with session_scope() as db:
        if auth_service.auth_enabled(db) and auth_service.session_user(
                db, ws.cookies.get(auth_service.COOKIE)) is None:
            await ws.close(code=1008)
            return
    await ws.accept()
    q = bus.subscribe()
    try:
        while True:
            try:
                event = await asyncio.wait_for(q.get(), timeout=20)
                await ws.send_json(event)
            except asyncio.TimeoutError:
                await ws.send_json({"type": "ping"})
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        bus.unsubscribe(q)


@router.post("/api/dev/test-provider/script", include_in_schema=False)
def script_test_provider(body: dict):
    """Queue scripted replies for the TEST provider (only when HUB_ENABLE_TEST_PROVIDER=1).
    Used for UI end-to-end checks and demos without a real model."""
    if not get_settings().enable_test_provider:
        raise HTTPException(404, "Not Found")
    from hub.providers import test_provider

    responses = body.get("responses")
    if not isinstance(responses, list) or not all(isinstance(r, (str, float, int)) for r in responses):
        raise HTTPException(422, "responses must be a list of strings/numbers")
    test_provider.queue_responses(*[float(r) if isinstance(r, (int, float)) else r for r in responses])
    return {"queued": len(responses)}
