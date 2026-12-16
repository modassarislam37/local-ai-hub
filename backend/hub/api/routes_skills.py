"""Skills library (Hermes SKILL.md format): browse, view, create, edit, enable/disable."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.settings_store import get_setting, set_setting
from hub.database.session import get_db
from hub.skills import service as skills

router = APIRouter(prefix="/api/skills", tags=["skills"])


class SkillCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=64)
    description: str | None = Field(default=None, max_length=1000)
    content: str = Field(min_length=1, max_length=skills.MAX_SKILL_CHARS)
    category: str | None = Field(default=None, max_length=64)


class SkillEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str | None = Field(default=None, max_length=1000)
    content: str = Field(min_length=1, max_length=skills.MAX_SKILL_CHARS)


class SkillToggle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool


def _disabled(db: Session) -> set[str]:
    return set(get_setting("disabled_skills", db) or [])


@router.get("")
def list_skills(q: str | None = None, db: Session = Depends(get_db)):
    disabled = _disabled(db)
    out = [skills.skill_dict(s, disabled) for s in skills.all_skills()]
    if q:
        ql = q.lower()
        out = [s for s in out if ql in s["name"].lower() or ql in s["description"].lower()
               or ql in s["category"].lower() or any(ql in t.lower() for t in s["tags"])]
    return out


@router.get("/{name}")
def get_skill(name: str, db: Session = Depends(get_db)):
    try:
        return skills.skill_dict(skills.find(name), _disabled(db), with_content=True)
    except skills.SkillError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/{name}/file")
def get_skill_file(name: str, path: str):
    try:
        return skills.read_skill_file(name, path)
    except skills.SkillError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.post("", status_code=201)
def create_skill(body: SkillCreate, db: Session = Depends(get_db)):
    try:
        s = skills.create(body.name, body.content, body.description, body.category)
    except skills.SkillError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit("tool", "skill_created", f"skill '{s.name}' created", details={"category": s.category})
    return skills.skill_dict(s, _disabled(db), with_content=True)


@router.put("/{name}")
def edit_skill(name: str, body: SkillEdit, db: Session = Depends(get_db)):
    try:
        s = skills.edit(name, body.content, body.description)
    except skills.SkillError as exc:
        raise HTTPException(422, str(exc)) from exc
    audit("tool", "skill_edited", f"skill '{s.name}' edited")
    return skills.skill_dict(s, _disabled(db), with_content=True)


@router.patch("/{name}")
def toggle_skill(name: str, body: SkillToggle, db: Session = Depends(get_db)):
    try:
        skills.find(name)
    except skills.SkillError as exc:
        raise HTTPException(404, str(exc)) from exc
    disabled = _disabled(db)
    if body.enabled:
        disabled.discard(name)
    else:
        disabled.add(name)
    set_setting("disabled_skills", sorted(disabled), db)
    db.commit()
    return {"name": name, "enabled": body.enabled}


@router.delete("/{name}", status_code=204)
def delete_skill(name: str):
    try:
        skills.delete(name)
    except skills.SkillError as exc:
        raise HTTPException(409, str(exc)) from exc
    audit("tool", "skill_deleted", f"skill '{name}' deleted", level="warning")
