"""OpenAI-compatible API gateway (/v1) and API key management (/api/api-keys).

Lets any OpenAI-compatible client (OpenAI SDKs, LangChain, Continue, Open WebUI, curl ...)
use the hub's local models:

    base_url = "http://127.0.0.1:8765/v1", api_key = "lah_..."

``model`` is either a local model name (e.g. ``qwen2.5:7b``) or ``agent:<Agent Name>`` to
answer with that agent's instructions and long-term memory. The gateway is chat-only:
agents never run tools through it (tools only run inside governed Tasks).
"""
from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user
from hub.api.serialize import conversation_dict

from hub.core.audit import audit
from hub.core.settings_store import get_setting
from hub.core.timeutil import utcnow
from hub.database import usage
from hub.gateway import budget
from hub.database.models import (
    Agent,
    ApiKey,
    Conversation,
    MemoryRecord,
    Message,
    ModelRecord,
    ModelRoute,
    Provider,
    User,
)
from hub.database.session import get_db, session_scope
from hub.gateway import keys
from hub.memory import service as memory
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.router import NoModelAvailable

AGENT_PREFIX = "agent:"


class GatewayError(Exception):
    def __init__(self, status: int, message: str, type_: str = "invalid_request_error",
                 code: str | None = None) -> None:
        self.status, self.message, self.type, self.code = status, message, type_, code


def install(app: FastAPI) -> None:
    @app.exception_handler(GatewayError)
    async def _handle(request: Request, exc: GatewayError):
        if request.url.path.startswith("/v1/messages"):  # Anthropic error shape
            return JSONResponse({"type": "error", "error": {"type": exc.type, "message": exc.message}},
                                status_code=exc.status)
        return JSONResponse({"error": {"message": exc.message, "type": exc.type, "code": exc.code}},
                            status_code=exc.status)

    app.include_router(v1)
    app.include_router(manage)


# =========================================================================== key management
manage = APIRouter(prefix="/api/api-keys", tags=["api keys"])


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    agent_id: int | None = None
    allowed_models: list[str] = Field(default_factory=list, max_length=200)
    allow_agents: bool = True
    allow_cloud: bool = False
    store_history: bool = True
    use_mind: bool = False
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=100000)
    daily_token_limit: int | None = Field(default=None, ge=1, le=1_000_000_000)


class KeyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    agent_id: int | None = None
    allowed_models: list[str] | None = None
    allow_agents: bool | None = None
    allow_cloud: bool | None = None
    store_history: bool | None = None
    use_mind: bool | None = None
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=100000)
    daily_token_limit: int | None = Field(default=None, ge=1, le=1_000_000_000)
    enabled: bool | None = None


class ConnectAgent(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, max_length=100)
    store_history: bool = True
    use_mind: bool = False
    allow_cloud: bool = False


class ApiMemoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=20000)
    title: str = Field(default="", max_length=300)
    kind: str = Field(default="knowledge", pattern="^(knowledge|preference|agent)$")
    importance: int = Field(default=2, ge=1, le=5)


def _visible(user: User | None):
    """Accounts see their own APIs; admins (and setup mode) see all."""
    q = select(ApiKey)
    if user is not None and not user.is_admin:
        q = q.where(ApiKey.owner_user_id == user.id)
    return q


def _owned(db: Session, key_id: int, user: User | None) -> ApiKey:
    k = db.get(ApiKey, key_id)
    if k is None or (user is not None and not user.is_admin and k.owner_user_id != user.id):
        raise HTTPException(404, "API not found")
    return k


def _new_key(db: Session, user: User | None, **fields: Any) -> tuple[ApiKey, str]:
    if fields.get("agent_id") is not None and db.get(Agent, fields["agent_id"]) is None:
        raise HTTPException(404, "agent not found")
    raw = keys.generate()
    k = ApiKey(prefix=raw[:12], key_hash=keys.hash_key(raw), owner_user_id=user.id if user else None, **fields)
    db.add(k)
    db.commit()
    audit("security", "api_key_created", f"API '{k.name}' ({k.prefix}…) created", level="warning",
          actor=user.username if user else "user",
          details={"agent_id": k.agent_id, "allowed_models": k.allowed_models or "all",
                   "allow_agents": k.allow_agents, "allow_cloud": k.allow_cloud, "use_mind": k.use_mind})
    return k, raw


@manage.get("")
def list_keys(user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return [keys.key_dict(k, db) for k in db.scalars(_visible(user).order_by(ApiKey.id.desc()))]


@manage.post("", status_code=201)
def create_key(body: KeyCreate, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    k, raw = _new_key(db, user, **body.model_dump())
    # The full key is returned exactly once; only its hash is stored.
    return {**keys.key_dict(k, db), "key": raw}


@manage.post("/connect-agent/{agent_id}", status_code=201)
def connect_agent(agent_id: int, body: ConnectAgent | None = None, user: User | None = Depends(current_user),
                  db: Session = Depends(get_db)):
    """One click: create an API that is answered by this agent, with its own isolated data."""
    body = body or ConnectAgent()
    agent = db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(404, "agent not found")
    n = db.scalar(select(func.count()).select_from(ApiKey).where(ApiKey.agent_id == agent_id)) or 0
    name = body.name or (f"{agent.name} API" + (f" {n + 1}" if n else ""))
    k, raw = _new_key(db, user, name=name[:100], agent_id=agent_id, allow_agents=False,
                      description=f"Answers as agent '{agent.name}'. Data is private to this API.",
                      store_history=body.store_history, use_mind=body.use_mind, allow_cloud=body.allow_cloud)
    return {**keys.key_dict(k, db), "key": raw}


@manage.patch("/{key_id}")
def update_key(key_id: int, body: KeyUpdate, user: User | None = Depends(current_user),
               db: Session = Depends(get_db)):
    k = _owned(db, key_id, user)
    changes = body.model_dump(exclude_unset=True)
    if changes.get("agent_id") is not None and db.get(Agent, changes["agent_id"]) is None:
        raise HTTPException(404, "agent not found")
    for f, v in changes.items():
        setattr(k, f, v)
    db.commit()
    audit("security", "api_key_updated", f"API '{k.name}' ({k.prefix}…) updated", details=changes)
    return keys.key_dict(k, db)


@manage.get("/{key_id}/usage")
def key_usage(key_id: int, days: int = 30, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Tokens and requests per day for this API, with its daily budget."""
    k = _owned(db, key_id, user)
    return {"daily_token_limit": k.daily_token_limit, "tokens_today": budget.used_today(db, k.id),
            "days": budget.history(db, k.id, max(1, min(days, 365)))}


@manage.delete("/{key_id}", status_code=204)
def revoke_key(key_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    """Revoke an API. Its isolated conversations and memories are deleted with it (merge them into
    the Local Mind first if you want to keep them)."""
    k = _owned(db, key_id, user)
    db.delete(k)
    db.commit()
    audit("security", "api_key_revoked", f"API '{k.name}' ({k.prefix}…) revoked and its data deleted",
          level="warning")


@manage.get("/{key_id}/conversations")
def api_conversations(key_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _owned(db, key_id, user)
    convs = db.scalars(select(Conversation).where(Conversation.api_key_id == key_id)
                       .order_by(Conversation.updated_at.desc()).limit(200))
    return [conversation_dict(c) for c in convs]


@manage.get("/{key_id}/conversations/{conv_id}")
def api_conversation(key_id: int, conv_id: int, user: User | None = Depends(current_user),
                     db: Session = Depends(get_db)):
    _owned(db, key_id, user)
    c = db.get(Conversation, conv_id)
    if c is None or c.api_key_id != key_id:
        raise HTTPException(404, "conversation not found")
    return conversation_dict(c, with_messages=True)


@manage.delete("/{key_id}/conversations", status_code=204)
def api_clear_history(key_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    k = _owned(db, key_id, user)
    for c in db.scalars(select(Conversation).where(Conversation.api_key_id == key_id)):
        db.delete(c)
    db.commit()
    audit("memory", "api_history_cleared", f"history of API '{k.name}' cleared")


@manage.get("/{key_id}/memory")
def api_memory(key_id: int, q: str | None = None, user: User | None = Depends(current_user),
               db: Session = Depends(get_db)):
    _owned(db, key_id, user)
    if q:
        return [memory.record_to_dict(h.record) | {"score": round(h.score, 3)}
                for h in memory.search(db, q, api_key_id=key_id, all_scopes=True, limit=100)]
    recs = db.scalars(select(MemoryRecord).where(MemoryRecord.api_key_id == key_id)
                      .order_by(MemoryRecord.id.desc()).limit(500))
    return [memory.record_to_dict(r) for r in recs]


@manage.post("/{key_id}/memory", status_code=201)
def api_add_memory(key_id: int, body: ApiMemoryCreate, user: User | None = Depends(current_user),
                   db: Session = Depends(get_db)):
    k = _owned(db, key_id, user)
    rec = memory.add_memory(db, **body.model_dump(), source="user", api_key_id=k.id)
    db.commit()
    return memory.record_to_dict(rec)


# =========================================================================== /v1 gateway
v1 = APIRouter(prefix="/v1", tags=["openai-compatible gateway"])

SESSION_HISTORY_WINDOW = 30
DEFAULT_SESSION = "default"


class AuthedKey(BaseModel):
    id: int
    name: str
    allowed_models: list[str]
    allow_agents: bool
    allow_cloud: bool
    agent_id: int | None = None
    store_history: bool = True
    use_mind: bool = False
    owner_user_id: int | None = None


def require_key(request: Request) -> AuthedKey:
    if not get_setting("api_gateway_enabled"):
        raise GatewayError(503, "The API gateway is disabled in Local AI Hub settings.", "service_unavailable")
    auth = request.headers.get("authorization", "")
    raw = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-api-key", "")
    if not raw:
        raise GatewayError(401, "Missing API key. Send 'Authorization: Bearer lah_…'. "
                                "Create keys in Local AI Hub → My APIs.", "authentication_error",
                           "missing_api_key")
    with session_scope() as db:
        k = keys.lookup(db, raw)
        key_id = k.id if k is not None and k.enabled else None
    if key_id is None:
        audit("security", "api_auth_failed", "rejected request with an invalid or disabled API key",
              level="warning", details={"path": request.url.path})
        raise GatewayError(401, "Invalid or disabled API key.", "authentication_error", "invalid_api_key")
    with session_scope() as db:
        k = db.get(ApiKey, key_id)
        if not keys.limiter.allow(k.id, k.rate_limit_per_minute):
            raise GatewayError(429, f"Rate limit of {k.rate_limit_per_minute} requests/minute exceeded.",
                               "rate_limit_error", "rate_limit_exceeded")
        refusal = budget.over_budget(db, k)
        if refusal:
            raise GatewayError(429, refusal, "rate_limit_error", "daily_budget_exceeded")
        k.request_count += 1
        k.last_used_at = utcnow()
        return AuthedKey(id=k.id, name=k.name, allowed_models=list(k.allowed_models or []),
                         allow_agents=k.allow_agents, allow_cloud=k.allow_cloud, agent_id=k.agent_id,
                         store_history=k.store_history, use_mind=k.use_mind, owner_user_id=k.owner_user_id)


def _model_allowed(key: AuthedKey, model_id: str) -> bool:
    if key.agent_id is not None:
        return True  # an agent API always answers with its agent; "model" is ignored
    if model_id.startswith(AGENT_PREFIX):
        return key.allow_agents
    return not key.allowed_models or model_id in key.allowed_models


@v1.get("/models")
def list_models(key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    if key.agent_id is not None:
        a = db.get(Agent, key.agent_id)
        if a is None:
            return {"object": "list", "data": []}
        return {"object": "list", "data": [{"id": f"{AGENT_PREFIX}{a.name}", "object": "model",
                                            "created": int(a.created_at.timestamp()),
                                            "owned_by": "local-ai-hub-agent", "description": a.description}]}
    data: list[dict[str, Any]] = []
    seen = set()
    q = select(ModelRecord).join(Provider).where(
        ModelRecord.available.is_(True), Provider.enabled.is_(True), Provider.status == "online")
    if not key.allow_cloud:
        q = q.where(Provider.is_cloud.is_(False))
    q = q.where(Provider.kind.not_in(model_router.SUBSCRIPTION_KINDS)
                | (Provider.owner_user_id == key.owner_user_id if key.owner_user_id else false()))
    if _model_allowed(key, "auto"):
        seen.add("auto")
        data.append({"id": "auto", "object": "model", "created": 0, "owned_by": "local-ai-hub-smart-router",
                     "description": "Chooses a model per request from measured success rate and speed; "
                                    "private requests stay on this device."})
    for r in db.scalars(select(ModelRoute).where(ModelRoute.enabled.is_(True)).order_by(ModelRoute.id)):
        if _model_allowed(key, r.name):
            seen.add(r.name)
            data.append({"id": r.name, "object": "model", "created": int(r.created_at.timestamp()),
                         "owned_by": "local-ai-hub-route", "description": r.description,
                         "strategy": r.strategy, "targets": [t["model"] for t in r.targets]})
    for m in db.scalars(q):
        if m.name in seen or not _model_allowed(key, m.name):
            continue
        seen.add(m.name)
        data.append({"id": m.name, "object": "model", "created": int(m.last_seen_at.timestamp()),
                     "owned_by": m.provider.name, "context_length": m.context_length,
                     "cloud": m.provider.is_cloud})
    if key.allow_agents:
        for a in db.scalars(select(Agent).where(Agent.enabled.is_(True)).order_by(Agent.id)):
            data.append({"id": f"{AGENT_PREFIX}{a.name}", "object": "model",
                         "created": int(a.created_at.timestamp()), "owned_by": "local-ai-hub-agent",
                         "description": a.description})
    return {"object": "list", "data": data}


class ChatCompletionRequest(BaseModel):
    # OpenAI clients send many optional fields; unknown ones are accepted and ignored.
    model_config = ConfigDict(extra="allow")
    model: str = Field(default="default", min_length=1, max_length=300)
    messages: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    max_completion_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    response_format: dict[str, Any] | None = None
    # Ollama-style switch, or OpenAI-style reasoning_effort ("none"/"minimal" = off).
    think: bool | None = None
    reasoning_effort: str | None = None
    # OpenAI's end-user id. The hub uses it as the conversation session id for this API.
    user: str | None = Field(default=None, max_length=200)


def _text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for p in content:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(str(p.get("text", "")))
            elif isinstance(p, dict):
                raise GatewayError(400, f"content part type '{p.get('type')}' is not supported "
                                        "(text only)", code="unsupported_content")
        return "\n".join(parts)
    raise GatewayError(400, "message content must be a string or a list of text parts")


def _to_messages(raw: list[dict[str, Any]]) -> list[ChatMessage]:
    out = []
    for m in raw:
        role = m.get("role")
        if role == "developer":
            role = "system"
        if role not in ("system", "user", "assistant"):
            raise GatewayError(400, f"unsupported message role '{role}' (tool calling is not "
                                    "supported by the gateway)", code="unsupported_role")
        out.append(ChatMessage(role, _text(m.get("content"))))
    return out


def _session_id(request: Request, explicit: str | None) -> str | None:
    sid = explicit or request.headers.get("x-session-id")
    if sid is None:
        return None
    sid = sid.strip()[:200]
    return sid or None


@dataclass
class Prepared:
    route: Any
    messages: list[ChatMessage]
    agent_id: int | None
    temperature: float | None
    max_tokens: int | None
    user_text: str = ""
    session: str | None = None
    persist: bool = False


def _session_conversation(db: Session, key: AuthedKey, session: str, create: bool) -> Conversation | None:
    c = db.scalar(select(Conversation).where(Conversation.api_key_id == key.id,
                                             Conversation.session_key == session))
    if c is None and create:
        c = Conversation(title=f"{key.name} · {session}"[:200], api_key_id=key.id, session_key=session,
                         agent_id=key.agent_id)
        db.add(c)
        db.flush()
    return c


def _prepare(key: AuthedKey, model: str, messages: list[ChatMessage], temperature: float | None,
             max_tokens: int | None, session: str | None = None) -> Prepared:
    if model == "default" and key.agent_id is None and key.allowed_models:
        model = key.allowed_models[0]
    if model != "default" and not _model_allowed(key, model):
        raise GatewayError(403, f"This API key is not allowed to use model '{model}'.",
                           "permission_error", "model_not_allowed")
    agent_id = None
    last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
    with session_scope() as db:
        agent = None
        if key.agent_id is not None:
            agent = db.get(Agent, key.agent_id)
            if agent is None or not agent.enabled:
                raise GatewayError(503, "The agent behind this API was deleted or is disabled.",
                                   "service_unavailable", "agent_unavailable")
            agent_id = agent.id
        elif model.startswith(AGENT_PREFIX):
            name = model[len(AGENT_PREFIX):]
            agent = db.scalar(select(Agent).where(Agent.name == name))
            if agent is None or not agent.enabled:
                raise GatewayError(404, f"Agent '{name}' not found or disabled.", "not_found_error",
                                   "model_not_found")
            agent_id = agent.id
        try:
            route = (model_router.resolve(db, agent=agent, allow_cloud=key.allow_cloud, hint=last_user) if agent
                     else model_router.resolve(db, model=None if model == "default" else model,
                                               allow_cloud=key.allow_cloud, hint=last_user))
        except NoModelAvailable as exc:
            hint = "" if key.allow_cloud else " This key cannot use cloud models (enable 'Allow cloud' on the key)."
            raise GatewayError(404, f"{exc}.{hint}", "not_found_error", "model_not_found") from exc
        try:
            route = model_router.restrict_personal(db, route, key.owner_user_id)
        except NoModelAvailable as exc:
            raise GatewayError(403, f"{exc}.", "permission_error", "personal_subscription") from exc
        # Stateless clients (no assistant turns sent) get this session's stored history.
        if session and key.store_history and not any(m.role == "assistant" for m in messages):
            conv = _session_conversation(db, key, session, create=False)
            if conv is not None:
                past = [ChatMessage(m.role, m.content) for m in
                        memory.conversation_window(conv, SESSION_HISTORY_WINDOW)]
                head = [m for m in messages if m.role == "system"]
                messages = [*head, *past, *[m for m in messages if m.role != "system"]]
        if agent is not None:
            system, _ = memory.build_system_prompt(db, agent, last_user,
                                                   top_k=int(get_setting("chat_memory_top_k", db)),
                                                   api_key_id=key.id, include_mind=key.use_mind)
            messages = [ChatMessage("system", system), *messages]
            temperature = temperature if temperature is not None else agent.temperature
            max_tokens = max_tokens or agent.max_tokens
    return Prepared(route, messages, agent_id, temperature, max_tokens, user_text=last_user,
                    session=session or DEFAULT_SESSION, persist=key.store_history and bool(last_user))


def _persist(key: AuthedKey, prep: Prepared, reply: str, model_label: str, status: str = "complete") -> None:
    """Store the exchange in this API's own, isolated conversation for the session."""
    if not prep.persist:
        return
    with session_scope() as db:
        c = _session_conversation(db, key, prep.session or DEFAULT_SESSION, create=True)
        db.add(Message(conversation_id=c.id, role="user", content=prep.user_text))
        m = Message(conversation_id=c.id, role="assistant", content=reply, model_name=model_label, status=status,
                    meta={"api_key_id": key.id})
        db.add(m)
        db.flush()
        c.updated_at = m.created_at
        usage.record_exchange(db, c, model_label, messages_added=2, prompt_text=prep.user_text, reply_text=reply)


def _think(explicit: bool | None, effort: str | None) -> bool:
    if explicit is not None:
        return explicit
    if effort is not None:
        return effort not in ("none", "minimal")
    return bool(get_setting("model_thinking"))


@v1.post("/chat/completions")
async def chat_completions(body: ChatCompletionRequest, request: Request,
                           key: AuthedKey = Depends(require_key)):
    prep = _prepare(key, body.model, _to_messages(body.messages), body.temperature,
                    body.max_completion_tokens or body.max_tokens, _session_id(request, body.user))
    route, messages, agent_id = prep.route, prep.messages, prep.agent_id
    options = ChatOptions(temperature=prep.temperature, max_tokens=prep.max_tokens,
                          think=_think(body.think, body.reasoning_effort),
                          json_mode=(body.response_format or {}).get("type") in ("json_object", "json_schema"))
    completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
    created = int(time.time())
    purpose = f"api:{key.name}"

    if not body.stream:
        try:
            res = await model_router.chat(route, messages, options, agent_id=agent_id, purpose=purpose)
        except ProviderError as exc:
            raise GatewayError(502, f"Model error: {exc}", "api_error", "provider_error") from exc
        _record_usage(key.id, res.prompt_tokens, res.completion_tokens, prompt_text=_prompt_text(prep),
                  reply_text=res.content)
        _persist(key, prep, res.content, route.label)
        usage = {"prompt_tokens": res.prompt_tokens or 0, "completion_tokens": res.completion_tokens or 0,
                 "total_tokens": (res.prompt_tokens or 0) + (res.completion_tokens or 0)}
        served = res.raw.get("served_by") or {}
        return {"id": completion_id, "object": "chat.completion", "created": created, "model": body.model,
                "choices": [{"index": 0, "message": {"role": "assistant", "content": res.content},
                             "finish_reason": "stop"}],
                "usage": usage,
                "system_fingerprint": f"local-ai-hub:{served.get('provider')}/{served.get('model')}"}

    def chunk(delta: dict, finish: str | None = None) -> str:
        return "data: " + json.dumps({"id": completion_id, "object": "chat.completion.chunk",
                                      "created": created, "model": body.model,
                                      "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}) + "\n\n"

    async def events():
        yield chunk({"role": "assistant", "content": ""})
        parts: list[str] = []
        try:
            async for piece in model_router.stream(route, messages, options, agent_id=agent_id, purpose=purpose):
                parts.append(piece)
                yield chunk({"content": piece})
                if await request.is_disconnected():
                    _persist(key, prep, "".join(parts), route.label, "partial")
                    _record_stream(key, prep, parts)
                    return
        except ProviderError as exc:
            yield "data: " + json.dumps({"error": {"message": f"Model error: {exc}",
                                                   "type": "api_error"}}) + "\n\n"
            yield "data: [DONE]\n\n"
            return
        _persist(key, prep, "".join(parts), route.label)
        _record_stream(key, prep, parts)
        yield chunk({}, "stop")
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# --------------------------------------------------------------------------- simple endpoint
class RespondRequest(BaseModel):
    """The simplest way to use an API from anywhere: send text, get text back."""
    model_config = ConfigDict(extra="forbid")
    input: str = Field(min_length=1, max_length=200_000)
    session_id: str | None = Field(default=None, max_length=200)
    model: str = Field(default="default", max_length=300)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=1_000_000)


@v1.post("/respond")
async def respond(body: RespondRequest, request: Request, key: AuthedKey = Depends(require_key)):
    """POST {"input": "...", "session_id": "optional"} → {"output": "..."}.

    With a session_id the API remembers the conversation (its own isolated history)."""
    session = _session_id(request, body.session_id)
    prep = _prepare(key, body.model, [ChatMessage("user", body.input)], body.temperature, body.max_tokens, session)
    options = ChatOptions(temperature=prep.temperature, max_tokens=prep.max_tokens, think=_think(None, None))
    try:
        res = await model_router.chat(prep.route, prep.messages, options, agent_id=prep.agent_id,
                                      purpose=f"api:{key.name}")
    except ProviderError as exc:
        raise GatewayError(502, f"Model error: {exc}", "api_error", "provider_error") from exc
    _record_usage(key.id, res.prompt_tokens, res.completion_tokens, prompt_text=_prompt_text(prep),
                  reply_text=res.content)
    _persist(key, prep, res.content, prep.route.label)
    return {"id": f"resp_{uuid.uuid4().hex[:24]}", "output": res.content, "session_id": prep.session,
            "api": key.name, "model": prep.route.label,
            "usage": {"input_tokens": res.prompt_tokens or 0, "output_tokens": res.completion_tokens or 0}}


# --------------------------------------------------------------------------- per-API data
class V1MemoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=20000)
    title: str = Field(default="", max_length=300)
    kind: str = Field(default="knowledge", pattern="^(knowledge|preference)$")
    importance: int = Field(default=2, ge=1, le=5)


@v1.get("/memory")
def v1_memory(q: str | None = None, limit: int = 50, key: AuthedKey = Depends(require_key),
              db: Session = Depends(get_db)):
    """This API's own memories. Other APIs' data is never returned."""
    limit = max(1, min(limit, 200))
    if q:
        recs = [h.record for h in memory.search(db, q, api_key_id=key.id, all_scopes=True, limit=limit)]
    else:
        recs = list(db.scalars(select(MemoryRecord).where(MemoryRecord.api_key_id == key.id)
                               .order_by(MemoryRecord.id.desc()).limit(limit)))
    return {"object": "list", "data": [_v1_mem(r) for r in recs]}


@v1.post("/memory", status_code=201)
def v1_add_memory(body: V1MemoryCreate, key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    rec = memory.add_memory(db, **body.model_dump(), source="api", api_key_id=key.id)
    db.commit()
    return _v1_mem(rec)


@v1.delete("/memory/{memory_id}", status_code=204)
def v1_delete_memory(memory_id: int, key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    rec = db.get(MemoryRecord, memory_id)
    if rec is None or rec.api_key_id != key.id:
        raise GatewayError(404, "memory not found", "not_found_error")
    db.delete(rec)
    db.commit()


def _v1_mem(r: MemoryRecord) -> dict:
    return {"id": r.id, "kind": r.kind, "title": r.title, "content": r.content, "importance": r.importance,
            "created_at": r.created_at.isoformat()}


@v1.get("/sessions")
def v1_sessions(key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    convs = db.scalars(select(Conversation).where(Conversation.api_key_id == key.id)
                       .order_by(Conversation.updated_at.desc()).limit(500))
    return {"object": "list", "data": [{"session_id": c.session_key, "messages": len(c.messages),
                                        "updated_at": c.updated_at.isoformat()} for c in convs]}


@v1.get("/sessions/{session_id}")
def v1_session(session_id: str, key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    c = _session_conversation(db, key, session_id, create=False)
    if c is None:
        raise GatewayError(404, "session not found", "not_found_error")
    return {"session_id": session_id, "messages": [
        {"role": m.role, "content": m.content, "created_at": m.created_at.isoformat()} for m in c.messages]}


@v1.delete("/sessions/{session_id}", status_code=204)
def v1_delete_session(session_id: str, key: AuthedKey = Depends(require_key), db: Session = Depends(get_db)):
    c = _session_conversation(db, key, session_id, create=False)
    if c is None:
        raise GatewayError(404, "session not found", "not_found_error")
    db.delete(c)
    db.commit()


# --------------------------------------------------------------------------- Anthropic format
class MessagesRequest(BaseModel):
    """Anthropic Messages API request (text content only)."""
    model_config = ConfigDict(extra="allow")
    model: str = Field(min_length=1, max_length=300)
    max_tokens: int = Field(ge=1, le=1_000_000)
    messages: list[dict[str, Any]] = Field(min_length=1, max_length=1000)
    system: str | list[dict[str, Any]] | None = None
    stream: bool = False
    temperature: float | None = Field(default=None, ge=0, le=2)
    thinking: dict[str, Any] | None = None
    metadata: dict[str, Any] | None = None


def _anthropic_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for b in content:
            if isinstance(b, dict) and b.get("type") == "text":
                out.append(str(b.get("text", "")))
            elif isinstance(b, dict) and b.get("type") in ("thinking", "redacted_thinking"):
                continue
            else:
                raise GatewayError(400, f"content block type '{(b or {}).get('type')}' is not supported "
                                        "(text only; tool use is not available through the gateway)",
                                   "invalid_request_error")
        return "\n".join(out)
    raise GatewayError(400, "content must be a string or a list of text blocks", "invalid_request_error")


@v1.post("/messages")
async def anthropic_messages(body: MessagesRequest, request: Request, key: AuthedKey = Depends(require_key)):
    msgs: list[ChatMessage] = []
    if body.system:
        msgs.append(ChatMessage("system", _anthropic_text(body.system)))
    for m in body.messages:
        if m.get("role") not in ("user", "assistant"):
            raise GatewayError(400, f"unsupported role '{m.get('role')}'", "invalid_request_error")
        msgs.append(ChatMessage(m["role"], _anthropic_text(m.get("content"))))
    session = _session_id(request, str((body.metadata or {}).get("user_id") or "") or None)
    prep = _prepare(key, body.model, msgs, body.temperature, body.max_tokens, session)
    think = (body.thinking or {}).get("type") == "enabled" if body.thinking else _think(None, None)
    options = ChatOptions(temperature=prep.temperature, max_tokens=prep.max_tokens, think=think)
    msg_id = f"msg_{uuid.uuid4().hex[:24]}"
    purpose = f"api:{key.name}"

    if not body.stream:
        try:
            res = await model_router.chat(prep.route, prep.messages, options, agent_id=prep.agent_id,
                                          purpose=purpose)
        except ProviderError as exc:
            raise GatewayError(502, f"Model error: {exc}", "api_error") from exc
        _record_usage(key.id, res.prompt_tokens, res.completion_tokens, prompt_text=_prompt_text(prep),
                  reply_text=res.content)
        _persist(key, prep, res.content, prep.route.label)
        return {"id": msg_id, "type": "message", "role": "assistant", "model": body.model,
                "content": [{"type": "text", "text": res.content}], "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": res.prompt_tokens or 0, "output_tokens": res.completion_tokens or 0}}

    def ev(name: str, data: dict) -> str:
        return f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n"

    async def events():
        yield ev("message_start", {"message": {"id": msg_id, "type": "message", "role": "assistant",
                                               "model": body.model, "content": [], "stop_reason": None,
                                               "stop_sequence": None,
                                               "usage": {"input_tokens": 0, "output_tokens": 0}}})
        yield ev("content_block_start", {"index": 0, "content_block": {"type": "text", "text": ""}})
        parts: list[str] = []
        try:
            async for piece in model_router.stream(prep.route, prep.messages, options,
                                                   agent_id=prep.agent_id, purpose=purpose):
                parts.append(piece)
                yield ev("content_block_delta", {"index": 0, "delta": {"type": "text_delta", "text": piece}})
                if await request.is_disconnected():
                    _persist(key, prep, "".join(parts), prep.route.label, "partial")
                    _record_stream(key, prep, parts)
                    return
        except ProviderError as exc:
            yield ev("error", {"error": {"type": "api_error", "message": f"Model error: {exc}"}})
            return
        _persist(key, prep, "".join(parts), prep.route.label)
        _record_stream(key, prep, parts)
        yield ev("content_block_stop", {"index": 0})
        yield ev("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                   "usage": {"output_tokens": 0}})
        yield ev("message_stop", {})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _prompt_text(prep: Prepared) -> str:
    return "".join(m.content for m in prep.messages)


def _record_stream(key: AuthedKey, prep: Prepared, parts: list[str]) -> None:
    """Streams report no token counts: record an estimate from the text."""
    _record_usage(key.id, None, None, prompt_text=_prompt_text(prep), reply_text="".join(parts))


def _record_usage(key_id: int, prompt: int | None, completion: int | None, *, prompt_text: str = "",
                  reply_text: str = "") -> None:
    estimated = prompt is None or completion is None
    budget.record(key_id, prompt if prompt is not None else usage.estimate_tokens(prompt_text),
                  completion if completion is not None else usage.estimate_tokens(reply_text), estimated=estimated)
    with session_scope() as db:
        k = db.get(ApiKey, key_id)
        if k is not None:
            k.prompt_tokens += prompt or 0
            k.completion_tokens += completion or 0
