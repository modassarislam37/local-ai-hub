"""Knowledge base: your documents, indexed for hybrid search and used by chats, agents and training.

* Sources are watched folders (rescanned in the background; only changed files are re-read),
  uploaded files, or pasted text. Documents are split into overlapping passages ("chunks").
* Search blends two rankings with reciprocal-rank fusion: FTS5 keyword search (always available)
  and cosine similarity of local embeddings (when an embedding model such as nomic-embed-text is
  installed). Embeddings never use a cloud provider.
* ``context_block`` picks the passages relevant to a chat message and formats them with numbered
  citations. Passages are withheld from cloud models unless the ``knowledge_cloud`` setting is on.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from hub.core.config import get_settings
from hub.core.events import bus
from hub.core.settings_store import get_setting
from hub.core.timeutil import utcnow
from hub.database.engine import session_scope
from hub.database.models import (
    Embedding,
    KnowledgeBase,
    KnowledgeChunk,
    KnowledgeDocument,
    KnowledgeSource,
    User,
)
from hub.knowledge import extract as ex
from hub.memory import semantic
from hub.memory.service import _STOPWORDS, fts_query
from hub.providers.base import ProviderError

log = logging.getLogger("hub.knowledge")

MAX_FILES = 5000
RESCAN_MINUTES = 15
FORBIDDEN = [Path(p) for p in ("/", "/System", "/Library", "/bin", "/sbin", "/usr", "/etc", "/dev", "/cores",
                                "/private/etc", "/private/var/db", "/private/var/root", "/Applications")]
_scan_lock = threading.Lock()  # one indexing pass at a time (SQLite has one writer anyway)


# --------------------------------------------------------------------------- access
def visible_kbs(db: Session, user: User | None, *, only_enabled: bool = False) -> list[KnowledgeBase]:
    q = select(KnowledgeBase).order_by(KnowledgeBase.name)
    if only_enabled:
        q = q.where(KnowledgeBase.enabled.is_(True))
    kbs = db.scalars(q).all()
    if user is None or user.is_admin:
        return list(kbs)
    return [k for k in kbs if k.owner_user_id in (None, user.id)]


def can_edit(kb: KnowledgeBase, user: User | None) -> bool:
    return user is None or user.is_admin or kb.owner_user_id == user.id


# --------------------------------------------------------------------------- folders
def check_folder(path: str) -> Path:
    """An existing folder it is reasonable to index (not the whole disk or a system folder)."""
    p = Path(os.path.expanduser(path.strip()))
    if not p.is_absolute():
        raise ValueError("give the folder's full path, e.g. /Users/you/Documents/notes")
    p = p.resolve()
    if not p.is_dir():
        raise ValueError(f"{p} is not a folder")
    for bad in FORBIDDEN:
        if p == bad or (bad != Path("/") and bad in p.parents):
            raise ValueError(f"{p} is a system folder; choose one of your own folders")
    if p == Path.home():
        raise ValueError("indexing your whole home folder is too broad; choose a folder inside it")
    data = get_settings().data_dir.resolve()
    if p == data or data in p.parents:
        raise ValueError("that is the hub's own data folder")
    return p


def walk(root: Path) -> list[Path]:
    data = get_settings().data_dir.resolve()
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in ex.SKIP_DIRS
                             and (here / d).resolve() != data)
        for name in sorted(filenames):
            f = here / name
            if ex.wanted(f) and not f.is_symlink():
                out.append(f)
                if len(out) >= MAX_FILES:
                    return out
    return out


# --------------------------------------------------------------------------- indexing
def _publish(kb_id: int, **data: Any) -> None:
    bus.publish("knowledge.updated", {"kb_id": kb_id, **data})


def _store_document(db: Session, kb_id: int, source_id: int, path: str, name: str, data: bytes,
                    mtime: float = 0.0) -> str:
    """Extract, chunk and store one document. Returns added | updated | unchanged | failed."""
    doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.source_id == source_id,
                                                    KnowledgeDocument.path == path))
    is_new = doc is None
    if doc is None:
        doc = KnowledgeDocument(kb_id=kb_id, source_id=source_id, path=path)
        db.add(doc)
    doc.mtime, doc.size = mtime, len(data)
    try:
        content = ex.extract(name, data)
    except Exception as exc:  # noqa: BLE001 - one bad file must not stop the scan
        db.flush()
        db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
        doc.title, doc.chunk_count, doc.content_hash = Path(name).name[:300], 0, ""
        doc.error = str(exc)[:500] if isinstance(exc, ex.Unsupported) else f"{type(exc).__name__}: {exc}"[:500]
        return "failed"
    h = hashlib.sha256(content.encode()).hexdigest()
    if not is_new and doc.content_hash == h and not doc.error:
        return "unchanged"
    db.flush()
    db.execute(delete(KnowledgeChunk).where(KnowledgeChunk.doc_id == doc.id))
    chunks = ex.chunk(content)
    for i, c in enumerate(chunks):
        db.add(KnowledgeChunk(kb_id=kb_id, doc_id=doc.id, ord=i, heading=c.heading, text=c.text))
    doc.title, doc.content_hash, doc.chunk_count, doc.error = ex.title_of(name, content), h, len(chunks), ""
    return "added" if is_new else "updated"


def scan_source(source_id: int) -> dict[str, Any]:
    """(Re)index a folder source: new and changed files are read, deleted files are dropped."""
    with _scan_lock:
        with session_scope() as db:
            src = db.get(KnowledgeSource, source_id)
            if src is None or src.kind != "folder":
                return {"skipped": "not a folder source"}
            kb_id, root = src.kb_id, src.path
            src.status, src.error = "scanning", ""
        _publish(kb_id, source_id=source_id, status="scanning")
        counts = {"added": 0, "updated": 0, "unchanged": 0, "failed": 0, "removed": 0}
        try:
            folder = check_folder(root)
            files = walk(folder)
            with session_scope() as db:
                known = {d.path: (d.mtime, d.size, bool(d.error)) for d in db.scalars(
                    select(KnowledgeDocument).where(KnowledgeDocument.source_id == source_id))}
            seen = set()
            for f in files:
                key = str(f)
                seen.add(key)
                try:
                    st = f.stat()
                    k = known.get(key)
                    if k and k[0] == st.st_mtime and k[1] == st.st_size and not k[2]:
                        counts["unchanged"] += 1
                        continue
                    data = f.read_bytes()
                except OSError as exc:
                    log.info("skipping %s: %s", f, exc)
                    counts["failed"] += 1
                    continue
                with session_scope() as db:
                    counts[_store_document(db, kb_id, source_id, key, f.name, data, st.st_mtime)] += 1
            gone = [p for p in known if p not in seen]
            if gone:
                with session_scope() as db:
                    db.execute(delete(KnowledgeDocument).where(KnowledgeDocument.source_id == source_id,
                                                               KnowledgeDocument.path.in_(gone)))
                counts["removed"] = len(gone)
            status, error = "ready", ""
        except Exception as exc:  # noqa: BLE001
            status, error = "error", str(exc)[:500]
        with session_scope() as db:
            src = db.get(KnowledgeSource, source_id)
            if src is not None:
                src.status, src.error, src.last_scanned_at = status, error, utcnow()
        _publish(kb_id, source_id=source_id, status=status, **counts)
        return {"status": status, "error": error, **counts}


def add_document(kb_id: int, kind: str, name: str, data: bytes, title: str = "") -> dict[str, Any]:
    """An uploaded file (kind 'file') or pasted text (kind 'text') becomes its own source."""
    with _scan_lock, session_scope() as db:
        src = KnowledgeSource(kb_id=kb_id, kind=kind, path=name[:500], title=(title or name)[:300],
                              status="ready", last_scanned_at=utcnow())
        db.add(src)
        db.flush()
        result = _store_document(db, kb_id, src.id, name[:500], name, data)
        doc = db.scalar(select(KnowledgeDocument).where(KnowledgeDocument.source_id == src.id))
        if title and doc is not None:
            doc.title = title[:300]
        if result == "failed":
            src.status, src.error = "error", doc.error if doc else "failed"
        out = {"source_id": src.id, "result": result, "chunks": doc.chunk_count if doc else 0,
               "error": src.error}
    _publish(kb_id, source_id=out["source_id"], status=result)
    return out


def rescan_due() -> list[int]:
    """Folder sources not scanned in the last RESCAN_MINUTES."""
    from datetime import timedelta

    cutoff = utcnow() - timedelta(minutes=RESCAN_MINUTES)
    with session_scope() as db:
        return list(db.scalars(select(KnowledgeSource.id).join(KnowledgeBase).where(
            KnowledgeBase.enabled.is_(True), KnowledgeSource.kind == "folder",
            KnowledgeSource.status != "scanning",
            (KnowledgeSource.last_scanned_at.is_(None)) | (KnowledgeSource.last_scanned_at < cutoff))))


def rescan_all_due() -> int:
    ids = rescan_due()
    for sid in ids:
        scan_source(sid)
    return len(ids)


def recover_on_startup() -> None:
    """A scan interrupted by a shutdown is simply due again."""
    with session_scope() as db:
        for src in db.scalars(select(KnowledgeSource).where(KnowledgeSource.status == "scanning")):
            src.status, src.last_scanned_at = "pending", None


# --------------------------------------------------------------------------- embeddings
async def index_pending(limit: int = 128) -> dict[str, Any]:
    """Embed passages that have no vector for the current local embedding model."""
    if not get_setting("semantic_search"):
        return {"indexed": 0, "skipped": "semantic search is off"}
    with session_scope() as db:
        target = semantic.embedding_target(db)
        if target is None:
            return {"indexed": 0, "skipped": "no local embedding model"}
        provider, model = target
        db.expunge(provider)
        rows = db.execute(
            select(KnowledgeChunk.id, KnowledgeChunk.heading, KnowledgeChunk.text)
            .outerjoin(Embedding, (Embedding.kind == "chunk") & (Embedding.ref_id == KnowledgeChunk.id)
                       & (Embedding.model == model))
            .where(Embedding.id.is_(None)).order_by(KnowledgeChunk.id).limit(limit)).all()
    if not rows:
        return {"indexed": 0, "model": model}
    done = 0
    for i in range(0, len(rows), 32):
        batch = rows[i:i + 32]
        try:
            vectors = await semantic._embed(provider, model, [f"{h}\n{t}".strip()[:4000] for _, h, t in batch])
        except ProviderError as exc:
            return {"indexed": done, "model": model, "error": str(exc)}
        with session_scope() as db:
            alive = set(db.scalars(select(KnowledgeChunk.id).where(KnowledgeChunk.id.in_([r[0] for r in batch]))))
            for (cid, _, _), vec in zip(batch, vectors):
                if cid in alive:
                    db.add(Embedding(kind="chunk", ref_id=cid, model=model, dim=len(vec),
                                     vector=semantic.pack(vec), content_hash=""))
                    done += 1
    return {"indexed": done, "model": model}


_matrix: dict[str, tuple[tuple, Any, Any]] = {}  # model -> (fingerprint, ids, vectors)


def _vectors(db: Session, model: str):  # noqa: ANN202
    fp = tuple(db.execute(select(func.count(Embedding.id), func.max(Embedding.id))
                          .where(Embedding.kind == "chunk", Embedding.model == model)).one())
    hit = _matrix.get(model)
    if hit and hit[0] == fp:
        return hit[1], hit[2]
    rows = db.execute(select(Embedding.ref_id, Embedding.vector)
                      .where(Embedding.kind == "chunk", Embedding.model == model)).all()
    if not rows:
        return [], None
    dim = max({len(b) for _, b in rows}, key=lambda d: sum(1 for _, b in rows if len(b) == d))
    rows = [(r, b) for r, b in rows if len(b) == dim]
    ids = [r for r, _ in rows]
    try:
        import numpy as np

        vecs = np.frombuffer(b"".join(b for _, b in rows), dtype=np.float32).reshape(len(rows), dim // 4)
    except ImportError:
        vecs = [semantic.unpack(b) for _, b in rows]
    _matrix[model] = (fp, ids, vecs)
    return ids, vecs


def _semantic_scores(db: Session, query: str, min_score: float = 0.45, top: int = 60) -> dict[int, float]:
    if not get_setting("semantic_search", db):
        return {}
    target = semantic.embedding_target(db)
    if target is None or db.scalar(select(Embedding.id).where(Embedding.kind == "chunk",
                                                              Embedding.model == target[1]).limit(1)) is None:
        return {}
    qv = semantic.query_vector(db, query)
    if qv is None:
        return {}
    model, q = qv
    ids, vecs = _vectors(db, model)
    if not ids:
        return {}
    try:
        import numpy as np

        if isinstance(vecs, np.ndarray):
            sims = vecs @ np.asarray(q, dtype=np.float32)
            order = np.argsort(-sims)[:top]
            return {ids[i]: float(sims[i]) for i in order if sims[i] >= min_score}
    except ImportError:
        pass
    scored = sorted(((semantic.cosine(q, v), ids[i]) for i, v in enumerate(vecs)), reverse=True)[:top]
    return {cid: s for s, cid in scored if s >= min_score}


# --------------------------------------------------------------------------- search
def _terms(query: str) -> list[str]:
    import re

    return list(dict.fromkeys(t for t in re.findall(r"\w+", query.lower()) if len(t) > 1 and t not in _STOPWORDS))


def _covers(text_: str, terms: list[str]) -> int:
    low = text_.lower()
    return sum(1 for t in terms if t[:max(4, len(t) - 2)] in low)


def search(db: Session, query: str, *, user: User | None = None, kb_ids: list[int] | None = None,
           limit: int = 6, auto_only: bool = False, mode: str = "hybrid") -> list[dict[str, Any]]:
    """Best passages for ``query`` across the knowledge bases this user may read.

    ``mode``: hybrid (default) | keyword | semantic. The single modes exist for evaluation."""
    kbs = [k for k in visible_kbs(db, user, only_enabled=True)
           if (kb_ids is None or k.id in kb_ids) and (not auto_only or k.auto_use)]
    if not kbs or not query.strip():
        return []
    allowed = {k.id for k in kbs}
    names = {k.id: k.name for k in kbs}
    ranked: dict[int, float] = {}
    how: dict[int, set[str]] = {}

    q = fts_query(query) if mode in ("hybrid", "keyword") else None
    terms = _terms(query)
    if q:
        ids_sql = ",".join(str(i) for i in allowed)
        rows = db.execute(text(
            "SELECT c.id, c.heading, c.text FROM knowledge_fts f JOIN knowledge_chunks c ON c.id = f.rowid "
            f"WHERE knowledge_fts MATCH :q AND c.kb_id IN ({ids_sql}) ORDER BY f.rank LIMIT 80"), {"q": q}).all()
        need = 1 if len(terms) <= 2 else 2  # one stray common word is not a match
        rank = 0
        for cid, heading, body in rows:
            if _covers(f"{heading}\n{body}", terms) < need:
                continue
            ranked[cid] = ranked.get(cid, 0.0) + 1.0 / (60 + rank)
            how.setdefault(cid, set()).add("keyword")
            rank += 1

    sem = _semantic_scores(db, query) if mode in ("hybrid", "semantic") else {}
    if sem:
        in_kb = set(db.scalars(select(KnowledgeChunk.id).where(KnowledgeChunk.id.in_(list(sem)),
                                                               KnowledgeChunk.kb_id.in_(allowed))))
        for rank, (cid, _) in enumerate(sorted(((c, s) for c, s in sem.items() if c in in_kb),
                                               key=lambda kv: kv[1], reverse=True)):
            ranked[cid] = ranked.get(cid, 0.0) + 1.0 / (60 + rank)
            how.setdefault(cid, set()).add("meaning")

    best = sorted(ranked.items(), key=lambda kv: kv[1], reverse=True)[:limit]
    if not best:
        return []
    chunks = {c.id: c for c in db.scalars(select(KnowledgeChunk).where(KnowledgeChunk.id.in_([c for c, _ in best])))}
    docs = {d.id: d for d in db.scalars(select(KnowledgeDocument).where(
        KnowledgeDocument.id.in_({c.doc_id for c in chunks.values()})))}
    out = []
    for cid, score in best:
        c = chunks.get(cid)
        if c is None:
            continue
        d = docs.get(c.doc_id)
        out.append({"chunk_id": c.id, "kb_id": c.kb_id, "kb": names.get(c.kb_id, ""), "doc_id": c.doc_id,
                    "title": d.title if d else "", "path": d.path if d else "", "heading": c.heading,
                    "text": c.text, "score": round(score * 1000, 2), "semantic": round(sem.get(cid, 0.0), 3),
                    "match": sorted(how.get(cid, set()))})
    return out


def context_block(db: Session, query: str, *, user: User | None, cloud: bool,
                  limit: int | None = None) -> tuple[str, list[dict[str, Any]], str | None]:
    """(prompt block, sources, note) for a chat message. Empty when nothing relevant is found."""
    k = int(get_setting("knowledge_top_k", db) if limit is None else limit)
    if k <= 0:
        return "", [], None
    if cloud and not get_setting("knowledge_cloud", db):
        has_kb = db.scalar(select(KnowledgeBase.id).where(KnowledgeBase.enabled.is_(True),
                                                          KnowledgeBase.auto_use.is_(True)).limit(1))
        return "", [], ("knowledge base not used: this is a cloud model (allow it in Settings)"
                        if has_kb else None)
    hits = search(db, query, user=user, limit=k, auto_only=True)
    if not hits:
        return "", [], None
    parts = ["## From your knowledge base",
             "Use these passages when they are relevant and cite them like [1]. If they do not answer the "
             "question, say so rather than guessing."]
    sources = []
    budget = 7000
    for i, h in enumerate(hits, 1):
        where = h["title"] + (f" — {h['heading']}" if h["heading"] and h["heading"] != h["title"] else "")
        body = h["text"][:budget]
        budget -= len(body)
        parts.append(f"[{i}] {where}\n{body}")
        sources.append({"n": i, "title": h["title"], "heading": h["heading"], "path": h["path"], "kb": h["kb"],
                        "chunk_id": h["chunk_id"], "doc_id": h["doc_id"]})
        if budget <= 200:
            break
    return "\n\n".join(parts), sources, None


def material(db: Session, query: str, kb_id: int, limit: int = 4, max_chars: int = 5000) -> str:
    """Source passages for the Training Center (lesson and exam writers)."""
    hits = search(db, query, kb_ids=[kb_id], limit=limit)
    out, used = [], 0
    for h in hits:
        piece = f"[{h['title']}{' — ' + h['heading'] if h['heading'] else ''}]\n{h['text']}"
        if used + len(piece) > max_chars:
            break
        out.append(piece)
        used += len(piece)
    return "\n\n".join(out)


# --------------------------------------------------------------------------- views
def kb_dict(db: Session, kb: KnowledgeBase) -> dict[str, Any]:
    # Sources first: reads are not one snapshot, so counts read afterwards are at least as new as the
    # statuses (a source shown "ready" never comes with the counts from before its scan finished).
    sources = [source_dict(s) for s in kb.sources]
    docs = db.scalar(select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.kb_id == kb.id)) or 0
    chunks = db.scalar(select(func.count(KnowledgeChunk.id)).where(KnowledgeChunk.kb_id == kb.id)) or 0
    target = semantic.embedding_target(db)
    embedded = 0
    if target is not None and chunks:
        embedded = db.scalar(select(func.count(Embedding.id)).join(
            KnowledgeChunk, (Embedding.ref_id == KnowledgeChunk.id)).where(
            Embedding.kind == "chunk", Embedding.model == target[1], KnowledgeChunk.kb_id == kb.id)) or 0
    return {"id": kb.id, "name": kb.name, "description": kb.description, "enabled": kb.enabled,
            "auto_use": kb.auto_use, "owner_user_id": kb.owner_user_id, "documents": docs, "chunks": chunks,
            "embedded": embedded, "sources": sources,
            "created_at": kb.created_at.isoformat(), "updated_at": kb.updated_at.isoformat()}


def source_dict(s: KnowledgeSource) -> dict[str, Any]:
    return {"id": s.id, "kind": s.kind, "path": s.path, "title": s.title, "status": s.status, "error": s.error,
            "last_scanned_at": s.last_scanned_at.isoformat() if s.last_scanned_at else None}


def doc_dict(d: KnowledgeDocument) -> dict[str, Any]:
    return {"id": d.id, "source_id": d.source_id, "path": d.path, "title": d.title, "size": d.size,
            "chunks": d.chunk_count, "error": d.error, "updated_at": d.updated_at.isoformat()}


def status(db: Session) -> dict[str, Any]:
    target = semantic.embedding_target(db)
    return {"embedding_model": target[1] if target else None,
            "semantic": bool(get_setting("semantic_search", db)) and target is not None,
            "top_k": get_setting("knowledge_top_k", db), "cloud": bool(get_setting("knowledge_cloud", db)),
            "supported": sorted(ex.SUPPORTED)}
