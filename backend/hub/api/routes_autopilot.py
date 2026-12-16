"""Autopilot API: status, analysis, run now, and manual promote / roll back of trial models."""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from hub.api.routes_auth import require_admin
from hub.autopilot import service as autopilot
from hub.database.session import get_db

router = APIRouter(prefix="/api/autopilot", tags=["autopilot"])


class Decision(BaseModel):
    decision: Literal["promote", "rollback"]


@router.get("")
def overview(db: Session = Depends(get_db)):
    return autopilot.overview(db)


@router.post("/run", dependencies=[Depends(require_admin)])
async def run_now():
    """Run one cycle now, whether or not Autopilot is switched on."""
    return await asyncio.to_thread(autopilot.run_cycle, True)


@router.post("/assignments/{assignment_id}", dependencies=[Depends(require_admin)])
def decide(assignment_id: int, body: Decision):
    try:
        return autopilot.decide_manually(assignment_id, body.decision)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
