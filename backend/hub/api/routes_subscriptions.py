"""Connect AI agents signed in to your own accounts (Claude Code, Codex, Gemini CLI, Qwen Code,
GitHub Copilot CLI, or a custom agent CLI) and get a personal API for each.

POST /api/subscriptions/{id}/connect does it all in one step:
  checks the CLI is installed and signed in -> adds a personal provider owned by you ->
  runs a real test message -> creates an agent that answers with it -> creates its API (key returned once).
"""
from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user, require_admin
from hub.api.routes_gateway import _new_key
from hub.core.audit import audit
from hub.core.settings_store import get_setting, set_setting
from hub.database.models import Agent, ApiKey, ModelRecord, ModelRoute, Provider, User
from hub.database.session import get_db
from hub.gateway import keys
from hub.providers import agent_setup, discovery
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.registry import build_adapter
from hub.providers.subscription import BUILTIN, KIND, PERSONAL_KINDS, SLUG, TEST_PROMPT, agent_id_of, all_specs
from hub.tools.cli_agents import find_cli

router = APIRouter(prefix="/api/subscriptions", tags=["personal agent connections"])

NOTICE = ("Personal use only: this API runs on your own account. Use it from your own apps and devices; "
          "don't share the key or put it behind a public service.")


class Connect(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(default=None, max_length=100, description="default = the agent's own default")
    fallback_model: str | None = Field(default=None, max_length=200,
                                       description="local model to answer when the agent is busy or at its limit")
    api_name: str | None = Field(default=None, max_length=100)
    test: bool = Field(default=True, description="send a real test message before creating the API")


class CustomAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=SLUG.pattern, description="short name, e.g. cursor")
    label: str = Field(min_length=1, max_length=80)
    binary: str = Field(min_length=1, max_length=300, description="program name on PATH, or an absolute path")
    args: list[str] = Field(default_factory=list, max_length=40,
                            description="arguments; {prompt} = the message (else sent on stdin), {model} = model")
    output: Literal["text", "json"] = "text"
    json_field: str = Field(default="result", max_length=100, pattern=r"^[A-Za-z0-9_.]+$")
    models: list[str] = Field(default_factory=list, max_length=10)
    account: str = Field(default="", max_length=100)


def _provider(db: Session, agent_id: str) -> Provider | None:
    for p in db.scalars(select(Provider).where(Provider.kind.in_(PERSONAL_KINDS))):
        if agent_id_of(p.kind, p.base_url) == agent_id:
            return p
    return None


def _installed(binary: str) -> bool:
    from pathlib import Path
    return find_cli(binary) is not None if "/" not in binary else Path(binary).is_file()


def _status(db: Session, spec, user: User | None) -> dict:
    p = _provider(db, spec.id)
    mine = p is not None and user is not None and p.owner_user_id == user.id
    apis = []
    if mine:
        agent_ids = [a.id for a in db.scalars(select(Agent).where(Agent.provider_id == p.id))]
        route_names = [r.name for r in db.scalars(select(ModelRoute))
                       if any(t.get("provider_id") == p.id for t in r.targets or [])]
        if route_names:
            agent_ids += [a.id for a in db.scalars(select(Agent).where(Agent.model_name.in_(route_names)))]
        if agent_ids:
            apis = [keys.key_dict(k, db) for k in db.scalars(
                select(ApiKey).where(ApiKey.agent_id.in_(agent_ids), ApiKey.owner_user_id == user.id))]
    job = agent_setup.running_job(spec.id)
    return {**spec.as_dict(), "cli": spec.id, "installed": _installed(spec.binary), "connected": p is not None,
            "can_install": spec.id in agent_setup.NPM_PACKAGE and find_cli("npm") is not None,
            "can_login": spec.id in agent_setup.LOGIN, "login_help": agent_setup.LOGIN_HELP.get(spec.id),
            "job": job.as_dict() if job else None,
            "mine": mine, "status": p.status if p else None, "error": p.last_error if p else None,
            "detail": p.version if p else None, "apis": apis, "notice": NOTICE}


@router.get("")
def list_connections(user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return [_status(db, s, user) for s in all_specs().values()]


@router.post("/custom", status_code=201)
def add_custom(body: CustomAgent, _: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    """Add any other agent CLI (admin only: it runs a program on this Mac)."""
    if body.id in BUILTIN:
        raise HTTPException(409, f"'{body.id}' is a built-in agent")
    if body.binary.startswith("-"):
        raise HTTPException(422, "binary must be a program name or path")
    items = [c for c in get_setting("custom_cli_agents", db) or [] if c.get("id") != body.id]
    items.append(body.model_dump())
    set_setting("custom_cli_agents", items, db)
    db.commit()
    audit("security", "custom_agent_added", f"custom agent CLI '{body.label}' added ({body.binary})",
          level="warning", details=body.model_dump())
    return all_specs()[body.id].as_dict()


@router.delete("/custom/{agent_id}", status_code=204)
def remove_custom(agent_id: str, _: User | None = Depends(require_admin), db: Session = Depends(get_db)):
    if _provider(db, agent_id) is not None:
        raise HTTPException(409, "disconnect this agent first")
    set_setting("custom_cli_agents", [c for c in get_setting("custom_cli_agents", db) or []
                                      if c.get("id") != agent_id], db)
    db.commit()


@router.get("/jobs/{job_id}")
def get_job(job_id: str, _: User | None = Depends(require_admin)):
    j = agent_setup.get_job(job_id)
    if j is None:
        raise HTTPException(404, "job not found")
    return j.as_dict()


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, _: User | None = Depends(require_admin)):
    return {"cancelled": agent_setup.cancel(job_id)}


def _start(agent_id: str, action: str, step) -> dict:
    if agent_setup.running_job(agent_id):
        raise HTTPException(409, "Something is already running for this agent; wait for it to finish.")
    from hub.providers.subscription import sandbox_dir
    return agent_setup.start(agent_id, action, step, sandbox_dir(agent_id)).as_dict()


@router.post("/{agent_id}/install", status_code=202)
async def install_agent(agent_id: str, user: User | None = Depends(require_admin)):
    """Install the agent's official app (npm). Admin only: it installs software on this Mac."""
    all_specs().get(agent_id) or _404()
    step = agent_setup.install_step(agent_id)
    if step is None:
        raise HTTPException(409, "This agent has no automatic installer. Install it yourself, then press Test.")
    if find_cli("npm") is None:
        raise HTTPException(409, "npm (Node.js) is not installed. Install Node.js from nodejs.org first.")
    audit("security", "agent_install", f"installing {step.argv[-1]}", level="warning",
          actor=user.username if user else "user")
    return _start(agent_id, "install", step)


@router.post("/{agent_id}/login", status_code=202)
async def login_agent(agent_id: str, user: User | None = Depends(require_admin)):
    """Start the agent's own sign-in. Its vendor's sign-in page opens in your browser."""
    spec = all_specs().get(agent_id) or _404()
    if not _installed(spec.binary):
        raise HTTPException(409, f"Install {spec.label} first.")
    step = agent_setup.LOGIN.get(agent_id)
    if step is None:
        raise HTTPException(409, agent_setup.LOGIN_HELP.get(agent_id)
                            or "This agent can't be signed in from the hub. Sign in with its own app, then press Test.")
    audit("security", "agent_login", f"sign-in started for {spec.label}", actor=user.username if user else "user")
    return _start(agent_id, "login", step)


@router.post("/{agent_id}/test")
async def test_agent(agent_id: str, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Send one short real message through the agent (yours, or not connected yet)."""
    spec = all_specs().get(agent_id) or _404()
    p = _provider(db, agent_id)
    if p is not None and (user is None or p.owner_user_id != user.id):
        raise HTTPException(403, "This agent is connected by another account.")
    return await _probe(spec)


async def _probe(spec) -> dict:
    adapter = build_adapter(Provider(kind=KIND, base_url=f"cli://{spec.id}", name="probe"))
    health = await adapter.health()
    if not health.ok:
        return {"ok": False, "message": f"{health.error} {spec.install_hint if 'not installed' not in (health.error or '') else ''}".strip()}
    try:
        res = await adapter.chat(spec.default_model, [ChatMessage("user", TEST_PROMPT)], ChatOptions())
    except ProviderError as exc:
        return {"ok": False, "message": f"{spec.label} did not answer: {exc}. Is it signed in? {spec.install_hint}"}
    return {"ok": True, "message": f"{spec.label} answered: {res.content[:200]!r}", "detail": health.version}


def _404():
    raise HTTPException(404, "unknown agent. See GET /api/subscriptions for the list.")


@router.post("/{agent_id}/connect", status_code=201)
async def connect(agent_id: str, body: Connect | None = None, user: User | None = Depends(current_user),
                  db: Session = Depends(get_db)):
    body = body or Connect()
    spec = all_specs().get(agent_id) or _404()
    if user is None:
        raise HTTPException(403, "Create your hub account first: a personal agent API is tied to your account.")
    if not _installed(spec.binary):
        raise HTTPException(409, f"{spec.label} isn't available: {spec.install_hint}")
    p = _provider(db, spec.id)
    if p is not None and p.owner_user_id not in (None, user.id):
        raise HTTPException(409, f"{spec.label} is already connected by another account on this hub.")
    model = body.model or spec.default_model
    if model not in spec.models:
        raise HTTPException(422, f"unknown model '{model}'. Choose one of: {', '.join(spec.models)}")
    if body.test and p is None:
        probe = await _probe(spec)
        if not probe["ok"]:
            raise HTTPException(409, probe["message"])
    if p is None:
        p = Provider(name=spec.label, kind=KIND, base_url=f"cli://{spec.id}", is_cloud=True, owner_user_id=user.id)
        db.add(p)
        db.commit()
        audit("provider", "created", f"personal agent connected: {spec.label}", level="warning",
              actor=user.username, details={"owner": user.username, "binary": spec.binary})
    elif p.owner_user_id is None:
        p.owner_user_id = user.id
        db.commit()
    await discovery.refresh_provider(p.id)
    db.expire_all()
    p = db.get(Provider, p.id)
    if p.status != "online":
        raise HTTPException(409, f"{spec.label}: {p.last_error or 'not ready'}")

    agent_model, agent_provider = model, p.id
    if body.fallback_model:
        fb = db.scalar(select(ModelRecord).join(Provider).where(
            ModelRecord.name == body.fallback_model, Provider.is_cloud.is_(False)))
        if fb is None:
            raise HTTPException(422, f"fallback '{body.fallback_model}' is not a local model on this hub")
        route_name = f"{spec.id}-personal"
        r = db.scalar(select(ModelRoute).where(ModelRoute.name == route_name))
        targets = [{"provider_id": p.id, "model": model}, {"provider_id": fb.provider_id, "model": fb.name}]
        if r is None:
            db.add(ModelRoute(name=route_name, strategy="fallback", targets=targets, enabled=True,
                              description=f"{spec.label}, then local {fb.name} when it is busy or at its limit"))
        else:
            r.targets, r.enabled = targets, True
        agent_model, agent_provider = route_name, None

    agent = db.scalar(select(Agent).where(Agent.name == spec.label))
    if agent is None:
        agent = Agent(name=spec.label, role="personal assistant", tools=[], max_steps=1, memory_enabled=True,
                      description=f"Answers with your {spec.label} ({spec.account}) through its official app.",
                      system_prompt="You are a helpful assistant answering through the user's personal "
                                    "Local AI Hub API. Be clear and concise.")
        db.add(agent)
    agent.model_name, agent.provider_id, agent.enabled = agent_model, agent_provider, True
    db.commit()
    k, raw = _new_key(db, user, name=(body.api_name or f"{spec.label} API")[:100], agent_id=agent.id,
                      allow_agents=False, allow_cloud=True, store_history=True, use_mind=False,
                      rate_limit_per_minute=10, description=f"Personal API on your {spec.label}. {NOTICE}")
    return {**_status(db, spec, user), "api": keys.key_dict(k, db), "key": raw}


@router.delete("/{agent_id}", status_code=204)
def disconnect(agent_id: str, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Remove the connection. Its APIs stop answering until it is connected again."""
    p = _provider(db, agent_id)
    if p is None:
        return
    if user is None or (p.owner_user_id != user.id and not user.is_admin):
        raise HTTPException(403, "Only the account that connected this agent can disconnect it.")
    name = p.name
    db.delete(p)
    db.commit()
    audit("provider", "deleted", f"personal agent disconnected: {name}", actor=user.username)
