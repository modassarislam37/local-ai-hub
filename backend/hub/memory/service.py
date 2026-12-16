"""Persistent memory: storage, FTS5 retrieval and context assembly.

Retrieval is a lexical BM25 search (SQLite FTS5) combined with importance and
recency, scoped to an agent plus global records. It is deliberately independent
of the inference provider. It is NOT semantic/vector search; see docs/ARCHITECTURE.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import and_, or_, select, text
from sqlalchemy.orm import Session

from hub.core.events import bus
from hub.core.timeutil import utcnow
from hub.database.models import Agent, Conversation, MemoryRecord, Message

MEMORY_KINDS = ("conversation", "task", "agent", "preference", "execution", "knowledge")
MIND_SOURCE = "mind"
# Agent-level kinds an API may read. Task/execution records can quote local files, so an
# API (which may be reachable from other apps) never sees them.
API_VISIBLE_AGENT_KINDS = ("knowledge", "agent", "preference")

_STOPWORDS = {
    "the", "a", "an", "and", "or", "of", "to", "in", "on", "for", "is", "are", "was", "it",
    "this", "that", "with", "as", "at", "by", "be", "i", "you", "me", "my", "we", "do", "can",
    "what", "how", "please", "from", "all", "about",
}


def fts_query(text_: str) -> str | None:
    """Turn free text into a safe FTS5 OR-query of quoted terms (no operator injection)."""
    terms = [t for t in re.findall(r"[\w]+", text_.lower()) if len(t) > 1 and t not in _STOPWORDS]
    terms = list(dict.fromkeys(terms))[:24]
    if not terms:
        return None
    return " OR ".join(f'"{t}"' for t in terms)


def add_memory(db: Session, *, kind: str, content: str, title: str = "", tags: list[str] | None = None,
               importance: int = 1, source: str = "user", agent_id: int | None = None,
               task_id: int | None = None, conversation_id: int | None = None,
               api_key_id: int | None = None) -> MemoryRecord:
    if kind not in MEMORY_KINDS:
        raise ValueError(f"kind must be one of {MEMORY_KINDS}")
    rec = MemoryRecord(kind=kind, content=content.strip(), title=title.strip()[:300],
                       tags=tags or [], importance=max(1, min(5, importance)), source=source,
                       agent_id=agent_id, task_id=task_id, conversation_id=conversation_id,
                       api_key_id=api_key_id)
    db.add(rec)
    db.flush()
    bus.publish("memory.created", {"id": rec.id, "kind": kind, "agent_id": agent_id, "api_key_id": api_key_id})
    return rec


def scope_filter(agent_id: int | None, api_key_id: int | None, include_mind: bool = False,
                 include_global: bool = True):
    """The isolation rule, as one SQL condition.

    Hub context (api_key_id is None): this agent's and global records, never any API's.
    API context: only this API's records, its agent's own knowledge, and (opt-in) the Mind.
    Records of one API are never visible to another API or to the rest of the hub.
    """
    if api_key_id is None:
        conds = []
        if agent_id is not None:
            conds.append(MemoryRecord.agent_id == agent_id)
            if include_global:
                conds.append(MemoryRecord.agent_id.is_(None))
            return and_(MemoryRecord.api_key_id.is_(None), or_(*conds))
        return MemoryRecord.api_key_id.is_(None)
    conds = [MemoryRecord.api_key_id == api_key_id]
    if agent_id is not None:
        conds.append(and_(MemoryRecord.api_key_id.is_(None), MemoryRecord.agent_id == agent_id,
                          MemoryRecord.kind.in_(API_VISIBLE_AGENT_KINDS)))
    if include_mind:
        conds.append(and_(MemoryRecord.api_key_id.is_(None), MemoryRecord.agent_id.is_(None),
                          MemoryRecord.source == MIND_SOURCE))
    return or_(*conds)


@dataclass
class ScoredMemory:
    record: MemoryRecord
    score: float


def search(db: Session, query: str, *, agent_id: int | None = None, include_global: bool = True,
           kinds: list[str] | None = None, limit: int = 10, touch: bool = False,
           api_key_id: int | None = None, include_mind: bool = False,
           all_scopes: bool = False) -> list[ScoredMemory]:
    """Ranked search. ``all_scopes`` (memory inspector only) skips the isolation rule."""
    q = fts_query(query)
    if q is None:
        return []
    rows = db.execute(
        text("SELECT rowid, bm25(memory_fts, 2.0, 1.0, 1.0) AS rank FROM memory_fts "
             "WHERE memory_fts MATCH :q ORDER BY rank LIMIT 200"),
        {"q": q},
    ).all()
    ranks = {r[0]: r[1] for r in rows}
    # Semantic candidates (local embeddings) join the keyword hits; isolation still applies below.
    from hub.memory import semantic

    sem = semantic.similar_memory_ids(db, query)
    if not ranks and not sem:
        return []
    stmt = select(MemoryRecord).where(MemoryRecord.id.in_(set(ranks) | set(sem)))
    if kinds:
        stmt = stmt.where(MemoryRecord.kind.in_(kinds))
    if all_scopes:
        if agent_id is not None:
            stmt = stmt.where(MemoryRecord.agent_id == agent_id)
        if api_key_id is not None:
            stmt = stmt.where(MemoryRecord.api_key_id == api_key_id)
    else:
        stmt = stmt.where(scope_filter(agent_id, api_key_id, include_mind, include_global))
    now = utcnow()
    scored = []
    best_kw = max((-r for r in ranks.values()), default=0.0) or 1.0
    for rec in db.scalars(stmt):
        relevance = -ranks.get(rec.id, 0.0)  # bm25: lower is better
        if sem:  # hybrid: both signals on a 0..1 scale
            relevance = 0.5 * max(0.0, relevance) / best_kw + 0.5 * sem.get(rec.id, 0.0)
        age_days = max(0.0, (now - rec.created_at).total_seconds() / 86400)
        recency = 1.0 / (1.0 + age_days / 30)
        scored.append(ScoredMemory(rec, relevance * (1 + 0.15 * rec.importance) * (0.7 + 0.3 * recency)))
    scored.sort(key=lambda s: s.score, reverse=True)
    scored = scored[:limit]
    if touch:
        for s in scored:
            s.record.access_count += 1
            s.record.last_accessed_at = now
    return scored


def preferences(db: Session, agent_id: int | None, limit: int = 10,
                api_key_id: int | None = None) -> list[MemoryRecord]:
    stmt = select(MemoryRecord).where(MemoryRecord.kind == "preference",
                                      scope_filter(agent_id, api_key_id))
    if api_key_id is None and agent_id is None:
        stmt = stmt.where(MemoryRecord.agent_id.is_(None))
    return list(db.scalars(stmt.order_by(MemoryRecord.importance.desc(), MemoryRecord.id.desc()).limit(limit)))


def search_messages(db: Session, query: str, limit: int = 20, api_key_id: int | None = None) -> list[Message]:
    """Full-text search of chat messages, isolated like memory: hub conversations only, or
    only the given API's conversations."""
    q = fts_query(query)
    if q is None:
        return []
    ids = [r[0] for r in db.execute(
        text("SELECT rowid FROM message_fts WHERE message_fts MATCH :q ORDER BY rank LIMIT :n"),
        {"q": q, "n": limit * 5}).all()]
    if not ids:
        return []
    scope = (Conversation.api_key_id.is_(None) if api_key_id is None
             else Conversation.api_key_id == api_key_id)
    msgs = {m.id: m for m in db.scalars(select(Message).join(Conversation)
                                        .where(Message.id.in_(ids), scope))}
    return [msgs[i] for i in ids if i in msgs][:limit]


def format_memory_block(prefs: list[MemoryRecord], relevant: list[ScoredMemory]) -> str:
    parts = []
    if prefs:
        parts.append("User preferences:\n" + "\n".join(f"- {p.content}" for p in prefs))
    if relevant:
        parts.append(
            "Relevant memories (retrieved from long-term memory; may be outdated):\n"
            + "\n".join(f"- [{s.record.kind}#{s.record.id}] {(s.record.title + ': ') if s.record.title else ''}"
                        f"{s.record.content[:600]}" for s in relevant)
        )
    return "\n\n".join(parts)


def build_system_prompt(db: Session, agent: Agent | None, query: str, top_k: int = 5,
                        api_key_id: int | None = None, include_mind: bool = False, *,
                        knowledge: dict | None = None) -> tuple[str, list[int]]:
    """System prompt = agent instructions + preferences + retrieved memories. Returns used memory ids.

    With ``api_key_id`` the memories come only from that API's isolated scope. With ``knowledge``
    (``{"user": User | None, "cloud": bool}``) relevant knowledge-base passages are added as well; the
    citations used are written back into that dict as ``sources`` (and a ``note`` when withheld)."""
    system, used = _build_system_prompt(db, agent, query, top_k, api_key_id, include_mind)
    if knowledge is not None:
        from hub.knowledge import service as kb

        block, sources, note = kb.context_block(db, query, user=knowledge.get("user"),
                                                cloud=bool(knowledge.get("cloud")))
        knowledge["sources"], knowledge["note"] = sources, note
        if block:
            system = f"{system}\n\n{block}"
    return system, used


def _build_system_prompt(db: Session, agent: Agent | None, query: str, top_k: int,
                         api_key_id: int | None, include_mind: bool) -> tuple[str, list[int]]:
    base = "You are a helpful assistant running locally inside Local AI Hub."
    agent_id = None
    if agent is not None:
        agent_id = agent.id
        base = f"You are {agent.name}"
        if agent.role:
            base += f", {agent.role}"
        base += "."
        if agent.description:
            base += f"\n{agent.description}"
        if agent.system_prompt:
            base += f"\n\n{agent.system_prompt}"
    use_memory = agent is None or agent.memory_enabled
    if not use_memory:
        return base, []
    prefs = preferences(db, agent_id, api_key_id=api_key_id)
    relevant = search(db, query, agent_id=agent_id, limit=top_k, touch=True,
                      kinds=["knowledge", "agent", "task", "execution", "conversation"],
                      api_key_id=api_key_id, include_mind=include_mind)
    block = format_memory_block(prefs, relevant)
    used = [p.id for p in prefs] + [s.record.id for s in relevant]
    return (f"{base}\n\n{block}" if block else base), used


def conversation_window(conv: Conversation, window: int) -> list[Message]:
    msgs = [m for m in conv.messages if m.role in ("user", "assistant") and m.status != "error"]
    return msgs[-window:] if window > 0 else msgs


def record_to_dict(r: MemoryRecord) -> dict[str, Any]:
    return {
        "id": r.id, "kind": r.kind, "title": r.title, "content": r.content, "tags": r.tags,
        "importance": r.importance, "source": r.source, "agent_id": r.agent_id, "task_id": r.task_id,
        "conversation_id": r.conversation_id, "api_key_id": r.api_key_id, "access_count": r.access_count,
        "last_accessed_at": r.last_accessed_at.isoformat() if r.last_accessed_at else None,
        "created_at": r.created_at.isoformat(),
    }
