"""Semantic memory search: local embeddings blended with the FTS5 keyword ranking.

Memories are embedded in the background by a local embedding model (Ollama's nomic-embed-text,
mxbai-embed-large, all-minilm, … or the ``embedding_model`` setting). A search embeds the query
once (cached) and scores stored vectors by cosine similarity, so "car broke down" can find a
memory that says "vehicle repair". Cloud providers are never used for embeddings: memory text
stays on the device. With no embedding model, everything falls back to keyword search.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import logging
import math
from array import array
from collections import OrderedDict
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.core.settings_store import get_setting
from hub.database.engine import session_scope
from hub.database.models import Embedding, MemoryRecord, ModelRecord, Provider
from hub.providers.base import ProviderError
from hub.providers.registry import build_adapter

log = logging.getLogger("hub.semantic")

PREFERRED = ("nomic-embed-text", "mxbai-embed-large", "snowflake-arctic-embed", "bge-m3", "all-minilm")
_query_cache: OrderedDict[tuple[str, str], list[float]] = OrderedDict()
_pool = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="embed")


# --------------------------------------------------------------------------- vectors
def pack(v: list[float]) -> bytes:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return array("f", (x / n for x in v)).tobytes()


def unpack(b: bytes) -> array:
    a = array("f")
    a.frombytes(b)
    return a


def cosine(a, b) -> float:  # noqa: ANN001 - both are already normalised
    return sum(x * y for x, y in zip(a, b))


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _memory_text(m: MemoryRecord) -> str:
    return f"{m.title}\n{m.content}".strip()[:4000]


# --------------------------------------------------------------------------- model choice
def embedding_target(db: Session) -> tuple[Provider, str] | None:
    """(local provider, model) used for embeddings, or None when none is available."""
    configured = get_setting("embedding_model", db)
    q = select(ModelRecord).join(Provider).where(Provider.enabled.is_(True), Provider.is_cloud.is_(False),
                                                 Provider.status == "online")
    recs = db.scalars(q).all()
    if configured:
        rec = next((r for r in recs if r.name == configured or r.name.split(":")[0] == configured), None)
        if rec is not None:
            return rec.provider, rec.name
        p = next((r.provider for r in recs), None)  # not listed yet: let the runtime decide
        return (p, configured) if p is not None else None
    for pref in PREFERRED:
        rec = next((r for r in recs if r.name.split(":")[0] == pref), None)
        if rec is not None:
            return rec.provider, rec.name
    return None


async def _embed(provider: Provider, model: str, texts: list[str]) -> list[list[float]]:
    return await build_adapter(provider).embed(model, texts)


def _embed_sync(provider: Provider, model: str, texts: list[str], timeout: float = 4.0) -> list[list[float]]:
    """Run the async call on a worker thread (callers may already be inside the event loop)."""
    return _pool.submit(asyncio.run, _embed(provider, model, texts)).result(timeout=timeout)


def query_vector(db: Session, text: str) -> tuple[str, array] | None:
    target = embedding_target(db)
    if target is None:
        return None
    provider, model = target
    key = (model, text)
    if key in _query_cache:
        _query_cache.move_to_end(key)
        return model, _query_cache[key]
    try:
        vec = unpack(pack(_embed_sync(provider, model, [text[:2000]])[0]))
    except (ProviderError, concurrent.futures.TimeoutError, KeyError, IndexError) as exc:
        log.info("query embedding unavailable (%s); keyword search only", exc)
        return None
    _query_cache[key] = vec
    if len(_query_cache) > 256:
        _query_cache.popitem(last=False)
    return model, vec


# --------------------------------------------------------------------------- index
async def index_pending(limit: int = 64) -> dict[str, Any]:
    """Embed memories that have no vector for the current model (or whose text changed)."""
    if not get_setting("semantic_search"):
        return {"indexed": 0, "skipped": "semantic search is off"}
    with session_scope() as db:
        target = embedding_target(db)
        if target is None:
            return {"indexed": 0, "skipped": "no local embedding model (e.g. `ollama pull nomic-embed-text`)"}
        provider, model = target
        db.expunge(provider)
        have = {ref: h for ref, h in db.execute(select(Embedding.ref_id, Embedding.content_hash)
                                                .where(Embedding.kind == "memory", Embedding.model == model))}
        todo = []
        for m in db.scalars(select(MemoryRecord).order_by(MemoryRecord.id.desc())):
            text = _memory_text(m)
            h = _hash(text)
            if have.get(m.id) != h:
                todo.append((m.id, text, h))
            if len(todo) >= limit:
                break
    if not todo:
        return {"indexed": 0, "model": model}
    try:
        vectors = await _embed(provider, model, [t for _, t, _ in todo])
    except ProviderError as exc:
        return {"indexed": 0, "model": model, "error": str(exc)}
    with session_scope() as db:
        for (ref, _, h), vec in zip(todo, vectors):
            row = db.scalar(select(Embedding).where(Embedding.kind == "memory", Embedding.ref_id == ref,
                                                    Embedding.model == model))
            if row is None:
                row = Embedding(kind="memory", ref_id=ref, model=model)
                db.add(row)
            row.vector, row.dim, row.content_hash = pack(vec), len(vec), h
    return {"indexed": len(todo), "model": model}


def status(db: Session) -> dict[str, Any]:
    target = embedding_target(db)
    model = target[1] if target else None
    total = db.query(MemoryRecord).count()
    indexed = db.query(Embedding).filter(Embedding.kind == "memory", Embedding.model == model).count() if model else 0
    return {"enabled": bool(get_setting("semantic_search", db)), "model": model, "memories": total,
            "indexed": indexed}


# --------------------------------------------------------------------------- search
def similar_memory_ids(db: Session, text: str, allowed_ids: set[int] | None = None,
                       limit: int = 50, min_score: float = 0.35) -> dict[int, float]:
    """memory id -> cosine similarity for the closest stored vectors. Empty when unavailable."""
    if not get_setting("semantic_search", db):
        return {}
    target = embedding_target(db)
    if target is None or db.scalar(select(Embedding.id).where(
            Embedding.kind == "memory", Embedding.model == target[1]).limit(1)) is None:
        return {}  # nothing indexed yet: don't pay for a query embedding
    qv = query_vector(db, text)
    if qv is None:
        return {}
    model, vec = qv
    q = select(Embedding.ref_id, Embedding.vector).where(Embedding.kind == "memory", Embedding.model == model)
    scores = {}
    for ref, blob in db.execute(q):
        if allowed_ids is not None and ref not in allowed_ids:
            continue
        s = cosine(vec, unpack(blob))
        if s >= min_score:
            scores[ref] = s
    return dict(sorted(scores.items(), key=lambda kv: kv[1], reverse=True)[:limit])
