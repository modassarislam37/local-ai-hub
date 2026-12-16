"""API key generation, hashing and rate limiting for the /v1 gateway."""
from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict, deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from sqlalchemy import func

from hub.gateway import budget
from hub.database.models import Agent, ApiKey, Conversation, MemoryRecord

KEY_PREFIX = "lah_"


def generate() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def hash_key(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


def lookup(db: Session, raw: str) -> ApiKey | None:
    if not raw.startswith(KEY_PREFIX) or len(raw) > 200:
        return None
    return db.scalar(select(ApiKey).where(ApiKey.key_hash == hash_key(raw)))


class RateLimiter:
    def __init__(self) -> None:
        self._hits: dict[int, deque[float]] = defaultdict(deque)

    def allow(self, key_id: int, per_minute: int | None) -> bool:
        if not per_minute:
            return True
        now = time.monotonic()
        q = self._hits[key_id]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= per_minute:
            return False
        q.append(now)
        return True


limiter = RateLimiter()


def key_dict(k: ApiKey, db: Session | None = None) -> dict:
    extra: dict = {}
    if db is not None:
        agent = db.get(Agent, k.agent_id) if k.agent_id else None
        extra = {"agent_name": agent.name if agent else None,
                 "conversation_count": db.scalar(select(func.count()).select_from(Conversation)
                                                 .where(Conversation.api_key_id == k.id)) or 0,
                 "memory_count": db.scalar(select(func.count()).select_from(MemoryRecord)
                                           .where(MemoryRecord.api_key_id == k.id)) or 0}
    return {**extra, "id": k.id, "name": k.name, "prefix": k.prefix, "allowed_models": k.allowed_models,
            "owner_user_id": k.owner_user_id, "agent_id": k.agent_id, "description": k.description,
            "store_history": k.store_history, "use_mind": k.use_mind,
            "allow_agents": k.allow_agents, "allow_cloud": k.allow_cloud,
            "rate_limit_per_minute": k.rate_limit_per_minute, "daily_token_limit": k.daily_token_limit,
            "tokens_today": budget.used_today(db, k.id) if db is not None else None,
            "enabled": k.enabled, "request_count": k.request_count, "prompt_tokens": k.prompt_tokens,
            "completion_tokens": k.completion_tokens,
            "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            "created_at": k.created_at.isoformat()}
