"""Local Mind: merge isolated API data into one shared brain, distill it, and train on it."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user
from hub.core.audit import audit
from hub.database.models import ApiKey, Conversation, MemoryRecord, MindExample, MindJob, User
from hub.database.session import get_db
from hub.memory import service as memory
from hub.mind import service as mind
from hub.providers.router import NoModelAvailable

router = APIRouter(prefix="/api/mind", tags=["local mind"])


class MergeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    api_key_ids: list[int] = Field(default_factory=list, max_length=500)
    conversation_ids: list[int] = Field(default_factory=list, max_length=500)
    include_memories: bool = True
    include_conversations: bool = True


class KnowledgeCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, max_length=20000)
    title: str = Field(default="", max_length=300)
    importance: int = Field(default=2, ge=1, le=5)


class DistillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider_id: int | None = None
    model: str | None = Field(default=None, max_length=200)
    batch_size: int = Field(default=6, ge=1, le=20)
    allow_cloud: bool = False


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    include_knowledge: bool = True


class FinetuneRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_model: str = Field(min_length=1, max_length=300, pattern=r"^[A-Za-z0-9_.~/][A-Za-z0-9_.~/:-]*$",
                            description="Hugging Face id (e.g. mlx-community/Qwen2.5-1.5B-Instruct-4bit) "
                                        "or a local model folder")
    iters: int = Field(default=200, ge=1, le=100_000)
    batch_size: int = Field(default=2, ge=1, le=64)
    learning_rate: float = Field(default=1e-5, gt=0, le=1)
    include_knowledge: bool = True
    fuse: bool = True
    ollama_name: str | None = Field(default=None, max_length=100, pattern=r"^[a-z0-9][a-z0-9._:-]*$")


@router.get("/status")
async def status(recheck: bool = False, db: Session = Depends(get_db)):
    if recheck or mind._mlx_available_cached() is None:
        await mind.mlx_available()
    return mind.stats(db)


@router.post("/merge")
def merge(body: MergeRequest, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    results = []
    for kid in body.api_key_ids:
        k = db.get(ApiKey, kid)
        if k is None or (user is not None and not user.is_admin and k.owner_user_id != user.id):
            raise HTTPException(404, f"API #{kid} not found")
        results.append(mind.merge_api(db, k, body.include_memories, body.include_conversations))
    for cid in body.conversation_ids:
        c = db.get(Conversation, cid)
        if c is None:
            raise HTTPException(404, f"conversation #{cid} not found")
        try:
            results.append(mind.merge_conversation(db, c))
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
    db.commit()
    return {"results": results, **mind.stats(db)}


@router.get("/knowledge")
def knowledge(q: str | None = None, limit: int = 200, db: Session = Depends(get_db)):
    limit = max(1, min(limit, 1000))
    if q:
        hits = memory.search(db, q, limit=limit, all_scopes=True)
        return [memory.record_to_dict(h.record) | {"score": round(h.score, 3)} for h in hits
                if h.record.source == memory.MIND_SOURCE]
    recs = db.scalars(select(MemoryRecord).where(MemoryRecord.source == memory.MIND_SOURCE)
                      .order_by(MemoryRecord.id.desc()).limit(limit))
    return [memory.record_to_dict(r) for r in recs]


@router.post("/knowledge", status_code=201)
def add_knowledge(body: KnowledgeCreate, db: Session = Depends(get_db)):
    rec = memory.add_memory(db, kind="knowledge", content=body.content, title=body.title,
                            importance=body.importance, source=memory.MIND_SOURCE)
    db.commit()
    return memory.record_to_dict(rec)


@router.get("/examples")
def examples(limit: int = 100, db: Session = Depends(get_db)):
    rows = db.scalars(select(MindExample).order_by(MindExample.id.desc()).limit(max(1, min(limit, 1000))))
    return [{"id": e.id, "prompt": e.prompt, "response": e.response, "source": e.source_label,
             "distilled": e.distilled, "created_at": e.created_at.isoformat()} for e in rows]


@router.delete("/examples/{example_id}", status_code=204)
def delete_example(example_id: int, db: Session = Depends(get_db)):
    e = db.get(MindExample, example_id)
    if e is None:
        raise HTTPException(404, "example not found")
    db.delete(e)
    db.commit()


@router.post("/reset", status_code=204)
def reset(db: Session = Depends(get_db)):
    """Forget everything in the Mind (knowledge and examples). APIs keep their own data."""
    db.execute(delete(MindExample))
    for r in db.scalars(select(MemoryRecord).where(MemoryRecord.source == memory.MIND_SOURCE)):
        db.delete(r)
    db.commit()
    audit("memory", "mind_reset", "Local Mind knowledge and examples deleted", level="warning")


# --------------------------------------------------------------------------- jobs
def _start(kind: str, params: dict) -> dict:
    try:
        job_id = mind.start_job(kind, params)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    audit("memory", f"mind_{kind}_started", f"Local Mind {kind} job #{job_id} started", details=params)
    return {"id": job_id, "status": "running"}


@router.post("/jobs/distill", status_code=202)
async def distill(body: DistillRequest, db: Session = Depends(get_db)):
    from hub.providers import router as model_router
    try:
        model_router.resolve(db, provider_id=body.provider_id, model=body.model, allow_cloud=body.allow_cloud)
    except NoModelAvailable as exc:
        raise HTTPException(409, str(exc)) from exc
    return _start("distill", body.model_dump())


@router.post("/jobs/export", status_code=202)
async def export(body: ExportRequest):
    return _start("export", body.model_dump())


@router.post("/jobs/finetune", status_code=202)
async def finetune(body: FinetuneRequest):
    return _start("finetune", body.model_dump())


@router.get("/jobs")
def jobs(db: Session = Depends(get_db)):
    return [mind.job_dict(j) for j in db.scalars(select(MindJob).order_by(MindJob.id.desc()).limit(50))]


@router.get("/jobs/{job_id}")
def job(job_id: int, db: Session = Depends(get_db)):
    j = db.get(MindJob, job_id)
    if j is None:
        raise HTTPException(404, "job not found")
    return mind.job_dict(j, with_log=True)


@router.post("/jobs/{job_id}/cancel")
async def cancel(job_id: int):
    if not await mind.cancel_job(job_id):
        raise HTTPException(409, "job is not running")
    return {"id": job_id, "status": "cancelled"}
