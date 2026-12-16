"""Model orchestration: resolves which provider/model serves a request, with fallback chains.

A request names either a real model (``qwen3:8b``, ``claude-sonnet-4-5``) or an
orchestrator route (``smart``), which expands to an ordered list of targets. Calls try
the primary target, then each fallback, recording which one actually answered.
"""
from __future__ import annotations

import asyncio
import itertools
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.settings_store import get_setting
from hub.database import ledger
from hub.database.models import Agent, ModelRecord, ModelRoute, Provider
from hub.providers.base import ChatMessage, ChatOptions, ChatResult, ModelProvider, ProviderError
from hub.providers.registry import build_adapter


class NoModelAvailable(Exception):
    pass


class PersonalOnly(NoModelAvailable):
    """A personal subscription was requested by someone other than the account that connected it."""


SUBSCRIPTION_KINDS = ("cli_agent", "claude_subscription", "codex_subscription")


@dataclass
class Route:
    provider_id: int
    provider_name: str
    model: str
    adapter: ModelProvider
    is_cloud: bool = False
    route_name: str | None = None  # orchestrator route this came from
    fallbacks: list[Route] = field(default_factory=list)

    @property
    def label(self) -> str:
        """What the caller asked for: the route name, or the model."""
        return self.route_name or self.model

    def chain(self) -> list[Route]:
        return [self, *self.fallbacks]


_rr_counters: dict[str, itertools.count] = {}


def _route(p: Provider, model: str) -> Route:
    return Route(provider_id=p.id, provider_name=p.name, model=model, adapter=build_adapter(p),
                 is_cloud=p.is_cloud)


def _direct(db: Session, provider_id: int | None, model: str, allow_cloud: bool) -> Route:
    q = select(ModelRecord).join(Provider).where(ModelRecord.name == model, Provider.enabled.is_(True))
    if provider_id:
        q = q.where(ModelRecord.provider_id == provider_id)
    if not allow_cloud:
        q = q.where(Provider.is_cloud.is_(False))
    rec = db.scalars(q.order_by((Provider.status == "online").desc(), Provider.is_cloud.asc())).first()
    if rec:
        return _route(rec.provider, rec.name)
    if provider_id:
        p = db.get(Provider, provider_id)
        if p and p.enabled:  # model not listed (yet); let the runtime decide
            if p.is_cloud and not allow_cloud:
                raise NoModelAvailable(f"'{model}' is a cloud model and cloud models are not allowed here")
            return _route(p, model)
    raise NoModelAvailable(f"model '{model}' is not available on any enabled provider"
                           + ("" if allow_cloud else " (cloud models excluded)"))


def _expand_route(db: Session, r: ModelRoute, allow_cloud: bool) -> Route:
    chain: list[Route] = []
    skipped = []
    for t in r.targets or []:
        try:
            chain.append(_direct(db, t.get("provider_id"), t["model"], allow_cloud))
        except (NoModelAvailable, ValueError, KeyError) as exc:
            skipped.append(f"{t.get('model')}: {exc}")
    if not chain:
        raise NoModelAvailable(f"route '{r.name}' has no usable targets"
                               + (f" ({'; '.join(skipped)})" if skipped else ""))
    if r.strategy == "round_robin" and len(chain) > 1:
        n = next(_rr_counters.setdefault(r.name, itertools.count())) % len(chain)
        chain = chain[n:] + chain[:n]
    primary = chain[0]
    primary.route_name = r.name
    primary.fallbacks = chain[1:]
    return primary


def resolve(db: Session, *, provider_id: int | None = None, model: str | None = None,
            agent: Agent | None = None, allow_cloud: bool = True, hint: str | None = None) -> Route:
    """Pick provider+model. Order: explicit > agent > default setting > any available local model.
    ``hint`` is the request text; the virtual model ``auto`` uses it to choose (smart router)."""
    if model:
        if not provider_id:
            r = db.scalar(select(ModelRoute).where(ModelRoute.name == model, ModelRoute.enabled.is_(True)))
            if r is not None:
                return _expand_route(db, r, allow_cloud)
            if model == "auto":
                return _auto(db, hint or "", allow_cloud)
        return _direct(db, provider_id, model, allow_cloud)
    if agent and agent.model_name:
        return resolve(db, provider_id=agent.provider_id, model=agent.model_name, allow_cloud=allow_cloud,
                       hint=hint)
    default_model = get_setting("default_model", db)
    if default_model:
        try:
            return resolve(db, provider_id=get_setting("default_provider_id", db), model=default_model,
                           allow_cloud=allow_cloud, hint=hint)
        except NoModelAvailable:
            pass
    q = select(ModelRecord).join(Provider).where(
        ModelRecord.available.is_(True), Provider.enabled.is_(True), Provider.status == "online")
    if not allow_cloud:
        q = q.where(Provider.is_cloud.is_(False))
    # A personal subscription is only ever used when chosen explicitly.
    q = q.where(Provider.kind.not_in(SUBSCRIPTION_KINDS))
    # Prefer local real runtimes, then cloud, and the test provider last.
    recs = db.scalars(q.order_by(Provider.is_cloud.asc(), (Provider.kind == "test").asc(), ModelRecord.id)).all()
    if recs:
        return _route(recs[0].provider, recs[0].name)
    raise NoModelAvailable(
        "No model is available. Start Ollama (https://ollama.com) and pull a model, "
        "e.g. `ollama pull llama3.2`, or connect a provider on the Models page."
    )


def _auto(db: Session, hint: str, allow_cloud: bool) -> Route:
    """The smart router's top three, best first, the others as fallbacks."""
    from hub.orchestration import smart_router

    task_class, ranked = smart_router.decide(db, hint, allow_cloud=allow_cloud, exclude_kinds=SUBSCRIPTION_KINDS)
    if not ranked:
        raise NoModelAvailable("'auto' found no online model"
                               + (" that keeps this private request on the device" if task_class == "private"
                                  else ""))
    chain = [_route(c.provider, c.model) for c in ranked[:3]]
    primary = chain[0]
    primary.route_name, primary.fallbacks = "auto", chain[1:]
    return primary


def restrict_personal(db: Session, route: Route, user_id: int | None) -> Route:
    """Drop personal-subscription targets this user does not own. Raises PersonalOnly if none remain."""
    chain = route.chain()
    keep = []
    for t in chain:
        p = db.get(Provider, t.provider_id)
        if p is not None and p.kind in SUBSCRIPTION_KINDS and (user_id is None or p.owner_user_id != user_id):
            continue
        keep.append(t)
    if len(keep) == len(chain):
        return route
    if not keep:
        raise PersonalOnly(f"'{route.label}' runs on a personal subscription. Only APIs owned by the account "
                           "that connected it can use it")
    primary = keep[0]
    primary.route_name, primary.fallbacks = route.route_name, keep[1:]
    return primary


async def chat(route: Route, messages: list[ChatMessage], options: ChatOptions, *,
               agent_id: int | None = None, task_id: int | None = None, purpose: str = "chat",
               retries: int = 1) -> ChatResult:
    last_exc: ProviderError | None = None
    for i, target in enumerate(route.chain()):
        attempt = 0
        start = time.perf_counter()
        while True:
            try:
                res = await target.adapter.chat(target.model, messages, options)
                res.raw["served_by"] = {"provider": target.provider_name, "model": target.model,
                                        "route": route.route_name, "fallback_index": i}
                audit("model", "request", f"{purpose} via {target.provider_name}/{target.model}"
                      + (f" (route {route.route_name}" + (f", fallback #{i})" if i else ")") if route.route_name else ""),
                      agent_id=agent_id, task_id=task_id,
                      details={"model": target.model, "provider": target.provider_name, "purpose": purpose,
                               "route": route.route_name, "cloud": target.is_cloud,
                               "duration_ms": round((time.perf_counter() - start) * 1000),
                               "prompt_tokens": res.prompt_tokens, "completion_tokens": res.completion_tokens})
                _receipt("ok", target, route, purpose, agent_id, start, fallback_index=i,
                         input_tokens=res.prompt_tokens, output_tokens=res.completion_tokens,
                         output_empty=not (res.content or "").strip())
                return res
            except ProviderError as exc:
                if exc.retryable and attempt < retries:
                    attempt += 1
                    await asyncio.sleep(1.0 * attempt)
                    continue
                last_exc = exc
                _receipt("failed", target, route, purpose, agent_id, start, fallback_index=i, error=str(exc))
                audit("model", "request_failed", str(exc), level="error" if i == len(route.chain()) - 1
                      else "warning", agent_id=agent_id, task_id=task_id,
                      details={"model": target.model, "provider": target.provider_name, "purpose": purpose,
                               "route": route.route_name, "will_fallback": i < len(route.chain()) - 1})
                break
    assert last_exc is not None
    raise last_exc


async def stream(route: Route, messages: list[ChatMessage], options: ChatOptions, *,
                 agent_id: int | None = None, purpose: str = "chat",
                 served: dict | None = None) -> AsyncIterator[str]:
    """Stream from the first target that starts producing output. Once tokens have been
    sent, a mid-stream failure is raised rather than silently switching models.

    ``served`` (optional) is filled with the provider and model that actually answered."""
    last_exc: ProviderError | None = None
    chain = route.chain()
    for i, target in enumerate(chain):
        start = time.perf_counter()
        n = 0
        if served is not None:
            served.update(model=target.model, provider=target.provider_name, provider_id=target.provider_id,
                          cloud=target.is_cloud)
        try:
            async for piece in target.adapter.stream_chat(target.model, messages, options):
                n += len(piece)
                yield piece
        except ProviderError as exc:
            _receipt("failed", target, route, f"{purpose} (stream)", agent_id, start, fallback_index=i,
                     error=str(exc), payload={"chars": n})
            audit("model", "request_failed", str(exc), level="error", agent_id=agent_id,
                  details={"model": target.model, "provider": target.provider_name, "purpose": purpose,
                           "route": route.route_name, "will_fallback": n == 0 and i < len(chain) - 1})
            if n:
                raise
            last_exc = exc
            continue
        audit("model", "request", f"{purpose} (stream) via {target.provider_name}/{target.model}"
              + (f" (route {route.route_name})" if route.route_name else ""),
              agent_id=agent_id,
              details={"model": target.model, "provider": target.provider_name, "purpose": purpose,
                       "route": route.route_name, "cloud": target.is_cloud, "fallback_index": i,
                       "duration_ms": round((time.perf_counter() - start) * 1000), "chars": n})
        _receipt("ok", target, route, f"{purpose} (stream)", agent_id, start, fallback_index=i,
                 output_empty=n == 0, payload={"chars": n})
        return
    assert last_exc is not None
    raise last_exc


def _receipt(status: str, target, route: Route, purpose: str, agent_id: int | None, start: float, *,  # noqa: ANN001
             fallback_index: int = 0, input_tokens: int | None = None, output_tokens: int | None = None,
             output_empty: bool = False, error: str = "", payload: dict | None = None) -> None:
    """One ledger receipt per model attempt: who answered, how it ended, never the text itself."""
    ledger.append("model.call", status=status, actor=purpose[:100], agent_id=agent_id,
                  provider=target.provider_name, model=target.model, input_tokens=input_tokens,
                  output_tokens=output_tokens, duration_ms=round((time.perf_counter() - start) * 1000),
                  output_empty=output_empty, fallback_index=fallback_index,
                  payload={"route": route.route_name, "cloud": target.is_cloud, **(payload or {}),
                           **({"error": error[:500]} if error else {})})
