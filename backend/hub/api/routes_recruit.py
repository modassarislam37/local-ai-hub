"""Recruitment room: templates, live interview, hire and retrain agents with custom personalities."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.agents import service as agents
from hub.api.routes_auth import current_user
from hub.api.routes_gateway import _new_key
from hub.api.serialize import agent_dict
from hub.core.audit import audit
from hub.database.models import Agent, ModelRecord, Provider, User
from hub.database.session import get_db
from hub.gateway import keys
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.router import NoModelAvailable
from hub.recruit.service import TEMPLATES, TRAIT_LABELS, Persona, compile_prompt, temperature_for

router = APIRouter(prefix="/api/recruit", tags=["recruitment room"])


class Brain(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_name: str | None = Field(default=None, max_length=200, description="empty = the hub's default model")
    provider_id: int | None = None


class InterviewBody(Brain):
    persona: Persona
    messages: list[dict[str, str]] = Field(min_length=1, max_length=40)


class HireBody(Brain):
    persona: Persona
    tools: list[str] = Field(default_factory=list)
    memory_enabled: bool = True
    create_api: bool = False
    api_use_mind: bool = False


@router.get("/templates")
def templates():
    return {"templates": TEMPLATES, "traits": [{"id": k, "low": lo, "high": hi} for k, (lo, hi) in TRAIT_LABELS.items()]}


@router.post("/preview")
def preview(persona: Persona):
    return {"system_prompt": compile_prompt(persona), "temperature": temperature_for(persona)}


@router.post("/interview")
async def interview(body: InterviewBody, request: Request, db: Session = Depends(get_db)):
    """Talk to the candidate before hiring. Nothing is saved."""
    msgs = [ChatMessage(m["role"], str(m.get("content", ""))[:8000]) for m in body.messages
            if m.get("role") in ("user", "assistant")]
    if not msgs or msgs[-1].role != "user":
        raise HTTPException(422, "the last message must be from the user")
    try:
        route = model_router.resolve(db, provider_id=body.provider_id, model=body.model_name)
        user = getattr(request.state, "user", None)
        route = model_router.restrict_personal(db, route, user.id if user else None)
    except NoModelAvailable as exc:
        raise HTTPException(409, str(exc)) from exc
    try:
        res = await model_router.chat(route, [ChatMessage("system", compile_prompt(body.persona)), *msgs],
                                      ChatOptions(temperature=temperature_for(body.persona)),
                                      purpose="recruit-interview")
    except ProviderError as exc:
        raise HTTPException(502, f"The candidate's model failed: {exc}") from exc
    return {"reply": res.content, "model": route.label}


def _check_model(db: Session, body: Brain) -> None:
    if body.model_name and not body.provider_id:
        if db.query(ModelRecord).join(Provider).filter(ModelRecord.name == body.model_name).first() is None:
            from hub.database.models import ModelRoute
            if db.query(ModelRoute).filter(ModelRoute.name == body.model_name).first() is None:
                raise HTTPException(422, f"model '{body.model_name}' is not available")


def _fields(body: HireBody) -> dict:
    p = body.persona
    return {"name": p.name, "role": p.role[:200], "description": (p.tagline or p.role)[:2000],
            "system_prompt": compile_prompt(p)[:20000], "temperature": temperature_for(p),
            "model_name": body.model_name or None, "provider_id": body.provider_id,
            "memory_enabled": body.memory_enabled}


@router.post("/hire", status_code=201)
def hire(body: HireBody, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _check_model(db, body)
    try:
        a = agents.create_agent(db, {**_fields(body), "tools": body.tools})
        a.persona = body.persona.model_dump()
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, f"you already have an agent called '{body.persona.name}'") from exc
    audit("agent", "hired", f"agent '{a.name}' hired in the recruitment room", agent_id=a.id,
          actor=user.username if user else "user")
    out = {"agent": agent_dict(db, a)}
    if body.create_api:
        cloud = bool(body.model_name) and db.query(ModelRecord).join(Provider).filter(
            ModelRecord.name == body.model_name, Provider.is_cloud.is_(True)).first() is not None
        k, raw = _new_key(db, user, name=f"{a.name} API", agent_id=a.id, allow_agents=False,
                          description=f"Answers as {a.name}. Data is private to this API.",
                          store_history=True, use_mind=body.api_use_mind, allow_cloud=cloud)
        out.update(api=keys.key_dict(k, db), key=raw)
    return out


@router.put("/agents/{agent_id}")
def retrain(agent_id: int, body: HireBody, db: Session = Depends(get_db)):
    """Update a hired agent's personality (and brain/tools). Its APIs keep working with the new personality."""
    a = db.get(Agent, agent_id)
    if a is None:
        raise HTTPException(404, "agent not found")
    _check_model(db, body)
    try:
        agents.update_agent(db, a, {**_fields(body), "tools": body.tools})
        a.persona = body.persona.model_dump()
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, f"another agent is called '{body.persona.name}'") from exc
    audit("agent", "retrained", f"agent '{a.name}' personality updated", agent_id=a.id)
    return {"agent": agent_dict(db, a)}
