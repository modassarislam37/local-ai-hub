"""Backups, integrity checks, index repair, tuning and the ``doctor`` report."""
from __future__ import annotations

import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, text

from hub.core.config import get_settings
from hub.core.timeutil import utcnow
from hub.database import dispatch as dispatches
from hub.database import ledger
from hub.database.engine import get_engine, schema_revisions, session_scope, sqlite_path
from hub.database.models import Dispatch, Provider, Task, UserSession

FTS_TABLES = {"message_fts": "messages", "memory_fts": "memory_records", "knowledge_fts": "knowledge_chunks"}
KEEP_BACKUPS = 10


# --------------------------------------------------------------------------- backup
def backup_dir() -> Path:
    d = get_settings().data_dir / "backups"
    d.mkdir(parents=True, exist_ok=True)
    return d


def backup(label: str = "manual", keep: int | None = None) -> Path:
    """A consistent copy taken with SQLite's online backup API (safe while the hub is running,
    includes what is still in the WAL). Keeps the newest ``keep`` backups."""
    src_path = sqlite_path(str(get_engine().url))
    if src_path is None:
        raise RuntimeError("backups are only supported for SQLite databases")
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "-" for ch in label)[:60]
    dest = backup_dir() / f"hub-{utcnow():%Y%m%d-%H%M%S-%f}-{safe}.db"
    src, dst = sqlite3.connect(src_path), sqlite3.connect(dest)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    for old in sorted(backup_dir().glob("hub-*.db"), reverse=True)[keep or _keep():]:
        old.unlink(missing_ok=True)
    return dest


def restore(name: str) -> dict[str, Any]:
    """Replace the live database with a backup. A backup of the current state is taken first,
    the schema is then upgraded if the backup is older, and the ledger seals are archived (the
    restored history legitimately differs from what they pinned) and a fresh seal is written."""
    from hub.database.engine import run_migrations

    match = next((p for p in backup_dir().glob("hub-*.db") if p.name == name), None)
    if match is None:  # only names from list_backups(): no paths, no traversal
        raise FileNotFoundError(f"no backup called {name!r}")
    probe = sqlite3.connect(f"file:{match}?mode=ro", uri=True)
    try:
        if probe.execute("PRAGMA quick_check").fetchone()[0] != "ok":
            raise ValueError(f"backup {name} fails its integrity check; not restoring it")
    finally:
        probe.close()
    safety = backup("pre-restore", keep=max(KEEP_BACKUPS, _keep()) + 1)
    live = sqlite_path(str(get_engine().url))
    get_engine().dispose()  # close pooled connections before overwriting the file's pages
    src, dst = sqlite3.connect(f"file:{match}?mode=ro", uri=True), sqlite3.connect(live, timeout=30)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    get_engine().dispose()
    run_migrations(backup_first=False)
    seals = ledger.seals_path()
    archived = None
    if seals.exists():
        archived = seals.with_name(f"ledger-seals.before-restore-{utcnow():%Y%m%d-%H%M%S}.ndjson")
        seals.rename(archived)
    with session_scope() as db:
        new_seal = ledger.seal(db)
    ledger.append("data.restored", status="info", payload={"from": name, "safety_backup": safety.name})
    return {"restored": name, "safety_backup": safety.name, "archived_seals": archived.name if archived else None,
            "seal": new_seal}


def _keep() -> int:
    from hub.core.settings_store import get_setting

    try:
        return max(1, int(get_setting("backup_keep") or KEEP_BACKUPS))
    except Exception:  # noqa: BLE001 - settings table may not exist yet (pre-migration)
        return KEEP_BACKUPS


def auto_backup_due(now=None) -> bool:  # noqa: ANN001
    from hub.core.settings_store import get_setting

    hours = int(get_setting("backup_interval_hours") or 0)
    if hours <= 0:
        return False
    autos = sorted(backup_dir().glob("hub-*-auto.db"))
    if not autos:
        return True
    age = (now or utcnow()).timestamp() - autos[-1].stat().st_mtime
    return age >= hours * 3600


def list_backups() -> list[dict[str, Any]]:
    return [{"name": p.name, "bytes": p.stat().st_size} for p in sorted(backup_dir().glob("hub-*.db"), reverse=True)]


# --------------------------------------------------------------------------- repair / tune
def rebuild_search_index() -> dict[str, int]:
    """Rebuild the full-text indexes from their tables (fixes search that misses or shows stale rows)."""
    with get_engine().begin() as conn:
        for fts in FTS_TABLES:
            conn.execute(text(f"INSERT INTO {fts}({fts}) VALUES ('rebuild')"))
        return {fts: conn.execute(text(f"SELECT COUNT(*) FROM {src}")).scalar_one()
                for fts, src in FTS_TABLES.items()}


def optimize() -> dict[str, Any]:
    """Refresh planner statistics, merge FTS segments and fold the WAL back into the database file."""
    with get_engine().begin() as conn:
        for fts in FTS_TABLES:
            conn.execute(text(f"INSERT INTO {fts}({fts}) VALUES ('optimize')"))
        conn.execute(text("PRAGMA optimize"))
    with get_engine().connect() as conn:
        busy, log_frames, done = conn.execute(text("PRAGMA wal_checkpoint(TRUNCATE)")).one()
    return {"wal_checkpoint": {"busy": busy, "log_frames": log_frames, "checkpointed": done}, **size()}


def prune(*, audit_days: int | None = None) -> dict[str, int]:
    """Delete expired login sessions, and optionally audit log entries older than ``audit_days``.
    The receipt ledger is never pruned (it is append-only by design)."""
    out = {}
    with session_scope() as db:
        out["expired_sessions"] = db.query(UserSession).filter(UserSession.expires_at < utcnow()).delete()
        if audit_days:
            out["audit_logs"] = db.execute(text("DELETE FROM audit_logs WHERE ts < :cut"),
                                           {"cut": utcnow() - timedelta(days=audit_days)}).rowcount
    return out


def size() -> dict[str, int]:
    p = sqlite_path(str(get_engine().url))
    if p is None or not p.exists():
        return {}
    wal = p.with_name(p.name + "-wal")
    return {"db_bytes": p.stat().st_size, "wal_bytes": wal.stat().st_size if wal.exists() else 0}


# --------------------------------------------------------------------------- doctor
def _check(name: str, ok: bool | None, detail: str, fix: str = "") -> dict[str, Any]:
    return {"check": name, "status": "ok" if ok else "warn" if ok is None else "fail", "detail": detail,
            **({"fix": fix} if fix and not ok else {})}


def doctor(full: bool = False) -> dict[str, Any]:
    """Health report for the data layer. ``full`` runs the slower whole-file integrity check."""
    checks: list[dict[str, Any]] = []
    engine = get_engine()

    current, head = schema_revisions()
    checks.append(_check("schema", current == head, f"database at {current}, code at {head}",
                         "start the hub (migrations run on start) or run: python -m hub doctor --migrate"))

    with engine.connect() as conn:
        res = [r[0] for r in conn.execute(text(f"PRAGMA {'integrity_check' if full else 'quick_check'}"))]
        checks.append(_check("integrity", res == ["ok"], "; ".join(res[:5]),
                             "restore the newest backup from " + str(backup_dir())))
        fk = conn.execute(text("PRAGMA foreign_key_check")).fetchall()
        checks.append(_check("foreign_keys", not fk, f"{len(fk)} rows point at missing parents" if fk
                             else "every reference resolves"))
        for fts, src in FTS_TABLES.items():
            try:
                conn.execute(text(f"INSERT INTO {fts}({fts}, rank) VALUES ('integrity-check', 1)"))
                checks.append(_check(f"search_index:{src}", True, "consistent with its table"))
            except Exception as exc:  # noqa: BLE001
                checks.append(_check(f"search_index:{src}", False, str(exc).splitlines()[0],
                                     "python -m hub doctor --fix (rebuilds the search index)"))
        conn.rollback()

    if current != head:
        checks.append(_check("ledger_chain", None, "skipped until the schema is upgraded"))
    with session_scope() as db:
        if current == head:
            _orchestration_checks(db, checks)
        waiting = db.scalar(select(func.count()).select_from(Task).where(Task.status == "awaiting_approval")) or 0
        checks.append(_check("approvals", None if waiting else True,
                             f"{waiting} tasks waiting for your approval" if waiting else "nothing waiting"))
        provs = db.scalars(select(Provider).where(Provider.enabled.is_(True))).all()
        online = [p.name for p in provs if p.status == "online"]
        checks.append(_check("providers", True if online else None,
                             f"online: {', '.join(online)}" if online else "no provider online at the last check"))
    return _finish(checks)


def _orchestration_checks(db, checks: list[dict[str, Any]]) -> None:  # noqa: ANN001
    chain = ledger.verify(db)
    checks.append(_check("ledger_chain", chain.ok, f"{chain.checked} receipts verified" if chain.ok
                         else f"receipt #{chain.first_bad_id}: {chain.problem}"))
    seals = ledger.verify_seals(db)
    empty = chain.checked == 0
    checks.append(_check("ledger_seals", seals["ok"] if seals["seals"] else (True if empty else None),
                         (f"{seals['seals']} seals match" if seals["ok"] else seals["problem"]) if seals["seals"]
                         else "nothing to seal yet" if empty
                         else "no seal yet (one is written every hour while the hub runs)",
                         "python -m hub doctor --fix (writes a seal)"))
    stuck = db.scalar(select(func.count()).select_from(Dispatch).where(
        Dispatch.state == "running", Dispatch.lease_expires_at < utcnow())) or 0
    stalled = db.scalar(select(func.count()).select_from(Dispatch).where(Dispatch.state == "stalled")) or 0
    checks.append(_check("dispatches", None if (stuck or stalled) else True,
                         f"{stuck} running past their lease, {stalled} stalled" if (stuck or stalled)
                         else "no stuck work", "python -m hub doctor --fix (marks expired leases stalled)"))


def _finish(checks: list[dict[str, Any]]) -> dict[str, Any]:
    sz = size()
    if sz:
        big_wal = sz["wal_bytes"] > 64 * 1024 * 1024
        checks.append(_check("storage", None if big_wal else True,
                             f"db {sz['db_bytes'] / 1e6:.1f} MB, wal {sz['wal_bytes'] / 1e6:.1f} MB",
                             "python -m hub doctor --fix (checkpoints the WAL)"))
    backups = list_backups()
    checks.append(_check("backups", True if backups else None,
                         f"{len(backups)} in {backup_dir()}" if backups else "no backups yet",
                         "python -m hub doctor --backup"))
    worst = "fail" if any(c["status"] == "fail" for c in checks) else (
        "warn" if any(c["status"] == "warn" for c in checks) else "ok")
    return {"status": worst, "checks": checks}


def fix() -> dict[str, Any]:
    """Safe automatic repairs: reconcile leases, rebuild search indexes, checkpoint the WAL, prune sessions."""
    current, head = schema_revisions()
    if current != head:
        rec: dict[str, Any] = {"skipped": "schema not upgraded yet"}
    else:
        with session_scope() as db:
            rec = dispatches.reconcile(db)
        with session_scope() as db:
            rec["seal"] = ledger.seal(db)
    return {"reconcile": rec, "search_index": rebuild_search_index(), "optimize": optimize(), "prune": prune()}
