"""Experiment runtime: an isolated hub, model calls, resumable per-item results and a run manifest.

* **Isolated.** Each run gets its own hub data folder (``results/<run>/hub``): a fresh database, no
  cloud providers (only Ollama is discovered), secrets in memory. Your real hub and chats are untouched.
* **The real system.** Experiments drive the hub's own code (router, knowledge base, Training Center,
  smart router), started with the app's lifespan in this process's event loop.
* **Resumable.** Every finished item is appended to ``items.jsonl``; ``--resume`` skips those.
* **Reproducible.** ``manifest.json`` records machine, OS, Python, Ollama version, model digests,
  dataset hashes, the hub schema revision, the exact command line, seed and configuration.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
RESULTS = ROOT / "experiments" / "results"
OLLAMA = os.environ.get("OLLAMA_HOST_URL", "http://127.0.0.1:11434")


def prepare_env(run_dir: Path) -> None:
    """Point the hub at a private data folder. Must run before any ``hub`` module is imported."""
    if "hub" in sys.modules:
        raise RuntimeError("prepare_env must run before importing the hub")
    (run_dir / "hub").mkdir(parents=True, exist_ok=True)
    os.environ.update({
        "HUB_DATA_DIR": str(run_dir / "hub"),
        "HUB_SECRETS_BACKEND": "memory",          # never read or write the real keychain
        "HUB_DISCOVERY_PROBE_OPENAI_COMPAT": "0",  # Ollama only: no other local servers, no cloud
        "HUB_ENABLE_TEST_PROVIDER": "0",
    })
    sys.path.insert(0, str(ROOT / "backend"))


@contextlib.asynccontextmanager
async def hub_runtime(models: list[str], wait: float = 60.0) -> AsyncIterator[None]:
    """Start the hub (migrations, discovery, background loops) in this event loop; wait for ``models``."""
    from hub.main import create_app

    app = create_app()
    async with app.router.lifespan_context(app):
        from hub.providers import discovery

        await discovery.discover()
        deadline = time.monotonic() + wait
        while True:
            missing = sorted(set(models) - set(available_models()))
            if not missing:
                break
            if time.monotonic() > deadline:
                raise RuntimeError(f"models not available in Ollama: {', '.join(missing)} "
                                   f"(have: {', '.join(available_models()) or 'none'})")
            await asyncio.sleep(1)
            await discovery.discover()
        yield


def available_models() -> list[str]:
    from sqlalchemy import select

    from hub.database.engine import session_scope
    from hub.database.models import ModelRecord, Provider

    with session_scope() as db:
        return sorted(db.scalars(select(ModelRecord.name).join(Provider).where(
            Provider.kind == "ollama", ModelRecord.available.is_(True))))


# --------------------------------------------------------------------------- model calls
@dataclass
class Reply:
    text: str
    seconds: float
    output_tokens: int | None


async def ask(model: str, user: str, *, system: str = "", temperature: float = 0.0, json_mode: bool = False,
              max_tokens: int | None = None, purpose: str = "experiment") -> Reply:
    """One chat call through the hub's router (so it is logged in the run's own ledger)."""
    from sqlalchemy import select

    from hub.database.engine import session_scope
    from hub.database.models import Provider
    from hub.providers import router as model_router
    from hub.providers.base import ChatMessage, ChatOptions

    with session_scope() as db:
        pid = db.scalar(select(Provider.id).where(Provider.kind == "ollama").order_by(Provider.id))
        route = model_router.resolve(db, provider_id=pid, model=model)
    msgs = ([ChatMessage("system", system)] if system else []) + [ChatMessage("user", user)]
    t0 = time.perf_counter()
    res = await model_router.chat(route, msgs, ChatOptions(temperature=temperature, json_mode=json_mode,
                                                           max_tokens=max_tokens, think=False), purpose=purpose)
    return Reply(res.content, time.perf_counter() - t0, res.completion_tokens)


async def gather_limited(n: int, coros: list) -> list:  # noqa: ANN001
    sem = asyncio.Semaphore(max(1, n))

    async def one(c):  # noqa: ANN001, ANN202
        async with sem:
            return await c

    return await asyncio.gather(*(one(c) for c in coros))


# --------------------------------------------------------------------------- results
class Recorder:
    """Append-only per-item results; ``done`` holds keys already recorded (for --resume)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: list[dict[str, Any]] = []
        if path.exists():
            self.rows = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        self.done = {r["key"] for r in self.rows}

    def add(self, key: str, **row: Any) -> dict[str, Any]:
        row = {"key": key, **row}
        with open(self.path, "a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        self.rows.append(row)
        self.done.add(key)
        return row

    def where(self, **match: Any) -> list[dict[str, Any]]:
        return [r for r in self.rows if all(r.get(k) == v for k, v in match.items())]


def new_run_dir(name: str, resume: str | None) -> Path:
    if resume:
        d = Path(resume)
        if not d.is_absolute():
            d = RESULTS / resume
        if not d.is_dir():
            raise SystemExit(f"no such run to resume: {d}")
        return d
    d = RESULTS / f"{name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    d.mkdir(parents=True)
    return d


def _cmd(*argv: str) -> str:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def ollama_info(models: list[str]) -> dict[str, Any]:
    import httpx

    out: dict[str, Any] = {}
    try:
        out["server_version"] = httpx.get(f"{OLLAMA}/api/version", timeout=5).json().get("version")
        tags = {m["name"]: m for m in httpx.get(f"{OLLAMA}/api/tags", timeout=5).json().get("models", [])}
        out["models"] = {m: {k: tags[m].get(k) for k in ("digest", "size", "details")} for m in models if m in tags}
    except Exception as exc:  # noqa: BLE001
        out["error"] = str(exc)
    return out


def write_manifest(run_dir: Path, experiment: str, config: dict[str, Any], models: list[str],
                   datasets: dict[str, Any]) -> None:
    from hub.database.engine import schema_revisions

    path = run_dir / "manifest.json"
    old = json.loads(path.read_text()) if path.exists() else {}
    mem = _cmd("sysctl", "-n", "hw.memsize")
    manifest = {
        "experiment": experiment, "config": config, "datasets": datasets,
        "command": " ".join(sys.argv), "started_at": old.get("started_at") or datetime.now(timezone.utc).isoformat(),
        "resumed_at": [*old.get("resumed_at", []), datetime.now(timezone.utc).isoformat()] if old else [],
        "machine": {"model": _cmd("sysctl", "-n", "hw.model"), "chip": _cmd("sysctl", "-n", "machdep.cpu.brand_string"),
                    "memory_gb": round(int(mem) / 2**30, 1) if mem.isdigit() else None,
                    "os": platform.platform(), "python": platform.python_version()},
        "ollama": ollama_info(models),
        "hub": {"schema": schema_revisions()},
        "mlx_lm": _pkg_version("mlx-lm"),
    }
    path.write_text(json.dumps(manifest, indent=2, default=str))


def _pkg_version(name: str) -> str | None:
    try:
        from importlib.metadata import version

        return version(name)
    except Exception:  # noqa: BLE001
        return None


def write_summary(run_dir: Path, summary: dict[str, Any], markdown: str) -> None:
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2, default=str))
    (run_dir / "summary.md").write_text(markdown)
    print(markdown)
    print(f"\nResults: {run_dir}")


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)
