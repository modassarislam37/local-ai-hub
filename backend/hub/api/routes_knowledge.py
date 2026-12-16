"""Knowledge base API: collections, sources (folders, uploads, text), documents and search."""
from __future__ import annotations

import asyncio
import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from hub.api.routes_auth import current_user
from hub.core.audit import audit
from hub.database.models import KnowledgeBase, KnowledgeDocument, KnowledgeSource, User
from hub.database.session import get_db
from hub.knowledge import extract as ex
from hub.knowledge import service as kb_service

router = APIRouter(prefix="/api/knowledge", tags=["knowledge base"])
_BACKGROUND: set[asyncio.Task] = set()


class KbCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=2000)
    auto_use: bool = True


class KbUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    auto_use: bool | None = None
    enabled: bool | None = None


class FolderIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=2000)


class TextIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=300)
    content: str = Field(min_length=1, max_length=2_000_000)


class UploadIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=300)
    content_base64: str = Field(min_length=1, max_length=56_000_000)  # ~40 MB file


def _kb(db: Session, kb_id: int, user: User | None, edit: bool = False) -> KnowledgeBase:
    kb = db.get(KnowledgeBase, kb_id)
    if kb is None or kb not in kb_service.visible_kbs(db, user):
        raise HTTPException(404, "knowledge base not found")
    if edit and not kb_service.can_edit(kb, user):
        raise HTTPException(403, "only the owner or an admin can change this knowledge base")
    return kb


def _later(fn, *args) -> None:  # noqa: ANN001
    t = asyncio.get_running_loop().create_task(asyncio.to_thread(fn, *args))
    _BACKGROUND.add(t)
    t.add_done_callback(_BACKGROUND.discard)


@router.get("/status")
def status(db: Session = Depends(get_db)):
    return kb_service.status(db)


@router.get("")
def list_kbs(user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return [kb_service.kb_dict(db, k) for k in kb_service.visible_kbs(db, user)]


@router.post("", status_code=201)
def create_kb(body: KbCreate, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    kb = KnowledgeBase(name=body.name.strip(), description=body.description, auto_use=body.auto_use,
                       owner_user_id=user.id if user else None)
    db.add(kb)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, f"a knowledge base named '{body.name}' already exists") from exc
    audit("memory", "knowledge_base_created", f"knowledge base '{kb.name}' created")
    return kb_service.kb_dict(db, kb)


@router.get("/search")
def search(q: str = Query(min_length=1, max_length=1000), kb_id: int | None = None,
           limit: int = Query(default=8, ge=1, le=30),
           user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return kb_service.search(db, q, user=user, kb_ids=[kb_id] if kb_id else None, limit=limit)


@router.get("/{kb_id}")
def get_kb(kb_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    return kb_service.kb_dict(db, _kb(db, kb_id, user))


@router.patch("/{kb_id}")
def update_kb(kb_id: int, body: KbUpdate, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    kb = _kb(db, kb_id, user, edit=True)
    for k, v in body.model_dump(exclude_none=True).items():
        setattr(kb, k, v.strip() if k == "name" else v)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "that name is taken") from exc
    return kb_service.kb_dict(db, kb)


@router.delete("/{kb_id}", status_code=204)
def delete_kb(kb_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    kb = _kb(db, kb_id, user, edit=True)
    name = kb.name
    db.delete(kb)
    db.commit()
    audit("memory", "knowledge_base_deleted", f"knowledge base '{name}' deleted (your files were not touched)")


@router.get("/{kb_id}/documents")
def documents(kb_id: int, q: str = "", limit: int = Query(default=300, ge=1, le=2000),
              user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _kb(db, kb_id, user)
    stmt = select(KnowledgeDocument).where(KnowledgeDocument.kb_id == kb_id)
    if q:
        stmt = stmt.where(KnowledgeDocument.path.contains(q) | KnowledgeDocument.title.contains(q))
    return [kb_service.doc_dict(d) for d in db.scalars(stmt.order_by(KnowledgeDocument.path).limit(limit))]


@router.post("/{kb_id}/sources/folder", status_code=202)
async def add_folder(kb_id: int, body: FolderIn, request: Request, db: Session = Depends(get_db)):
    user = current_user(request)
    if user is not None and not user.is_admin:
        raise HTTPException(403, "only an admin can index folders on this computer")
    _kb(db, kb_id, user, edit=True)
    try:
        folder = kb_service.check_folder(body.path)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    if db.scalar(select(KnowledgeSource.id).where(KnowledgeSource.kb_id == kb_id,
                                                  KnowledgeSource.path == str(folder))):
        raise HTTPException(409, "this folder is already in the knowledge base")
    src = KnowledgeSource(kb_id=kb_id, kind="folder", path=str(folder), title=folder.name)
    db.add(src)
    db.commit()
    audit("memory", "knowledge_folder_added", f"folder {folder} added to knowledge base #{kb_id}")
    _later(kb_service.scan_source, src.id)
    return kb_service.source_dict(src)


@router.post("/{kb_id}/sources/text", status_code=201)
def add_text(kb_id: int, body: TextIn, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _kb(db, kb_id, user, edit=True)
    name = body.title if body.title.lower().endswith((".md", ".txt")) else f"{body.title}.md"
    return kb_service.add_document(kb_id, "text", name, body.content.encode(), title=body.title)


@router.post("/{kb_id}/sources/upload", status_code=201)
def upload(kb_id: int, body: UploadIn, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    _kb(db, kb_id, user, edit=True)
    try:
        data = base64.b64decode(body.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(422, "content_base64 is not valid base64") from exc
    from pathlib import Path

    name = Path(body.filename).name
    if Path(name).suffix.lower() not in ex.SUPPORTED:
        raise HTTPException(422, f"unsupported file type; supported: {', '.join(sorted(ex.SUPPORTED))}")
    out = kb_service.add_document(kb_id, "file", name, data)
    if out["result"] == "failed":
        raise HTTPException(422, f"{name}: {out['error']}")
    return out


@router.post("/sources/{source_id}/rescan", status_code=202)
async def rescan(source_id: int, request: Request, db: Session = Depends(get_db)):
    src = db.get(KnowledgeSource, source_id)
    if src is None:
        raise HTTPException(404, "source not found")
    _kb(db, src.kb_id, current_user(request), edit=True)
    if src.kind != "folder":
        raise HTTPException(409, "only folders can be rescanned")
    _later(kb_service.scan_source, source_id)
    return {"queued": True}


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: int, user: User | None = Depends(current_user), db: Session = Depends(get_db)):
    src = db.get(KnowledgeSource, source_id)
    if src is None:
        raise HTTPException(404, "source not found")
    _kb(db, src.kb_id, user, edit=True)
    db.delete(src)
    db.commit()
