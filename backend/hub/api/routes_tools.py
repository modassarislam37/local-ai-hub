from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.api.schemas import CommandCreate, DirectoryCreate, ToolUpdate
from hub.api.serialize import iso
from hub.core.audit import audit
from hub.database.models import PermissionPolicy, ToolDefinition, ToolExecution
from hub.database.session import get_db
from hub.governance.paths import validate_approved_dir

router = APIRouter(prefix="/api", tags=["tools"])


@router.get("/tools")
def list_tools(db: Session = Depends(get_db)):
    return [{"name": t.name, "description": t.description, "risk_level": t.risk_level,
             "mutating": t.mutating, "enabled": t.enabled, "timeout_seconds": t.timeout_seconds,
             "input_schema": t.input_schema}
            for t in db.scalars(select(ToolDefinition).order_by(ToolDefinition.name))]


@router.patch("/tools/{name}")
def update_tool(name: str, body: ToolUpdate, db: Session = Depends(get_db)):
    t = db.get(ToolDefinition, name)
    if t is None:
        raise HTTPException(404, "tool not found")
    t.enabled = body.enabled
    db.commit()
    audit("security", "tool_toggled", f"tool {name} {'enabled' if body.enabled else 'disabled'}")
    return {"name": name, "enabled": t.enabled}


@router.get("/tools/executions")
def executions(tool: str | None = None, task_id: int | None = None, limit: int = 100,
               db: Session = Depends(get_db)):
    q = select(ToolExecution).order_by(ToolExecution.id.desc()).limit(min(limit, 500))
    if tool:
        q = q.where(ToolExecution.tool_name == tool)
    if task_id:
        q = q.where(ToolExecution.task_id == task_id)
    return [{"id": e.id, "tool_name": e.tool_name, "agent_id": e.agent_id, "task_id": e.task_id,
             "step_id": e.step_id, "args": e.args, "status": e.status, "decision": e.decision,
             "error": e.error, "duration_ms": e.duration_ms, "created_at": iso(e.created_at),
             "result_preview": str(e.result)[:500] if e.result else None}
            for e in db.scalars(q)]


@router.get("/permissions")
def permissions(db: Session = Depends(get_db)):
    rows = db.scalars(select(PermissionPolicy).where(PermissionPolicy.agent_id.is_(None))
                      .order_by(PermissionPolicy.kind, PermissionPolicy.value))
    out = {"directories": [], "commands": []}
    for r in rows:
        item = {"id": r.id, "value": r.value, "access": r.access, "enabled": r.enabled}
        out["directories" if r.kind == "directory" else "commands"].append(item)
    return out


@router.post("/permissions/directories", status_code=201)
def add_directory(body: DirectoryCreate, db: Session = Depends(get_db)):
    try:
        path = validate_approved_dir(body.path)
    except ValueError as exc:
        audit("security", "directory_rejected", f"refused to approve {body.path}: {exc}", level="warning")
        raise HTTPException(422, str(exc)) from exc
    existing = db.scalar(select(PermissionPolicy).where(
        PermissionPolicy.kind == "directory", PermissionPolicy.value == str(path),
        PermissionPolicy.agent_id.is_(None)))
    if existing:
        existing.access, existing.enabled = body.access, True
        row = existing
    else:
        row = PermissionPolicy(kind="directory", value=str(path), access=body.access)
        db.add(row)
    db.commit()
    audit("security", "directory_approved", f"approved directory {path} ({body.access})")
    return {"id": row.id, "value": row.value, "access": row.access, "enabled": row.enabled}


@router.post("/permissions/commands", status_code=201)
def add_command(body: CommandCreate, db: Session = Depends(get_db)):
    if db.scalar(select(PermissionPolicy).where(PermissionPolicy.kind == "command",
                                                PermissionPolicy.value == body.command)):
        raise HTTPException(409, "command already allowed")
    row = PermissionPolicy(kind="command", value=body.command)
    db.add(row)
    db.commit()
    audit("security", "command_allowed", f"command '{body.command}' added to allowlist", level="warning")
    return {"id": row.id, "value": row.value, "access": row.access, "enabled": row.enabled}


@router.delete("/permissions/{policy_id}", status_code=204)
def remove_policy(policy_id: int, db: Session = Depends(get_db)):
    row = db.get(PermissionPolicy, policy_id)
    if row is None:
        raise HTTPException(404, "policy not found")
    db.delete(row)
    db.commit()
    audit("security", f"{row.kind}_removed", f"{row.kind} '{row.value}' removed from allowlist")
