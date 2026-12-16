"""Conversation usage accounting and lineage.

Adapted from Hermes Agent's session store (https://github.com/NousResearch/hermes-agent, MIT):
running totals on the conversation row, a per-model usage table, and parent links so a fork
or continuation keeps its history.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.core.timeutil import utcnow
from hub.database.models import Conversation, ConversationUsage, Message


def estimate_tokens(text: str) -> int:
    """Rough count (~4 characters per token) for providers that report none."""
    return max(1, (len(text) + 3) // 4) if text else 0


def record_exchange(db: Session, conv: Conversation, model: str | None, *, messages_added: int,
                    input_tokens: int | None = None, output_tokens: int | None = None,
                    prompt_text: str = "", reply_text: str = "") -> None:
    """Add one model exchange to the conversation's totals. Missing counts are estimated and flagged.
    ``messages_added`` is informational; the stored count is recounted so it can never drift."""
    estimated = input_tokens is None or output_tokens is None
    tin = input_tokens if input_tokens is not None else estimate_tokens(prompt_text)
    tout = output_tokens if output_tokens is not None else estimate_tokens(reply_text)
    now = utcnow()
    db.flush()
    conv.message_count = db.scalar(select(func.count()).select_from(Message)
                                   .where(Message.conversation_id == conv.id)) or 0
    conv.input_tokens = (conv.input_tokens or 0) + tin
    conv.output_tokens = (conv.output_tokens or 0) + tout
    conv.last_activity_at = now
    key = (model or "unknown")[:200]
    u = db.get(ConversationUsage, (conv.id, key))
    if u is None:
        u = ConversationUsage(conversation_id=conv.id, model=key, calls=0, input_tokens=0, output_tokens=0,
                              estimated=False, first_seen=now, last_seen=now)
        db.add(u)
    u.calls += 1
    u.input_tokens += tin
    u.output_tokens += tout
    u.estimated = u.estimated or estimated
    u.last_seen = now


def usage_for(db: Session, conv_id: int) -> list[dict[str, Any]]:
    rows = db.scalars(select(ConversationUsage).where(ConversationUsage.conversation_id == conv_id)
                      .order_by(ConversationUsage.last_seen.desc()))
    return [{"model": u.model, "calls": u.calls, "input_tokens": u.input_tokens, "output_tokens": u.output_tokens,
             "estimated": u.estimated, "first_seen": u.first_seen.isoformat(), "last_seen": u.last_seen.isoformat()}
            for u in rows]


def fork(db: Session, conv: Conversation, *, upto_message_id: int | None = None,
         title: str | None = None) -> Conversation:
    """Branch a conversation: copy its messages (up to and including ``upto_message_id``) into a new
    conversation linked to the original, so you can try another direction without losing this one."""
    msgs = [m for m in conv.messages if upto_message_id is None or m.id <= upto_message_id]
    if upto_message_id is not None and not any(m.id == upto_message_id for m in conv.messages):
        raise ValueError("that message is not in this conversation")
    new = Conversation(title=(title or f"{conv.title} (fork)")[:200], agent_id=conv.agent_id,
                       provider_id=conv.provider_id, model_name=conv.model_name, api_key_id=conv.api_key_id,
                       parent_conversation_id=conv.id, forked_from_message_id=msgs[-1].id if msgs else None,
                       message_count=len(msgs), last_activity_at=utcnow())
    db.add(new)
    db.flush()
    for m in msgs:
        db.add(Message(conversation_id=new.id, role=m.role, content=m.content, model_name=m.model_name,
                       status=m.status, token_count=m.token_count, meta={**(m.meta or {}), "forked_from": m.id}))
    db.flush()
    return new


def lineage(db: Session, conv: Conversation) -> dict[str, Any]:
    """Ancestors (oldest first) and direct children of a conversation."""
    ancestors, seen, cur = [], {conv.id}, conv
    while cur.parent_conversation_id and cur.parent_conversation_id not in seen:
        cur = db.get(Conversation, cur.parent_conversation_id)
        if cur is None:
            break
        seen.add(cur.id)
        ancestors.append({"id": cur.id, "title": cur.title})
    children = db.scalars(select(Conversation).where(Conversation.parent_conversation_id == conv.id)
                          .order_by(Conversation.id))
    return {"ancestors": list(reversed(ancestors)),
            "children": [{"id": c.id, "title": c.title, "forked_from_message_id": c.forked_from_message_id}
                         for c in children]}
