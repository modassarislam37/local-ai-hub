"""The Local Mind: one shared brain you build on purpose from your isolated APIs.

* **Merge** copies (never moves) an API's or conversation's data into the Mind: memories become
  Mind knowledge (``source='mind'``, kind ``knowledge``) and user/assistant exchanges become
  training examples. The API keeps its own data and stays isolated from every other API.
* **Distill** asks a local model to turn merged exchanges into short, durable knowledge facts.
* **Export** writes a chat-format JSONL dataset (train/valid split) for fine-tuning.
* **Fine-tune** runs LoRA training with Apple's ``mlx-lm`` when it is installed, optionally fuses
  the adapter and imports the result into Ollama. Nothing is uploaded anywhere.

Mind knowledge is visible to hub chats and tasks (it is global), and to an API only when that
API has "use Mind" switched on (read-only).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import shutil
import sys
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from hub.core.audit import audit
from hub.core.config import get_settings
from hub.core.events import bus
from hub.core.settings_store import get_setting
from hub.core.timeutil import utcnow
from hub.database.models import (
    ApiKey,
    Conversation,
    MemoryRecord,
    MindExample,
    MindJob,
    MindMerge,
)
from hub.database.session import session_scope
from hub.memory import service as memory
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError

_RUNNING: dict[int, asyncio.Task] = {}
_PROCS: dict[int, asyncio.subprocess.Process] = {}


def mind_dir() -> Path:
    d = get_settings().data_dir / "mind"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(p.strip() for p in parts).encode()).hexdigest()


# =========================================================================== merge
def _add_knowledge(db: Session, content: str, title: str = "", tags: list[str] | None = None,
                   importance: int = 2) -> MemoryRecord | None:
    content = content.strip()
    if not content:
        return None
    exists = db.scalar(select(MemoryRecord.id).where(MemoryRecord.source == memory.MIND_SOURCE,
                                                     MemoryRecord.content == content))
    if exists is not None:
        return None
    return memory.add_memory(db, kind="knowledge", content=content, title=title, tags=tags or [],
                             importance=importance, source=memory.MIND_SOURCE)


def _exchanges(conv: Conversation) -> list[tuple[str, str]]:
    msgs = [m for m in conv.messages if m.role in ("user", "assistant") and m.status == "complete"]
    pairs = []
    for a, b in zip(msgs, msgs[1:]):
        if a.role == "user" and b.role == "assistant" and a.content.strip() and b.content.strip():
            pairs.append((a.content, b.content))
    return pairs


def _add_examples(db: Session, conv: Conversation, source_type: str, source_id: int, label: str) -> int:
    n = 0
    for prompt, response in _exchanges(conv):
        h = _hash(prompt, response)
        if db.scalar(select(MindExample.id).where(MindExample.content_hash == h)) is not None:
            continue
        db.add(MindExample(prompt=prompt, response=response, source_type=source_type, source_id=source_id,
                           source_label=label[:200], content_hash=h))
        db.flush()
        n += 1
    return n


def merge_api(db: Session, key: ApiKey, include_memories: bool = True,
              include_conversations: bool = True) -> dict[str, Any]:
    mem_n = ex_n = 0
    if include_memories:
        for r in db.scalars(select(MemoryRecord).where(MemoryRecord.api_key_id == key.id)):
            if _add_knowledge(db, r.content, r.title, [*(r.tags or []), f"api:{key.name}"], r.importance):
                mem_n += 1
    if include_conversations:
        for c in db.scalars(select(Conversation).where(Conversation.api_key_id == key.id)):
            ex_n += _add_examples(db, c, "api", key.id, f"API {key.name}")
    db.add(MindMerge(source_type="api", source_id=key.id, source_label=f"API {key.name}",
                     memories_added=mem_n, examples_added=ex_n))
    audit("memory", "mind_merge", f"merged API '{key.name}' into the Local Mind: {mem_n} memories, "
          f"{ex_n} examples", details={"api_key_id": key.id}, db=db)
    return {"source": f"API {key.name}", "memories_added": mem_n, "examples_added": ex_n}


def merge_conversation(db: Session, conv: Conversation) -> dict[str, Any]:
    if conv.api_key_id is not None:
        raise ValueError("this conversation belongs to an API; merge the API instead")
    ex_n = _add_examples(db, conv, "conversation", conv.id, f"Chat: {conv.title}")
    db.add(MindMerge(source_type="conversation", source_id=conv.id, source_label=f"Chat: {conv.title}"[:200],
                     memories_added=0, examples_added=ex_n))
    return {"source": f"Chat: {conv.title}", "memories_added": 0, "examples_added": ex_n}


def stats(db: Session) -> dict[str, Any]:
    def count(stmt) -> int:
        return db.scalar(stmt) or 0
    knowledge = count(select(func.count()).select_from(MemoryRecord)
                      .where(MemoryRecord.source == memory.MIND_SOURCE))
    examples = count(select(func.count()).select_from(MindExample))
    undistilled = count(select(func.count()).select_from(MindExample).where(MindExample.distilled.is_(False)))
    merges = [{"id": m.id, "source_type": m.source_type, "source_id": m.source_id, "source": m.source_label,
               "memories_added": m.memories_added, "examples_added": m.examples_added,
               "created_at": m.created_at.isoformat()}
              for m in db.scalars(select(MindMerge).order_by(MindMerge.id.desc()).limit(50))]
    return {"knowledge": knowledge, "examples": examples, "undistilled": undistilled, "merges": merges,
            "mlx_available": _mlx_available_cached(), "python": _python()}


# =========================================================================== jobs
def job_dict(j: MindJob, with_log: bool = False) -> dict[str, Any]:
    d = {"id": j.id, "kind": j.kind, "status": j.status, "params": j.params, "result": j.result,
         "created_at": j.created_at.isoformat(),
         "finished_at": j.finished_at.isoformat() if j.finished_at else None}
    if with_log:
        d["log"] = j.log
    return d


def _log(job_id: int, line: str) -> None:
    with session_scope() as db:
        j = db.get(MindJob, job_id)
        if j is not None:
            j.log = (j.log + line.rstrip() + "\n")[-200_000:]
    bus.publish("mind.job", {"id": job_id, "line": line.rstrip()[:500]})


def _finish(job_id: int, status: str, result: dict[str, Any] | None = None) -> None:
    with session_scope() as db:
        j = db.get(MindJob, job_id)
        if j is not None:
            j.status = status
            j.result = {**(j.result or {}), **(result or {})}
            j.finished_at = utcnow()
    bus.publish("mind.job", {"id": job_id, "status": status})


def start_job(kind: str, params: dict[str, Any]) -> int:
    with session_scope() as db:
        busy = db.scalar(select(MindJob).where(MindJob.status == "running"))
        if busy is not None:
            raise RuntimeError(f"Mind job #{busy.id} ({busy.kind}) is still running")
        j = MindJob(kind=kind, status="running", params=params, log="", result={})
        db.add(j)
        db.flush()
        job_id = j.id
    runner = {"distill": _run_distill, "export": _run_export, "finetune": _run_finetune}[kind]

    async def wrapped():
        try:
            await runner(job_id, params)
        except asyncio.CancelledError:
            _log(job_id, "Cancelled.")
            _finish(job_id, "cancelled")
        except Exception as exc:  # noqa: BLE001
            _log(job_id, f"Failed: {type(exc).__name__}: {exc}")
            _finish(job_id, "failed", {"error": str(exc)})
        finally:
            _RUNNING.pop(job_id, None)
            _PROCS.pop(job_id, None)

    _RUNNING[job_id] = asyncio.get_running_loop().create_task(wrapped())
    bus.publish("mind.job", {"id": job_id, "status": "running"})
    return job_id


async def cancel_job(job_id: int) -> bool:
    proc = _PROCS.get(job_id)
    if proc is not None and proc.returncode is None:
        proc.kill()
    t = _RUNNING.get(job_id)
    if t is None:
        return False
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    return True


def recover_on_startup() -> None:
    with session_scope() as db:
        for j in db.scalars(select(MindJob).where(MindJob.status == "running")):
            j.status = "failed"
            j.log += "Interrupted: the hub stopped while this job was running.\n"
            j.finished_at = utcnow()


async def shutdown() -> None:
    for jid in list(_RUNNING):
        await cancel_job(jid)


# --------------------------------------------------------------------------- distill
DISTILL_PROMPT = """You turn conversations into durable knowledge for a personal knowledge base.
From the exchanges below, extract facts worth remembering long-term: facts about the user, their
projects, decisions, preferences, and reusable answers. Skip small talk and anything temporary.
Each fact must stand alone (no "the user said above"). At most 8 facts.
Reply with ONLY JSON: {"facts": [{"title": "<3-8 words>", "content": "<one or two sentences>", "importance": 1-5}]}"""


async def _run_distill(job_id: int, params: dict[str, Any]) -> None:
    from hub.orchestration.engine import parse_json_object

    batch = int(params.get("batch_size") or 6)
    with session_scope() as db:
        route = model_router.resolve(db, provider_id=params.get("provider_id"), model=params.get("model"),
                                     allow_cloud=bool(params.get("allow_cloud")))
        ids = list(db.scalars(select(MindExample.id).where(MindExample.distilled.is_(False))
                              .order_by(MindExample.id)))
    _log(job_id, f"Distilling {len(ids)} exchanges with {route.label} in batches of {batch}.")
    added = failed = 0
    for i in range(0, len(ids), batch):
        chunk = ids[i:i + batch]
        with session_scope() as db:
            exs = [db.get(MindExample, x) for x in chunk]
            transcript = "\n\n".join(f"### Exchange {n + 1} (from {e.source_label})\nUser: {e.prompt[:3000]}\n"
                                     f"Assistant: {e.response[:3000]}" for n, e in enumerate(exs) if e)
        try:
            res = await model_router.chat(route, [ChatMessage("system", DISTILL_PROMPT),
                                                  ChatMessage("user", transcript)],
                                          ChatOptions(temperature=0.1, json_mode=True, think=False),
                                          purpose="mind:distill")
            facts = parse_json_object(res.content).get("facts") or []
        except (ProviderError, ValueError) as exc:
            failed += 1
            _log(job_id, f"Batch {i // batch + 1}: skipped ({exc}).")
            continue
        n = 0
        with session_scope() as db:
            for f in facts[:8]:
                if not isinstance(f, dict):
                    continue
                imp = f.get("importance")
                rec = _add_knowledge(db, str(f.get("content") or ""), str(f.get("title") or "")[:300],
                                     ["distilled"], int(imp) if isinstance(imp, int) and 1 <= imp <= 5 else 2)
                n += rec is not None
            for x in chunk:
                e = db.get(MindExample, x)
                if e is not None:
                    e.distilled = True
        added += n
        _log(job_id, f"Batch {i // batch + 1}/{(len(ids) + batch - 1) // batch}: +{n} facts.")
    _log(job_id, f"Done: {added} new knowledge facts; {failed} batch(es) skipped.")
    _finish(job_id, "completed", {"facts_added": added, "batches_failed": failed, "model": route.label})


# --------------------------------------------------------------------------- export
def build_dataset(out_dir: Path, include_knowledge: bool = True, seed: int = 7) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    with session_scope() as db:
        for e in db.scalars(select(MindExample).order_by(MindExample.id)):
            rows.append({"messages": [{"role": "user", "content": e.prompt},
                                      {"role": "assistant", "content": e.response}]})
        if include_knowledge:
            for r in db.scalars(select(MemoryRecord).where(MemoryRecord.source == memory.MIND_SOURCE)):
                if r.title:
                    rows.append({"messages": [{"role": "user", "content": f"What do you know about {r.title}?"},
                                              {"role": "assistant", "content": r.content}]})
    if len(rows) < 2:
        raise ValueError("The Mind needs at least 2 examples to build a dataset. Merge some APIs or chats first.")
    random.Random(seed).shuffle(rows)
    n_valid = max(1, len(rows) // 10)
    valid, train = rows[:n_valid], rows[n_valid:]
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, part in (("train", train), ("valid", valid)):
        with open(out_dir / f"{name}.jsonl", "w", encoding="utf-8") as fh:
            for row in part:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    return {"dataset_dir": str(out_dir), "train": len(train), "valid": len(valid)}


async def _run_export(job_id: int, params: dict[str, Any]) -> None:
    out = mind_dir() / "datasets" / f"job-{job_id}"
    info = await asyncio.to_thread(build_dataset, out, bool(params.get("include_knowledge", True)))
    _log(job_id, f"Wrote {info['train']} training and {info['valid']} validation examples to {out}.")
    _finish(job_id, "completed", info)


# --------------------------------------------------------------------------- fine-tune
_MLX_CACHE: dict[str, bool] = {}


def _python() -> str:
    return (get_setting("mind_python") or "").strip() or sys.executable


def _check_python(py: str) -> str:
    p = Path(py).expanduser()
    if not p.is_absolute() or not p.is_file() or not os.access(p, os.X_OK) or not p.name.startswith("python"):
        raise ValueError(f"mind_python must be the absolute path of a python executable (got '{py}')")
    return str(p)


def _mlx_available_cached() -> bool | None:
    return _MLX_CACHE.get(_python())


async def mlx_available() -> bool:
    py = _python()
    try:
        _check_python(py)
        proc = await asyncio.create_subprocess_exec(py, "-c", "import mlx_lm", stdout=asyncio.subprocess.DEVNULL,
                                                    stderr=asyncio.subprocess.DEVNULL)
        ok = await asyncio.wait_for(proc.wait(), 60) == 0
    except (ValueError, OSError, asyncio.TimeoutError):
        ok = False
    _MLX_CACHE[py] = ok
    return ok


async def _stream(job_id: int, *argv: str, cwd: str | None = None) -> int:
    _log(job_id, "$ " + " ".join(argv))
    proc = await asyncio.create_subprocess_exec(*argv, cwd=cwd, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    _PROCS[job_id] = proc
    assert proc.stdout is not None
    async for raw in proc.stdout:
        line = raw.decode(errors="replace").rstrip()
        if line:
            _log(job_id, line)
    return await proc.wait()


async def _run_finetune(job_id: int, params: dict[str, Any]) -> None:
    py = _check_python(_python())
    if not await mlx_available():
        raise RuntimeError(f"mlx-lm is not installed for {py}. Install it (Apple Silicon Mac) with:  "
                           f"{py} -m pip install mlx-lm   — or set 'mind_python' to a Python that has it.")
    base = str(params["base_model"])
    work = mind_dir() / "finetune" / f"job-{job_id}"
    info = await asyncio.to_thread(build_dataset, work / "data", bool(params.get("include_knowledge", True)))
    _log(job_id, f"Dataset: {info['train']} train / {info['valid']} valid examples.")
    adapter = work / "adapter"
    rc = await _stream(job_id, py, "-m", "mlx_lm", "lora", "--model", base, "--train", "--data", str(work / "data"),
                       "--iters", str(int(params.get("iters", 200))),
                       "--batch-size", str(min(int(params.get("batch_size", 2)), max(1, info["train"]))),
                       "--learning-rate", str(float(params.get("learning_rate", 1e-5))),
                       "--adapter-path", str(adapter))
    if rc != 0:
        raise RuntimeError(f"training exited with code {rc}")
    result: dict[str, Any] = {"adapter_path": str(adapter), **info}
    if params.get("fuse", True):
        fused = work / "fused"
        rc = await _stream(job_id, py, "-m", "mlx_lm", "fuse", "--model", base, "--adapter-path", str(adapter),
                           "--save-path", str(fused))
        if rc != 0:
            raise RuntimeError(f"fuse exited with code {rc}")
        result["fused_model_path"] = str(fused)
        name = (params.get("ollama_name") or "").strip()
        if name:
            ollama = shutil.which("ollama", path="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
            if ollama is None:
                _log(job_id, "Ollama CLI not found; skipped importing into Ollama.")
            else:
                (work / "Modelfile").write_text(f"FROM {fused}\n", encoding="utf-8")
                rc = await _stream(job_id, ollama, "create", name, "-f", str(work / "Modelfile"))
                if rc == 0:
                    result["ollama_model"] = name
                    _log(job_id, f"Imported into Ollama as '{name}'. Click 'Discover runtimes' to see it.")
                else:
                    _log(job_id, f"ollama create failed (code {rc}); not every architecture can be imported. "
                                 "The fused model is still on disk.")
    _log(job_id, "Fine-tuning finished.")
    _finish(job_id, "completed", result)
