"""Labs: create a team from a roster, recruit / fire / rehire members, run missions."""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user
from hub.database.models import Agent, Lab, LabMember, LabMission, User
from hub.database.session import get_db
from hub.labs import service as labs
from hub.recruit.service import Persona

router = APIRouter(prefix="/api/labs", tags=["labs"])


class LabCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    template: str | None = Field(default=None, description="mighty | starter")
    roster_text: str | None = Field(default=None, max_length=100_000,
                                    description='markdown: "## Department" and "1. Title — charter" lines')
    name: str | None = Field(default=None, max_length=100)
    description: str | None = Field(default=None, max_length=4000)
    rules: str | None = Field(default=None, max_length=8000)
    model_name: str | None = Field(default=None, max_length=200)
    provider_id: int | None = None
    concurrency: int = Field(default=3, ge=1, le=16)


class LabUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=4000)
    rules: str | None = Field(default=None, max_length=8000)
    model_name: str | None = Field(default=None, max_length=200)
    provider_id: int | None = None
    concurrency: int | None = Field(default=None, ge=1, le=16)


class Recruit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=150)
    department: str = Field(default="General", max_length=150)
    charter: str = Field(default="", max_length=2000)
    role: Literal["member", "lead", "red_team"] = "member"
    agent_id: int | None = Field(default=None, description="bring an existing agent onto the team")
    persona: Persona | None = Field(default=None, description="custom personality (from the Recruitment room)")
    model_name: str | None = Field(default=None, max_length=200)
    provider_id: int | None = None


class MemberUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, min_length=1, max_length=150)
    department: str | None = Field(default=None, max_length=150)
    charter: str | None = Field(default=None, max_length=2000)
    role: Literal["member", "lead", "red_team"] | None = None


class Fire(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(default="", max_length=1000)
    delete_agent: bool = Field(default=False, description="also delete the agent (otherwise it is disabled and kept)")


class MissionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=200)
    brief: str = Field(min_length=1, max_length=20000)
    mode: Literal["quick", "full", "custom"] = "quick"
    member_ids: list[int] = Field(default_factory=list)


def _lab(db: Session, lab_id: int, user: User | None) -> Lab:
    lab = db.get(Lab, lab_id)
    if lab is None or (user is not None and not user.is_admin and lab.owner_user_id not in (None, user.id)):
        raise HTTPException(404, "lab not found")
    return lab


def _member(lab: Lab, member_id: int) -> LabMember:
    m = next((x for x in lab.members if x.id == member_id), None)
    if m is None:
        raise HTTPException(404, "member not found in this lab")
    return m


def member_dict(db: Session, m: LabMember) -> dict:
    a = db.get(Agent, m.agent_id) if m.agent_id else None
    return {"id": m.id, "number": m.number, "title": m.title, "department": m.department, "charter": m.charter,
            "role": m.role, "status": m.status, "agent_id": m.agent_id, "agent_name": a.name if a else None,
            "avatar": (a.persona or {}).get("avatar") if a and a.persona else "🤖",
            "model_name": a.model_name if a else None, "agent_enabled": a.enabled if a else False,
            "hired_at": m.hired_at.isoformat(), "fired_at": m.fired_at.isoformat() if m.fired_at else None,
            "fire_reason": m.fire_reason}


def lab_dict(db: Session, lab: Lab, full: bool = False) -> dict:
    active = [m for m in lab.members if m.status == "active"]
    d = {"id": lab.id, "name": lab.name, "description": lab.description, "rules": lab.rules,
         "model_name": lab.model_name, "provider_id": lab.provider_id, "concurrency": lab.concurrency,
         "active": len(active), "fired": len(lab.members) - len(active),
         "departments": len({m.department for m in active}),
         "missions": db.scalar(select(func.count()).select_from(LabMission).where(LabMission.lab_id == lab.id)) or 0,
         "created_at": lab.created_at.isoformat()}
    if full:
        d["members"] = [member_dict(db, m) for m in lab.members]
    return d


@router.get("/templates")
def list_templates():
    return [{**{k: v for k, v in t.items() if k != "members"}, "member_count": len(t["members"]),
             "departments": sorted({m["department"] for m in t["members"]}, key=lambda d: [
                 m["department"] for m in t["members"]].index(d))} for t in labs.templates()]


@router.post("/parse-roster")
def parse_roster(body: dict):
    """Preview what a pasted roster would create."""
    members = labs.parse_roster(str(body.get("text", ""))[:100_000])
    return {"members": members, "count": len(members)}


@router.get("")
def list_labs(user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    q = select(Lab).order_by(Lab.id)
    if user is not None and not user.is_admin:
        q = q.where(Lab.owner_user_id.in_((user.id,)))
    return [lab_dict(db, lab) for lab in db.scalars(q)]


@router.post("", status_code=201)
def create_lab(body: LabCreate, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    tpl = next((t for t in labs.templates() if t["id"] == body.template), None) if body.template else None
    if body.template and tpl is None:
        raise HTTPException(404, "unknown template")
    members = tpl["members"] if tpl else labs.parse_roster(body.roster_text or "")
    if not members:
        raise HTTPException(422, 'No members found. Use lines like "1. Chief Architect — system design" '
                                 'under "## Department" headings, or choose a template.')
    name = body.name or (tpl["name"] if tpl else "New lab")
    if db.scalar(select(Lab).where(Lab.name == name)):
        raise HTTPException(409, f"a lab called '{name}' already exists")
    try:
        lab = labs.create_lab(db, name=name, description=body.description or (tpl or {}).get("description", ""),
                              rules=body.rules or (tpl or {}).get("rules", ""), members=members,
                              owner_user_id=user.id if user else None, model_name=body.model_name,
                              provider_id=body.provider_id, concurrency=body.concurrency)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, f"an agent name is already taken ({exc.orig})") from exc
    return lab_dict(db, lab, full=True)


@router.get("/missions/{mission_id}")
def get_mission(mission_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(LabMission, mission_id)
    if m is None:
        raise HTTPException(404, "mission not found")
    _lab(db, m.lab_id, user)
    return labs.mission_dict(m, db, with_artifacts=True)


@router.post("/missions/{mission_id}/cancel")
async def cancel_mission(mission_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(LabMission, mission_id)
    if m is None:
        raise HTTPException(404, "mission not found")
    _lab(db, m.lab_id, user)
    return {"cancelled": await labs.cancel_mission(mission_id)}


@router.delete("/missions/{mission_id}", status_code=204)
def delete_mission(mission_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    m = db.get(LabMission, mission_id)
    if m is None:
        return
    _lab(db, m.lab_id, user)
    if m.status in ("queued", "running"):
        raise HTTPException(409, "cancel the mission first")
    db.delete(m)
    db.commit()


@router.get("/{lab_id}")
def get_lab(lab_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return lab_dict(db, _lab(db, lab_id, user), full=True)


@router.patch("/{lab_id}")
def update_lab(lab_id: int, body: LabUpdate, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    lab = _lab(db, lab_id, user)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(lab, k, v)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "a lab with this name exists") from exc
    return lab_dict(db, lab, full=True)


@router.delete("/{lab_id}", status_code=204)
def delete_lab(lab_id: int, delete_agents: bool = False, user: User | None = Depends(current_user),
               db: Session = Depends(get_db)):
    lab = _lab(db, lab_id, user)
    if any(m.lab_id == lab.id for m in [db.get(LabMission, i) for i in labs._RUNNING] if m):
        raise HTTPException(409, "a mission is running in this lab; cancel it first")
    if delete_agents:
        for m in lab.members:
            a = db.get(Agent, m.agent_id) if m.agent_id else None
            if a is not None:
                db.delete(a)
    db.delete(lab)
    db.commit()


@router.post("/{lab_id}/members", status_code=201)
def recruit(lab_id: int, body: Recruit, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    lab = _lab(db, lab_id, user)
    agent = None
    if body.agent_id is not None:
        agent = db.get(Agent, body.agent_id)
        if agent is None:
            raise HTTPException(404, "agent not found")
        if any(m.agent_id == agent.id and m.status == "active" for m in lab.members):
            raise HTTPException(409, f"{agent.name} is already on this team")
    try:
        m = labs.hire(db, lab, {"title": body.title, "department": body.department, "charter": body.charter,
                                "role": body.role, "model_name": body.model_name, "provider_id": body.provider_id},
                      agent=agent, persona=body.persona)
        db.commit()
    except (IntegrityError, ValueError) as exc:
        db.rollback()
        raise HTTPException(409, f"could not hire: {exc}") from exc
    return member_dict(db, m)


@router.patch("/{lab_id}/members/{member_id}")
def update_member(lab_id: int, member_id: int, body: MemberUpdate, user: User | None = Depends(current_user),
                  db: Session = Depends(get_db)):
    m = _member(_lab(db, lab_id, user), member_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(m, k, v)
    db.commit()
    return member_dict(db, m)


@router.post("/{lab_id}/members/{member_id}/fire")
def fire(lab_id: int, member_id: int, body: Fire, user: User | None = Depends(current_user),
         db: Session = Depends(get_db)):
    lab = _lab(db, lab_id, user)
    m = _member(lab, member_id)
    if m.status == "fired":
        raise HTTPException(409, "already fired")
    labs.fire(db, m, body.reason, body.delete_agent)
    db.commit()
    return member_dict(db, m)


@router.post("/{lab_id}/members/{member_id}/rehire")
def rehire(lab_id: int, member_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    m = _member(_lab(db, lab_id, user), member_id)
    if m.status == "active":
        raise HTTPException(409, "already on the team")
    labs.rehire(db, m)
    db.commit()
    return member_dict(db, m)


@router.get("/{lab_id}/missions")
def list_missions(lab_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _lab(db, lab_id, user)
    return [labs.mission_dict(m) for m in db.scalars(
        select(LabMission).where(LabMission.lab_id == lab_id).order_by(LabMission.id.desc()))]


@router.post("/{lab_id}/missions", status_code=201)
async def create_mission(lab_id: int, body: MissionCreate, user: User | None = Depends(current_user),
                         db: Session = Depends(get_db)):
    lab = _lab(db, lab_id, user)
    team = labs.participants(lab, body.mode, body.member_ids)
    if not team:
        raise HTTPException(422, "no active members selected")
    m = LabMission(lab_id=lab.id, title=body.title, brief=body.brief, mode=body.mode,
                   member_ids=[x.id for x in team], status="queued", stats={})
    db.add(m)
    db.commit()
    labs.start_mission(m.id)
    red = sum(1 for x in team if x.role == "red_team")
    return {**labs.mission_dict(m), "planned_calls": 1 + len(team) * 2 + 1 + red + 1}
