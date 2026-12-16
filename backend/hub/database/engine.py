"""Database engine, sessions and migrations.

Rebuilt data layer (v0.3). SQLite in WAL mode, tuned for one local process with many short
transactions. Every schema change is an Alembic migration; before a migration touches an
existing database file, a consistent online backup is taken first (see ``maintenance.backup``).
"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from hub.core.config import get_settings

log = logging.getLogger("hub.database")

_engine: Engine | None = None
_SessionLocal: sessionmaker[Session] | None = None

BACKEND_DIR = Path(__file__).resolve().parents[2]

# Applied to every new SQLite connection.
#  foreign_keys  : enforce ON DELETE CASCADE / SET NULL (off by default in SQLite)
#  journal_mode  : WAL lets readers run while one writer commits
#  synchronous   : NORMAL is durable against app crashes in WAL mode and much faster than FULL
#  busy_timeout  : wait for a lock instead of failing at once
#  temp_store    : sorts and temporary indexes in memory
_PRAGMAS = (
    "PRAGMA foreign_keys=ON",
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=5000",
    "PRAGMA temp_store=MEMORY",
)


def _sqlite_pragmas(dbapi_conn, _record) -> None:  # noqa: ANN001
    cur = dbapi_conn.cursor()
    for p in _PRAGMAS:
        cur.execute(p)
    cur.close()


def sqlite_path(url: str | None = None) -> Path | None:
    """The database file behind a sqlite:/// URL, or None for other databases."""
    url = url or get_settings().resolved_database_url
    if url.startswith("sqlite:///") and ":memory:" not in url:
        return Path(url.removeprefix("sqlite:///"))
    return None


def init_engine(url: str | None = None) -> Engine:
    global _engine, _SessionLocal
    url = url or get_settings().resolved_database_url
    path = sqlite_path(url)
    if path is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
    if _engine is not None:
        _engine.dispose()
    is_sqlite = url.startswith("sqlite")
    _engine = create_engine(url, connect_args={"check_same_thread": False} if is_sqlite else {}, future=True)
    if is_sqlite:
        event.listen(_engine, "connect", _sqlite_pragmas)
    _SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False)
    return _engine


def get_engine() -> Engine:
    if _engine is None:
        init_engine()
    assert _engine is not None
    return _engine


def SessionLocal() -> Session:  # noqa: N802 - factory naming
    if _SessionLocal is None:
        init_engine()
    assert _SessionLocal is not None
    return _SessionLocal()


@contextmanager
def session_scope() -> Iterator[Session]:
    """A unit of work: commits on success, rolls back on any exception."""
    s = SessionLocal()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency. Routes commit explicitly; anything left open is rolled back."""
    s = SessionLocal()
    try:
        yield s
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


# --------------------------------------------------------------------------- migrations
def _alembic_config():
    from alembic.config import Config

    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.attributes["engine"] = get_engine()
    return cfg


def schema_revisions() -> tuple[str | None, str | None]:
    """(revision the database is at, newest revision in the code)."""
    from alembic.runtime.migration import MigrationContext
    from alembic.script import ScriptDirectory

    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()
    with get_engine().connect() as conn:
        current = MigrationContext.configure(conn).get_current_revision()
    return current, head


def run_migrations(backup_first: bool = True) -> str | None:
    """Upgrade to the newest schema. Returns the path of the pre-migration backup, if one was made."""
    from alembic import command

    backup_path = None
    current, head = schema_revisions()
    path = sqlite_path(str(get_engine().url))
    if backup_first and current is not None and current != head and path is not None and path.exists():
        from hub.database import maintenance

        backup_path = str(maintenance.backup(label=f"pre-migrate-{current}-to-{head}"))
        log.info("schema %s -> %s; backup written to %s", current, head, backup_path)
    command.upgrade(_alembic_config(), "head")
    return backup_path
