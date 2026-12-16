from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.agents import service as agents
from hub.api.schemas import AgentCreate, AgentUpdate
from hub.api.serialize import agent_dict, iso
from hub.core.audit import audit
from hub.database.models import Agent, AgentConfigVersion
from hub.database.session import get_db

router = APIRouter(prefix="/api/agents", tags=["agents"])


@router.get("")
def list_agents(db: Session = Depends(get_db)):
    return [agent_dict(db, a) for a in db.scalars(select(Agent).order_by(Agent.id))]


@router.post("", status_code=201)
def create_agent(body: AgentCreate, db: Session = Depends(get_db)):
    try:
        a = agents.create_agent(db, body.model_dump())
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "an agent with this name already exists") from exc
    return agent_dict(db, a)


@router.get("/{agent_id}")
def get_agent(agent_id: int, db: Session = Depends(get_db)):
    return agent_dict(db, _get(db, agent_id))


@router.patch("/{agent_id}")
def update_agent(agent_id: int, body: AgentUpdate, db: Session = Depends(get_db)):
    a = _get(db, agent_id)
    try:
        agents.update_agent(db, a, body.model_dump(exclude_unset=True))
        db.commit()
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "an agent with this name already exists") from exc
    return agent_dict(db, a)


@router.delete("/{agent_id}", status_code=204)
def delete_agent(agent_id: int, db: Session = Depends(get_db)):
    a = _get(db, agent_id)
    db.delete(a)
    db.commit()
    audit("agent", "deleted", f"agent '{a.name}' deleted", agent_id=agent_id)


@router.get("/{agent_id}/versions")
def versions(agent_id: int, db: Session = Depends(get_db)):
    _get(db, agent_id)
    rows = db.scalars(select(AgentConfigVersion).where(AgentConfigVersion.agent_id == agent_id)
                      .order_by(AgentConfigVersion.version.desc()))
    return [{"version": r.version, "config": r.config, "created_at": iso(r.created_at)} for r in rows]


def _get(db: Session, agent_id: int) -> Agent:
    a = db.get(Agent, agent_id)
    if a is None:
        raise HTTPException(404, "agent not found")
    return a
