"""AI Training Center API."""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user
from hub.core.audit import audit
from hub.database.models import Agent, TrainingExample, TrainingProgram, TrainingRun, User
from hub.database.session import get_db
from hub.training import service as training

router = APIRouter(prefix="/api/training", tags=["training center"])


class MemberRef(BaseModel):
    model_config = ConfigDict(extra="forbid")
    type: Literal["model", "agent", "auto"] = "model"
    model: str | None = Field(default=None, max_length=200)
    provider_id: int | None = None
    agent_id: int | None = None

    @field_validator("model")
    @classmethod
    def _strip(cls, v: str | None) -> str | None:
        return v.strip() if v else v


class TrainingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    examples_per_skill: int | None = Field(default=None, ge=1, le=200)
    exam_per_skill: int | None = Field(default=None, ge=1, le=20)
    min_score: int | None = Field(default=None, ge=0, le=10)
    target_score: float | None = Field(default=None, ge=0, le=10)
    max_rounds: int | None = Field(default=None, ge=1, le=50)
    auto_continue: bool | None = None
    iters: int | None = Field(default=None, ge=10, le=20000)
    batch_size: int | None = Field(default=None, ge=1, le=64)
    learning_rate: float | None = Field(default=None, gt=0, le=1e-2)
    num_layers: int | None = Field(default=None, ge=1, le=128)
    concurrency: int | None = Field(default=None, ge=1, le=8)
    review_batch: int | None = Field(default=None, ge=1, le=10)
    system_prompt: str | None = Field(default=None, max_length=4000)
    knowledge_base_id: int | None = Field(default=None, ge=1)
    focus_prompts: list[str] | None = Field(default=None, max_length=20)


class ProgramBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    goal: str = Field(default="", max_length=4000)
    skills: list[str] = Field(default_factory=list, max_length=30)
    trainee_model: str = Field(min_length=1, max_length=200)
    trainee_provider_id: int | None = None
    base_model: str | None = Field(default=None, max_length=300)
    output_name: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    method: Literal["lora", "dataset"] = "lora"
    teachers: list[MemberRef] = Field(default_factory=list, max_length=12)
    judge: MemberRef | None = None
    config: TrainingConfig = Field(default_factory=TrainingConfig)


class ProgramUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    goal: str | None = Field(default=None, max_length=4000)
    skills: list[str] | None = Field(default=None, max_length=30)
    trainee_model: str | None = Field(default=None, min_length=1, max_length=200)
    trainee_provider_id: int | None = None
    base_model: str | None = Field(default=None, max_length=300)
    output_name: str | None = Field(default=None, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
    method: Literal["lora", "dataset"] | None = None
    teachers: list[MemberRef] | None = Field(default=None, max_length=12)
    judge: MemberRef | None = None
    config: TrainingConfig | None = None


def _check_refs(db: Session, refs: list[MemberRef]) -> list[dict[str, Any]]:
    out = []
    for r in refs:
        if r.type == "agent":
            if not r.agent_id or db.get(Agent, r.agent_id) is None:
                raise HTTPException(404, f"agent #{r.agent_id} not found")
        elif r.type == "model" and not r.model:
            raise HTTPException(422, "a model teacher needs a model name")
        out.append(r.model_dump(exclude_none=True))
    return out


def _program(db: Session, pid: int, user: User | None) -> TrainingProgram:
    p = db.get(TrainingProgram, pid)
    if p is None or (user is not None and not user.is_admin and p.owner_user_id not in (None, user.id)):
        raise HTTPException(404, "program not found")
    return p


@router.get("/presets")
def presets():
    """Ollama model -> MLX weights to fine-tune, and the default round settings."""
    return {"base_models": training.MLX_PRESETS, "defaults": training.DEFAULTS,
            "ollama_importable": {k: training.importable_preset(k) for k in training.MLX_PRESETS}}


@router.get("/programs")
def list_programs(user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    q = select(TrainingProgram).order_by(TrainingProgram.id.desc())
    if user is not None and not user.is_admin:
        q = q.where(TrainingProgram.owner_user_id.in_((user.id,)) | TrainingProgram.owner_user_id.is_(None))
    return [training.program_dict(p, db) for p in db.scalars(q)]


@router.post("/programs", status_code=201)
def create_program(body: ProgramBody, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    p = TrainingProgram(
        name=body.name.strip(), goal=body.goal.strip(),
        skills=[s.strip()[:200] for s in body.skills if s.strip()],
        trainee_model=body.trainee_model.strip(), trainee_provider_id=body.trainee_provider_id,
        base_model=(body.base_model or training.suggest_base_model(body.trainee_model) or "").strip(),
        output_name=(body.output_name or body.name).strip(), method=body.method,
        teachers=_check_refs(db, body.teachers), judge=_check_refs(db, [body.judge])[0] if body.judge else None,
        config=body.config.model_dump(exclude_none=True), owner_user_id=user.id if user else None)
    db.add(p)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, f"a program called '{body.name}' already exists") from exc
    audit("agent", "training_program_created", f"training program '{p.name}' for {p.trainee_model} created")
    return training.program_dict(p, db)


@router.get("/programs/{pid}")
def get_program(pid: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return training.program_dict(_program(db, pid, user), db)


@router.patch("/programs/{pid}")
def update_program(pid: int, body: ProgramUpdate, user: User | None = Depends(current_user),
                   db: Session = Depends(get_db)):
    p = _program(db, pid, user)
    if p.status == "training":
        raise HTTPException(409, "stop the running round before changing the program")
    changes = body.model_dump(exclude_unset=True)
    if "teachers" in changes:
        changes["teachers"] = _check_refs(db, body.teachers or [])
    if "judge" in changes:
        changes["judge"] = _check_refs(db, [body.judge])[0] if body.judge else None
    if "config" in changes:
        changes["config"] = {**(p.config or {}), **(body.config.model_dump(exclude_none=True) if body.config else {})}
    if "skills" in changes:
        changes["skills"] = [s.strip()[:200] for s in body.skills or [] if s.strip()]
    for k, v in changes.items():
        setattr(p, k, v)
    if p.status in ("graduated", "failed"):
        p.status = "idle"
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "that name is taken") from exc
    return training.program_dict(p, db)


@router.delete("/programs/{pid}", status_code=204)
def delete_program(pid: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    p = _program(db, pid, user)
    if p.status == "training":
        raise HTTPException(409, "stop the running round first")
    db.delete(p)
    db.commit()
    audit("agent", "training_program_deleted", f"training program '{p.name}' deleted (trained models stay in Ollama)",
          level="warning")


@router.post("/programs/{pid}/start", status_code=202)
async def start(pid: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _program(db, pid, user)
    db.close()
    try:
        run_id = training.start_round(pid)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"run_id": run_id}


@router.post("/runs/{run_id}/stop")
async def stop(run_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(TrainingRun, run_id)
    if r is None:
        raise HTTPException(404, "round not found")
    _program(db, r.program_id, user)
    with_auto_off = db.get(TrainingProgram, r.program_id)
    with_auto_off.config = {**(with_auto_off.config or {}), "auto_continue": False}  # a stop means stop
    db.commit()
    db.close()
    return {"stopped": await training.cancel_round(run_id)}


@router.get("/runs/{run_id}")
def get_run(run_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    r = db.get(TrainingRun, run_id)
    if r is None:
        raise HTTPException(404, "round not found")
    _program(db, r.program_id, user)
    return training.run_dict(r, with_log=True)


@router.get("/programs/{pid}/examples")
def examples(pid: int, split: Literal["train", "exam"] = "train", verdict: str | None = None,
             skill: str | None = None, limit: int = Query(100, ge=1, le=1000), offset: int = Query(0, ge=0),
             user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _program(db, pid, user)
    q = select(TrainingExample).where(TrainingExample.program_id == pid, TrainingExample.split == split)
    if verdict:
        q = q.where(TrainingExample.verdict == verdict)
    if skill:
        q = q.where(TrainingExample.skill == skill)
    return [training.example_dict(e) for e in db.scalars(q.order_by(TrainingExample.id.desc())
                                                           .offset(offset).limit(limit))]


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")
    verdict: Literal["accepted", "rejected"]


@router.patch("/examples/{eid}")
def set_verdict(eid: int, body: Verdict, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Overrule the judge: you have the last word on what the trainee learns."""
    e = db.get(TrainingExample, eid)
    if e is None or e.split != "train":
        raise HTTPException(404, "lesson not found")
    _program(db, e.program_id, user)
    e.verdict, e.judge_note = body.verdict, (e.judge_note + " · overruled by you").strip(" ·")
    db.commit()
    return training.example_dict(e)
