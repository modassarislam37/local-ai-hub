from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.api.schemas import ProviderCreate, ProviderUpdate
from hub.api.serialize import model_dict, provider_dict
from hub.core.audit import audit
from hub.core.secrets import delete_secret, provider_secret_name, set_secret
from hub.database.models import ModelRecord, Provider
from hub.database.session import get_db
from hub.providers import discovery
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.presets import PRESETS, is_cloud_url
from hub.providers.registry import build_adapter

router = APIRouter(prefix="/api", tags=["providers"])


@router.get("/providers")
def list_providers(db: Session = Depends(get_db)):
    return [provider_dict(p) for p in db.scalars(select(Provider).order_by(Provider.id))]


@router.get("/providers/presets")
def presets():
    return PRESETS


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderCreate, db: Session = Depends(get_db)):
    if db.scalar(select(Provider).where(Provider.name == body.name)):
        raise HTTPException(409, "a provider with this name exists")
    data = body.model_dump(exclude={"api_key"})
    p = Provider(**data, auto_discovered=False, is_cloud=is_cloud_url(body.base_url, body.kind))
    db.add(p)
    db.flush()
    if body.api_key:
        try:
            set_secret(provider_secret_name(p.id), body.api_key)
        except Exception as exc:  # noqa: BLE001 - keychain unavailable/denied
            db.rollback()
            raise HTTPException(500, f"could not store the API key in the system keychain: {exc}") from exc
        p.has_secret = True
    db.commit()
    audit("provider", "created", f"provider {p.name} ({p.kind}{', cloud' if p.is_cloud else ''}) at {p.base_url}",
          level="warning" if p.is_cloud else "info",
          details={"key_stored_in_keychain": p.has_secret})
    await discovery.refresh_provider(p.id)
    db.refresh(p)
    return provider_dict(p)


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: int, body: ProviderUpdate, db: Session = Depends(get_db)):
    p = db.get(Provider, provider_id) or _404()
    changes = body.model_dump(exclude_unset=True)
    new_key = changes.pop("api_key", None)
    for k, v in changes.items():
        setattr(p, k, v.rstrip("/") if k == "base_url" and v else v)
    p.is_cloud = is_cloud_url(p.base_url, p.kind)
    if new_key:
        set_secret(provider_secret_name(p.id), new_key)
        p.has_secret = True
    db.commit()
    audit("provider", "updated", f"provider {p.name} updated")
    await discovery.refresh_provider(p.id)
    db.refresh(p)
    return provider_dict(p)


@router.delete("/providers/{provider_id}", status_code=204)
def delete_provider(provider_id: int, db: Session = Depends(get_db)):
    p = db.get(Provider, provider_id) or _404()
    if p.has_secret:
        delete_secret(provider_secret_name(p.id))
    db.delete(p)
    db.commit()
    audit("provider", "deleted", f"provider {p.name} deleted")


@router.post("/providers/discover")
async def discover():
    return await discovery.discover()


@router.post("/providers/{provider_id}/refresh")
async def refresh(provider_id: int, db: Session = Depends(get_db)):
    db.get(Provider, provider_id) or _404()
    return await discovery.refresh_provider(provider_id)


@router.post("/providers/{provider_id}/test")
async def test_connection(provider_id: int, model: str | None = None, db: Session = Depends(get_db)):
    """Health check, and if a model is given, a tiny real generation round-trip."""
    p = db.get(Provider, provider_id) or _404()
    adapter = build_adapter(p)
    health = await adapter.health()
    out = {"ok": health.ok, "latency_ms": health.latency_ms, "version": health.version, "error": health.error}
    if health.ok and model:
        try:
            res = await adapter.chat(model, [ChatMessage("user", "Reply with the single word: pong")],
                                     ChatOptions(temperature=0, max_tokens=10, timeout=60, think=False))
            out["generation"] = {"ok": True, "reply": res.content[:200]}
        except ProviderError as exc:
            out["generation"] = {"ok": False, "error": str(exc)}
            out["ok"] = False
    audit("provider", "tested", f"{p.name}: {'ok' if out['ok'] else 'failed'}", details=out)
    return out


@router.get("/models")
def list_models(include_unavailable: bool = False, db: Session = Depends(get_db)):
    q = select(ModelRecord).join(Provider).order_by(Provider.id, ModelRecord.name)
    if not include_unavailable:
        q = q.where(ModelRecord.available.is_(True))
    return [model_dict(m) for m in db.scalars(q)]


def _404():
    raise HTTPException(404, "provider not found")
