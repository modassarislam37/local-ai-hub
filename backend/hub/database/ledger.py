"""Receipt ledger: an append-only, hash-chained record of what every model call and dispatch did.

Adapted from VNX orchestration (https://github.com/Vinix24/vnx-orchestration, MIT): one receipt per
outcome, a deterministic verdict computed by a pure function (never by an LLM), and a SHA-256
hash chain so tampering is detectable. Unlike VNX's NDJSON file, receipts live in SQLite, where
triggers make the table append-only.

Receipts never hold prompt or reply text, only metadata, so the ledger is safe to keep forever.
"""
from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from hub.database.engine import session_scope
from hub.database.models import LedgerReceipt

log = logging.getLogger("hub.ledger")

GENESIS = "0" * 64
SCHEMA_VERSION = 1
_write_lock = threading.Lock()  # one writer at a time keeps the chain linear in this process

# The dispatch the current coroutine is working for; set by hub.database.dispatch.running().
current_dispatch: contextvars.ContextVar[str | None] = contextvars.ContextVar("current_dispatch", default=None)

_HASHED = ("schema_version", "ts", "event_type", "dispatch_id", "actor", "agent_id", "provider", "model",
           "status", "decision", "reason", "input_tokens", "output_tokens", "duration_ms", "payload")


# --------------------------------------------------------------------------- verdict (pure)
def compute_verdict(status: str, *, warnings: list[str] | None = None,
                    output_empty: bool = False, fallback_index: int = 0) -> tuple[str, str]:
    """Deterministic accept / investigate / reject from facts only. Unit-testable, no I/O."""
    warnings = list(warnings or [])
    if fallback_index:
        warnings.append(f"served by fallback #{fallback_index}")
    if output_empty and status == "ok":
        warnings.append("empty output")
    if status == "failed":
        return "reject", "failed" + (f"; {'; '.join(warnings)}" if warnings else "")
    if warnings:
        return "investigate", "; ".join(warnings)[:300]
    return "accept", "ok" if status == "ok" else status


def _digest(fields: dict[str, Any], prev_hash: str) -> str:
    canonical = json.dumps({k: fields[k] for k in _HASHED}, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256((prev_hash + "\n" + canonical).encode()).hexdigest()


def _row_fields(r: LedgerReceipt) -> dict[str, Any]:
    return {k: getattr(r, k) for k in _HASHED}


# --------------------------------------------------------------------------- write
def append(event_type: str, *, status: str, actor: str = "system", dispatch_id: str | None = None,
           agent_id: int | None = None, provider: str | None = None, model: str | None = None,
           input_tokens: int | None = None, output_tokens: int | None = None, duration_ms: int | None = None,
           warnings: list[str] | None = None, output_empty: bool = False, fallback_index: int = 0,
           payload: dict[str, Any] | None = None, db: Session | None = None) -> LedgerReceipt | None:
    """Append one receipt. Never raises: the ledger must not break the work it records."""
    decision, reason = (("accept", "info") if status == "info"
                        else compute_verdict(status, warnings=warnings, output_empty=output_empty,
                                             fallback_index=fallback_index))
    fields = {
        "schema_version": SCHEMA_VERSION,
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
        "event_type": event_type[:60],
        "dispatch_id": dispatch_id if dispatch_id is not None else current_dispatch.get(),
        "actor": actor[:100], "agent_id": agent_id, "provider": provider, "model": model,
        "status": status, "decision": decision, "reason": reason[:300],
        "input_tokens": input_tokens, "output_tokens": output_tokens,
        "duration_ms": None if duration_ms is None else int(duration_ms),
        "payload": json.loads(json.dumps(payload or {}, default=str)),
    }
    if db is not None:
        # Part of the caller's transaction: written only if and after it commits (a rolled-back
        # change leaves no receipt), and through the same single writer as everything else.
        pending = db.info.setdefault("ledger_pending", [])
        if not pending and not db.info.get("ledger_hooked"):
            event.listen(db, "after_commit", _flush_pending)
            event.listen(db, "after_rollback", lambda s: s.info.pop("ledger_pending", None))
            db.info["ledger_hooked"] = True
        pending.append(fields)
        return None
    return _write(fields)


def _flush_pending(db: Session) -> None:
    for fields in db.info.pop("ledger_pending", None) or []:
        _write(fields)


def _write(fields: dict[str, Any]) -> LedgerReceipt | None:
    """The single writer: read the chain head and append, in one short transaction, under a lock."""
    try:
        with _write_lock, session_scope() as s:
            r = _insert(s, fields)
            s.expunge(r)
            return r
    except Exception:  # noqa: BLE001
        log.exception("could not append ledger receipt %s", fields.get("event_type"))
        return None


def _insert(db: Session, fields: dict[str, Any]) -> LedgerReceipt:
    prev = db.scalar(select(LedgerReceipt.hash).order_by(LedgerReceipt.id.desc()).limit(1)) or GENESIS
    r = LedgerReceipt(**fields, prev_hash=prev, hash=_digest(fields, prev))
    db.add(r)
    db.flush()
    return r


# --------------------------------------------------------------------------- read / verify
@dataclass
class ChainReport:
    ok: bool
    checked: int
    first_bad_id: int | None = None
    problem: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "checked": self.checked, "first_bad_id": self.first_bad_id, "problem": self.problem}


def verify(db: Session, batch: int = 2000) -> ChainReport:
    """Recompute every hash in order. Reports the first receipt that was altered, removed or reordered."""
    prev, checked, last_id = GENESIS, 0, 0
    while True:
        rows = db.scalars(select(LedgerReceipt).where(LedgerReceipt.id > last_id)
                          .order_by(LedgerReceipt.id).limit(batch)).all()
        if not rows:
            return ChainReport(True, checked)
        for r in rows:
            if r.prev_hash != prev:
                return ChainReport(False, checked, r.id, "prev_hash does not match the receipt before it "
                                                         "(a receipt was removed or inserted)")
            if _digest(_row_fields(r), r.prev_hash) != r.hash:
                return ChainReport(False, checked, r.id, "content does not match its hash (receipt was edited)")
            prev, last_id = r.hash, r.id
            checked += 1


def receipt_dict(r: LedgerReceipt) -> dict[str, Any]:
    return {"id": r.id, "ts": r.ts, "event_type": r.event_type, "dispatch_id": r.dispatch_id, "actor": r.actor,
            "agent_id": r.agent_id, "provider": r.provider, "model": r.model, "status": r.status,
            "decision": r.decision, "reason": r.reason, "input_tokens": r.input_tokens,
            "output_tokens": r.output_tokens, "duration_ms": r.duration_ms, "payload": r.payload,
            "hash": r.hash, "prev_hash": r.prev_hash}


# --------------------------------------------------------------------------- seals (VNX chain epochs)
def seals_path():  # noqa: ANN201
    from hub.core.config import get_settings

    return get_settings().data_dir / "ledger-seals.ndjson"


def seal(db: Session) -> dict[str, Any] | None:
    """Write the chain head (last id, its hash, receipt count) to a file outside the database.

    The database alone cannot prove it was not rebuilt from scratch: someone with write access
    could recompute every hash. A seal kept elsewhere (copy it off the machine for real
    assurance) pins the history up to that point; ``verify_seals`` checks it still matches."""
    head = db.scalars(select(LedgerReceipt).order_by(LedgerReceipt.id.desc()).limit(1)).first()
    if head is None:
        return None
    path = seals_path()
    last = _read_seals(path)[-1:] or [None]
    if last[0] and last[0]["id"] == head.id:
        return last[0]  # nothing new since the previous seal
    count = db.scalar(select(func.count()).select_from(LedgerReceipt).where(LedgerReceipt.id <= head.id))
    entry = {"id": head.id, "hash": head.hash, "count": count,
             "sealed_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
        f.flush()
        os.fsync(f.fileno())
    return entry


def _read_seals(path) -> list[dict[str, Any]]:  # noqa: ANN001
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            out.append({"invalid": line[:80]})
    return out


def verify_seals(db: Session) -> dict[str, Any]:
    """Every seal must still match: same hash at that id, same number of receipts up to it."""
    seals = _read_seals(seals_path())
    for s in seals:
        if "invalid" in s:
            return {"ok": False, "seals": len(seals), "problem": f"unreadable seal line: {s['invalid']}"}
        r = db.get(LedgerReceipt, s["id"])
        if r is None or r.hash != s["hash"]:
            return {"ok": False, "seals": len(seals), "problem": f"receipt #{s['id']} no longer matches the seal "
                                                                   f"from {s['sealed_at']} (history was rewritten)"}
        n = db.scalar(select(func.count()).select_from(LedgerReceipt).where(LedgerReceipt.id <= s["id"]))
        if n != s["count"]:
            return {"ok": False, "seals": len(seals), "problem": f"{s['count'] - n} receipts before #{s['id']} "
                                                                   "are missing since they were sealed"}
    return {"ok": True, "seals": len(seals), "last": seals[-1] if seals else None}
