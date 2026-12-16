"""FastAPI application factory and lifecycle."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from starlette.middleware.trustedhost import TrustedHostMiddleware

import hub
from hub.agents.service import seed_default_agent, seed_mind_agent
from hub.auth import service as auth_service
from hub.api import (
    routes_agents,
    routes_auth,
    routes_commands,
    routes_data,
    routes_autopilot,
    routes_knowledge,
    routes_training,
    routes_subscriptions,
    routes_recruit,
    routes_labs,
    routes_mind,
    routes_skills,
    routes_gateway,
    routes_chat,
    routes_memory,
    routes_orchestrator,
    routes_providers,
    routes_system,
    routes_tasks,
    routes_tools,
)
from hub.database import dispatch as dispatches
from hub.knowledge import service as knowledge_service
from hub.training import service as training_service
from hub.core.audit import audit
from hub.core.config import get_settings
from hub.core.events import bus
from hub.core.settings_store import get_setting
from hub.database.models import PermissionPolicy
from hub.database.session import init_engine, run_migrations, session_scope
from hub.governance.policy import DEFAULT_ALLOWED_COMMANDS
from hub.labs import service as lab_service
from hub.mind import service as mind_service
from hub.orchestration.engine import manager
from hub.providers import discovery
from hub.tools.registry import sync_definitions

log = logging.getLogger("hub")

# Reachable without a login session (everything else under /api needs one once an account exists).
PUBLIC_API_PATHS = {"/api/health", "/api/auth/status", "/api/auth/setup", "/api/auth/login", "/api/auth/logout"}


def bootstrap() -> list[int]:
    """Migrate, sync tool definitions, seed defaults, recover interrupted tasks."""
    init_engine()
    run_migrations()
    with session_scope() as db:
        sync_definitions(db)
        seed_default_agent(db)
        seed_mind_agent(db)
        has_commands = db.scalar(select(PermissionPolicy).where(PermissionPolicy.kind == "command"))
        if has_commands is None:
            for c in DEFAULT_ALLOWED_COMMANDS:
                db.add(PermissionPolicy(kind="command", value=c))
    mind_service.recover_on_startup()
    lab_service.recover_on_startup()
    training_service.recover_on_startup()
    knowledge_service.recover_on_startup()
    dispatches.recover_on_startup()
    return manager.recover_on_startup()


async def maintenance_loop(stop: asyncio.Event, tick: float = 60.0) -> None:
    """Background upkeep, once a minute:
    - reconcile dispatches (expired leases become stalled, VNX-style)
    - embed new memories and knowledge passages for semantic search
    - every 5 minutes: rescan watched knowledge folders that are due
    - Autopilot (when on): hourly trial checks, the daily improvement cycle
    - every hour: seal the receipt ledger
    - when due: scheduled database backup
    """
    from hub.database import maintenance
    from hub.autopilot import service as autopilot
    from hub.memory import semantic

    log = logging.getLogger("hub")
    n = 0
    rescan: asyncio.Task | None = None
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=tick)
            break
        except asyncio.TimeoutError:
            pass
        n += 1
        jobs = [("reconcile", _reconcile), ("semantic index", semantic.index_pending),
                ("knowledge embeddings", knowledge_service.index_pending), ("autopilot", autopilot.tick)]
        if n % 5 == 1 and (rescan is None or rescan.done()):
            # watched folders not scanned for RESCAN_MINUTES; runs beside the loop (big folders take a while)
            rescan = asyncio.create_task(asyncio.to_thread(knowledge_service.rescan_all_due))
        for name, job in jobs:
            try:
                await job() if asyncio.iscoroutinefunction(job) else await asyncio.to_thread(job)
            except Exception:  # noqa: BLE001
                log.exception("%s failed", name)
        try:
            if n % 60 == 0:
                await asyncio.to_thread(_seal)
            if n % 10 == 1 and await asyncio.to_thread(maintenance.auto_backup_due):
                path = await asyncio.to_thread(maintenance.backup, "auto")
                audit("system", "backup", f"scheduled backup {path.name}")
        except Exception:  # noqa: BLE001
            log.exception("scheduled seal/backup failed")


def _reconcile() -> None:
    with session_scope() as db:
        dispatches.reconcile(db)


def _seal() -> None:
    from hub.database import ledger

    with session_scope() as db:
        ledger.seal(db)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    bus.bind_loop(asyncio.get_running_loop())
    resumable = bootstrap()
    audit("system", "startup", f"Local AI Hub {hub.__version__} started on {settings.host}:{settings.port}")
    stop = asyncio.Event()
    background: list[asyncio.Task] = []
    if settings.background_tasks:
        background.append(asyncio.create_task(maintenance_loop(stop)))
        if settings.discovery_enabled:
            background.append(asyncio.create_task(discovery.discover()))
            background.append(asyncio.create_task(discovery.health_loop(stop)))
        if resumable and get_setting("auto_resume_tasks"):
            for tid in resumable:
                manager.resume(tid)
    yield
    stop.set()
    await manager.shutdown()
    await mind_service.shutdown()
    await lab_service.shutdown()
    await training_service.shutdown()
    for t in background:
        t.cancel()
    await asyncio.gather(*background, return_exceptions=True)
    try:
        _seal()  # pin the chain head on a clean stop
    except Exception:  # noqa: BLE001
        logging.getLogger("hub").exception("ledger seal on shutdown failed")
    audit("system", "shutdown", "Local AI Hub stopped")


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Local AI Hub", version=hub.__version__, lifespan=lifespan)

    # DNS-rebinding protection: only accept requests addressed to localhost.
    app.add_middleware(TrustedHostMiddleware,
                       allowed_hosts=["127.0.0.1", "localhost", "[::1]", "testserver", *settings.extra_hosts])
    app.add_middleware(CORSMiddleware, allow_origins=settings.allowed_origins, allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"], allow_headers=["Content-Type"])

    @app.middleware("http")
    async def origin_guard(request: Request, call_next):
        # Block cross-site state changes from arbitrary web pages (CSRF against localhost).
        # /v1 (gateway) uses bearer API keys, not ambient credentials, so CSRF does not apply.
        if request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith("/v1/"):
            origin = request.headers.get("origin")
            if origin and origin not in settings.allowed_origins:
                audit("security", "origin_blocked", f"blocked {request.method} {request.url.path} "
                      f"from origin {origin}", level="warning")
                return JSONResponse({"detail": "origin not allowed"}, status_code=403)
        return await call_next(request)

    @app.middleware("http")
    async def login_guard(request: Request, call_next):
        # Once an account exists, every /api route except login/setup needs a session cookie.
        # (/v1 uses API keys instead.) Registered after origin_guard, so it runs first.
        path = request.url.path
        request.state.user = None
        if path.startswith("/api/") and path not in PUBLIC_API_PATHS:
            with session_scope() as db:
                if auth_service.auth_enabled(db):
                    user = auth_service.session_user(db, request.cookies.get(auth_service.COOKIE))
                    if user is None:
                        return JSONResponse({"detail": "login required"}, status_code=401)
                    db.expunge(user)
                    request.state.user = user
        return await call_next(request)

    routes_gateway.install(app)
    for r in (routes_auth, routes_data, routes_autopilot, routes_knowledge, routes_training, routes_commands, routes_subscriptions, routes_recruit, routes_labs, routes_mind, routes_skills, routes_orchestrator, routes_providers, routes_chat, routes_agents, routes_tasks, routes_memory, routes_tools,
              routes_system):
        app.include_router(r.router)

    dist = settings.frontend_dist or (Path(__file__).resolve().parents[2] / "apps" / "frontend" / "out")
    if dist.is_dir():
        app.mount("/_next", StaticFiles(directory=dist / "_next"), name="next-static")

        @app.get("/{path:path}", include_in_schema=False)
        async def spa(path: str):
            if path.startswith(("api/", "v1/")):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
            root = dist.resolve()
            for candidate in (root / path, root / f"{path}.html", root / path / "index.html"):
                c = candidate.resolve()
                if c.is_file() and root in c.parents:
                    return FileResponse(c)
            return FileResponse(root / "index.html")

    return app


app = create_app()
