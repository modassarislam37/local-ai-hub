"""Discovery and health monitoring of local inference runtimes."""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass
from urllib.parse import urlparse

from sqlalchemy import select

from hub.core.audit import audit
from hub.core.config import get_settings
from hub.core.events import bus
from hub.core.timeutil import utcnow
from hub.database.models import ModelRecord, Provider
from hub.database.session import session_scope
from hub.providers.base import ProviderError
from hub.providers.registry import build_adapter

log = logging.getLogger(__name__)


@dataclass
class Candidate:
    name: str
    kind: str
    base_url: str
    always_register: bool = False  # register even when offline (so the UI can show status)


def normalize_url(raw: str, default_port: int) -> str:
    raw = raw.strip()
    if "://" not in raw:
        raw = "http://" + raw
    u = urlparse(raw)
    host = u.hostname or "127.0.0.1"
    if host in ("0.0.0.0", "::", ""):
        host = "127.0.0.1"
    port = u.port or default_port
    path = u.path.rstrip("/")
    return f"{u.scheme}://{host}:{port}{path}"


def ollama_url() -> str:
    s = get_settings()
    return normalize_url(s.ollama_url or os.environ.get("OLLAMA_HOST") or "127.0.0.1:11434", 11434)


def candidates() -> list[Candidate]:
    s = get_settings()
    out = [Candidate("Ollama", "ollama", ollama_url(), always_register=True)]
    if s.discovery_probe_openai_compat:
        out.append(Candidate("LM Studio", "openai_compat", "http://127.0.0.1:1234/v1"))
        out.append(Candidate("llama.cpp server", "openai_compat", "http://127.0.0.1:8080/v1"))
    if s.enable_test_provider:
        out.append(Candidate("Test Provider", "test", "test://local", always_register=True))
    return out


def _provider_dict(p: Provider) -> dict:
    return {"id": p.id, "name": p.name, "status": p.status, "kind": p.kind}


async def refresh_provider(provider_id: int) -> dict:
    """Health-check a provider and sync its model list into the database."""
    with session_scope() as db:
        p = db.get(Provider, provider_id)
        if p is None:
            raise ValueError("provider not found")
        adapter = build_adapter(p)
        old_status = p.status
        name = p.name

    health = await adapter.health()
    models = []
    error = health.error
    if health.ok:
        try:
            models = await adapter.list_models()
        except ProviderError as exc:
            error = str(exc)
        # Enrich with per-model details (context length etc.) where the runtime supports it.
        sem = asyncio.Semaphore(4)

        async def enrich(m):
            async with sem:
                d = await adapter.model_details(m.name)
            if d:
                m.context_length = d.context_length or m.context_length
                m.details = {**m.details, **d.details}

        await asyncio.gather(*(enrich(m) for m in models))

    with session_scope() as db:
        p = db.get(Provider, provider_id)
        p.status = "online" if health.ok and not error else ("error" if health.ok else "offline")
        p.version = health.version or p.version
        p.latency_ms = health.latency_ms
        p.last_error = error
        p.last_checked_at = utcnow()
        if health.ok and not error:
            seen = set()
            existing = {m.name: m for m in p.models}
            for info in models:
                seen.add(info.name)
                rec = existing.get(info.name)
                if rec is None:
                    rec = ModelRecord(provider_id=p.id, name=info.name)
                    db.add(rec)
                rec.family = info.family
                rec.parameter_size = info.parameter_size
                rec.quantization = info.quantization
                rec.size_bytes = info.size_bytes
                rec.context_length = info.context_length
                rec.details = info.details
                rec.available = True
                rec.last_seen_at = utcnow()
            for n, rec in existing.items():
                if n not in seen:
                    rec.available = False
        elif p.status == "offline":
            for rec in p.models:
                rec.available = False
        db.flush()
        result = {**_provider_dict(p), "models": len(models), "error": p.last_error}
        new_status = p.status

    if new_status != old_status:
        audit("provider", "status_changed", f"{name}: {old_status} -> {new_status}",
              level="info" if new_status == "online" else "warning",
              details={"provider_id": provider_id, "error": error})
    bus.publish("provider.updated", result)
    return result


async def discover() -> list[dict]:
    """Probe well-known local endpoints and register runtimes that respond."""
    results = []
    for cand in candidates():
        with session_scope() as db:
            existing = db.scalar(
                select(Provider).where(Provider.kind == cand.kind, Provider.base_url == cand.base_url)
            )
            existing_id = existing.id if existing else None
        if existing_id is None:
            probe = Provider(name=cand.name, kind=cand.kind, base_url=cand.base_url)
            health = await build_adapter(probe).health()
            if not health.ok and not cand.always_register:
                continue
            with session_scope() as db:
                name = cand.name
                if db.scalar(select(Provider).where(Provider.name == name)):
                    name = f"{cand.name} ({cand.base_url})"
                p = Provider(name=name, kind=cand.kind, base_url=cand.base_url, auto_discovered=True)
                db.add(p)
                db.flush()
                existing_id = p.id
            audit("provider", "discovered", f"{name} at {cand.base_url}",
                  details={"reachable": health.ok, "error": health.error})
        results.append(await refresh_provider(existing_id))
    # Also refresh manually configured providers.
    with session_scope() as db:
        manual = [p.id for p in db.scalars(select(Provider).where(
            Provider.auto_discovered.is_(False), Provider.is_cloud.is_(False)))]
    for pid in manual:
        try:
            results.append(await refresh_provider(pid))
        except ValueError:
            pass
    return results


async def health_loop(stop: asyncio.Event) -> None:
    interval = get_settings().health_interval_seconds
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
            break
        except asyncio.TimeoutError:
            pass
        try:
            with session_scope() as db:
                ids = [p.id for p in db.scalars(select(Provider).where(
                    Provider.enabled.is_(True), Provider.is_cloud.is_(False)))]
            for pid in ids:
                await refresh_provider(pid)
        except Exception:  # noqa: BLE001
            log.exception("health check failed")
