"""Command center API: plan (slash or plain English) and run hub commands."""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from hub.auth import service as auth
from hub.commands import service as cmds
from hub.core.audit import audit
from hub.database.session import session_scope
from hub.orchestration.engine import parse_json_object
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.router import NoModelAvailable

router = APIRouter(prefix="/api/commands", tags=["command center"])


class PlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=4000)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    command: str = Field(min_length=1, max_length=100)
    args: dict[str, Any] = Field(default_factory=dict)


def _client(request: Request) -> httpx.AsyncClient:
    """In-process client that calls the hub's own routes as the current user."""
    token = request.cookies.get(auth.COOKIE)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=request.app), base_url="http://127.0.0.1",
                             cookies={auth.COOKIE: token} if token else None, timeout=120)


@router.get("")
def catalog():
    return [{"command": c.name, "summary": c.summary, "usage": c.slash, "mutating": c.mutating,
             "dangerous": c.dangerous, "secret_fields": list(c.secret_fields),
             "args": c.args.model_json_schema().get("properties", {})} for c in cmds.COMMANDS.values()]


@router.post("/plan")
async def plan(body: PlanRequest, request: Request):
    slash = cmds.parse_slash(body.text)
    if slash is not None:
        return {"reply": None, "actions": [p.as_dict() for p in slash], "via": "slash"}
    async with _client(request) as client:
        ctx = cmds.Ctx(client)
        agents = [a["name"] for a in await ctx.call("GET", "/api/agents")]
        apis = [k["name"] for k in await ctx.call("GET", "/api/api-keys")]
        models = [m["name"] for m in await ctx.call("GET", "/api/models")][:40]
    with session_scope() as db:
        try:
            # Plain-English commands are planned by a local model only: nothing leaves the device.
            route = model_router.resolve(db, allow_cloud=False)
        except NoModelAvailable as exc:
            raise HTTPException(409, f"{exc} Slash commands still work: type /help.") from exc
    system = cmds.PLANNER_PROMPT.format(catalog=cmds.catalog_for_prompt(), agents=", ".join(agents) or "none",
                                        apis=", ".join(apis) or "none", models=", ".join(models) or "none")
    try:
        res = await model_router.chat(route, [ChatMessage("system", system), ChatMessage("user", body.text)],
                                      ChatOptions(temperature=0, json_mode=True, think=False),
                                      purpose="command-center")
        parsed = parse_json_object(res.content)
    except (ProviderError, ValueError) as exc:
        raise HTTPException(502, f"The model could not plan that ({exc}). Try a slash command: /help") from exc
    actions = []
    for a in (parsed.get("actions") or [])[:6]:
        if isinstance(a, dict) and isinstance(a.get("command"), str):
            actions.append(cmds.propose(a["command"], a.get("args") if isinstance(a.get("args"), dict) else {}).as_dict())
    return {"reply": str(parsed.get("reply") or ""), "actions": actions, "via": route.label}


@router.post("/run")
async def run(body: RunRequest, request: Request):
    c = cmds.COMMANDS.get(body.command)
    if c is None:
        raise HTTPException(404, f"unknown command '{body.command}'. Type /help.")
    try:
        args = c.args.model_validate(body.args)
    except ValidationError as exc:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())) from exc
    async with _client(request) as client:
        try:
            result = await c.handler(cmds.Ctx(client), args)
        except cmds.CommandError as exc:
            return {"ok": False, "command": c.name, "message": str(exc)}
    if c.mutating:
        user = getattr(request.state, "user", None)
        audit("system", "command", f"command center: {c.name}", actor=user.username if user else "user",
              details={"command": c.name, "args": args.model_dump(exclude=set(c.secret_fields))})
    return {"ok": True, "command": c.name, **result}
