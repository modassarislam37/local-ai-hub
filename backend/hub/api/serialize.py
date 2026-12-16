from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from hub.agents import service as agents
from hub.database.models import Agent, Conversation, Message, ModelRecord, Provider


def iso(dt) -> str | None:  # noqa: ANN001
    return dt.isoformat() if dt else None


def provider_dict(p: Provider) -> dict[str, Any]:
    return {"id": p.id, "name": p.name, "kind": p.kind, "base_url": p.base_url, "enabled": p.enabled,
            "auto_discovered": p.auto_discovered, "api_key_env": p.api_key_env, "status": p.status,
            "is_cloud": p.is_cloud, "has_secret": p.has_secret,
            "version": p.version, "last_error": p.last_error, "latency_ms": p.latency_ms,
            "last_checked_at": iso(p.last_checked_at),
            "model_count": sum(1 for m in p.models if m.available)}


def model_dict(m: ModelRecord) -> dict[str, Any]:
    return {"id": m.id, "provider_id": m.provider_id, "provider_name": m.provider.name,
            "provider_kind": m.provider.kind, "provider_status": m.provider.status, "name": m.name,
            "is_cloud": m.provider.is_cloud,
            "family": m.family, "parameter_size": m.parameter_size, "quantization": m.quantization,
            "size_bytes": m.size_bytes, "context_length": m.context_length, "details": m.details,
            "available": m.available, "last_seen_at": iso(m.last_seen_at)}


def agent_dict(db: Session, a: Agent) -> dict[str, Any]:
    ready, readiness = agents.readiness(db, a)
    return {"id": a.id, "name": a.name, "description": a.description, "role": a.role,
            "system_prompt": a.system_prompt, "provider_id": a.provider_id, "model_name": a.model_name,
            "temperature": a.temperature, "max_tokens": a.max_tokens, "tools": a.tools,
            "preapproved_tools": a.preapproved_tools, "allowed_directories": a.allowed_directories,
            "autonomy_mode": a.autonomy_mode, "memory_enabled": a.memory_enabled,
            "memory_window": a.memory_window, "execution_mode": a.execution_mode,
            "max_steps": a.max_steps, "enabled": a.enabled, "persona": a.persona,
            "status": agents.lifecycle_status(db, a), "ready": ready, "readiness": readiness,
            "created_at": iso(a.created_at), "updated_at": iso(a.updated_at)}


def message_dict(m: Message) -> dict[str, Any]:
    return {"id": m.id, "conversation_id": m.conversation_id, "role": m.role, "content": m.content,
            "model_name": m.model_name, "status": m.status, "meta": m.meta, "token_count": m.token_count,
            "created_at": iso(m.created_at)}


def conversation_dict(c: Conversation, with_messages: bool = False) -> dict[str, Any]:
    d = {"id": c.id, "title": c.title, "agent_id": c.agent_id, "provider_id": c.provider_id,
         "model_name": c.model_name, "created_at": iso(c.created_at), "updated_at": iso(c.updated_at),
         "message_count": len(c.messages), "api_key_id": c.api_key_id, "session_key": c.session_key,
         "parent_conversation_id": c.parent_conversation_id, "forked_from_message_id": c.forked_from_message_id,
         "pinned": bool(c.pinned), "archived": bool(c.archived), "input_tokens": c.input_tokens or 0,
         "output_tokens": c.output_tokens or 0, "last_activity_at": iso(c.last_activity_at)}
    if with_messages:
        d["messages"] = [message_dict(m) for m in c.messages]
    return d
