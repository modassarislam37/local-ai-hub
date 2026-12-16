from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.api.schemas import ApprovalDecision, TaskCreate
from hub.database.models import ApprovalRequest, Task
from hub.database.session import get_db
from hub.governance import approvals
from hub.orchestration.engine import manager, task_dict

router = APIRouter(prefix="/api", tags=["tasks"])


@router.get("/tasks")
def list_tasks(status: str | None = None, limit: int = 100, db: Session = Depends(get_db)):
    q = select(Task).order_by(Task.id.desc()).limit(min(limit, 500))
    if status:
        q = q.where(Task.status == status)
    return [task_dict(t) for t in db.scalars(q)]


@router.post("/tasks", status_code=201)
async def create_task(body: TaskCreate, db: Session = Depends(get_db)):
    try:
        t = manager.create(db, objective=body.objective, agent_id=body.agent_id,
                           provider_id=body.provider_id, model=body.model_name,
                           autonomy_mode=body.autonomy_mode, max_steps=body.max_steps)
        db.commit()
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    manager.start(t.id)
    return task_dict(t)


@router.get("/tasks/{task_id}")
def get_task(task_id: int, db: Session = Depends(get_db)):
    t = db.get(Task, task_id)
    if t is None:
        raise HTTPException(404, "task not found")
    return task_dict(t, with_steps=True)


@router.post("/tasks/{task_id}/cancel")
async def cancel_task(task_id: int):
    try:
        t = await manager.cancel(task_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return task_dict(t)


@router.post("/tasks/{task_id}/resume")
async def resume_task(task_id: int, db: Session = Depends(get_db)):
    try:
        manager.resume(task_id)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    db.expire_all()
    return task_dict(db.get(Task, task_id))


@router.get("/approvals")
def list_approvals(status: str | None = "pending", db: Session = Depends(get_db)):
    q = select(ApprovalRequest).order_by(ApprovalRequest.id.desc()).limit(200)
    if status:
        q = q.where(ApprovalRequest.status == status)
    return [approvals.approval_dict(a) for a in db.scalars(q)]


@router.post("/approvals/{approval_id}/decide")
def decide(approval_id: int, body: ApprovalDecision):
    try:
        a = approvals.decide(approval_id, body.approve, body.note)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return approvals.approval_dict(a)
