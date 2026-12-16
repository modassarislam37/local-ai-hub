from __future__ import annotations

import asyncio
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from hub.api.schemas import ChatSend, ConversationCreate, ConversationUpdate
from hub.api.serialize import conversation_dict, message_dict
from hub.core.audit import audit
from hub.core.settings_store import get_setting
from hub.database import usage
from hub.memory import compress
from hub.database.models import Agent, Conversation, Message
from hub.database.session import get_db, session_scope
from hub.memory import service as memory
from hub.providers import router as model_router
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.orchestration import smart_router
from hub.providers.router import NoModelAvailable

router = APIRouter(prefix="/api/conversations", tags=["chat"])
_BACKGROUND: set[asyncio.Task] = set()  # keep references so tasks are not garbage-collected


@router.get("")
def list_conversations(q: str | None = None, db: Session = Depends(get_db)):
    # API conversations are private to their API; they are listed under My APIs instead.
    convs = list(db.scalars(select(Conversation).where(Conversation.api_key_id.is_(None))
                            .order_by(Conversation.updated_at.desc()).limit(200)))
    if q:
        ids = {m.conversation_id for m in memory.search_messages(db, q, limit=100)}
        convs = [c for c in convs if c.id in ids or q.lower() in c.title.lower()]
    return [conversation_dict(c) for c in convs]


@router.post("", status_code=201)
def create_conversation(body: ConversationCreate, db: Session = Depends(get_db)):
    if body.agent_id and not db.get(Agent, body.agent_id):
        raise HTTPException(404, "agent not found")
    c = Conversation(title=body.title or "New conversation", agent_id=body.agent_id,
                     provider_id=body.provider_id, model_name=body.model_name)
    db.add(c)
    db.commit()
    return conversation_dict(c)


@router.get("/{conv_id}")
def get_conversation(conv_id: int, db: Session = Depends(get_db)):
    return conversation_dict(_get(db, conv_id), with_messages=True)


@router.patch("/{conv_id}")
def update_conversation(conv_id: int, body: ConversationUpdate, db: Session = Depends(get_db)):
    c = _get(db, conv_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    db.commit()
    return conversation_dict(c)


@router.delete("/{conv_id}", status_code=204)
def delete_conversation(conv_id: int, db: Session = Depends(get_db)):
    db.delete(_get(db, conv_id))
    db.commit()
    audit("memory", "conversation_deleted", f"conversation #{conv_id} deleted")


@router.post("/{conv_id}/clear", status_code=204)
def clear_conversation(conv_id: int, db: Session = Depends(get_db)):
    c = _get(db, conv_id)
    for m in list(c.messages):
        db.delete(m)
    db.commit()
    audit("memory", "conversation_cleared", f"conversation #{conv_id} cleared")


@router.post("/{conv_id}/messages/{message_id}/remember", status_code=201)
def remember_message(conv_id: int, message_id: int, db: Session = Depends(get_db)):
    """Promote a chat message into long-term (knowledge) memory."""
    c = _get(db, conv_id)
    m = db.get(Message, message_id)
    if m is None or m.conversation_id != c.id:
        raise HTTPException(404, "message not found")
    rec = memory.add_memory(db, kind="conversation", title=f"From conversation: {c.title}"[:300],
                            content=m.content, agent_id=c.agent_id, conversation_id=c.id, source="user")
    db.commit()
    return memory.record_to_dict(rec)


@router.post("/{conv_id}/messages")
async def send_message(conv_id: int, body: ChatSend, request: Request, db: Session = Depends(get_db)):
    """Send a user message and stream the assistant reply as Server-Sent Events."""
    c = _get(db, conv_id)
    if c.api_key_id is not None:
        raise HTTPException(409, "This conversation belongs to an API; continue it through that API.")
    agent = db.get(Agent, c.agent_id) if c.agent_id else None
    if body.model_name:
        c.provider_id, c.model_name = body.provider_id, body.model_name
    try:
        route = model_router.resolve(db, provider_id=c.provider_id, model=c.model_name, agent=agent,
                                    hint=body.content)
        user = getattr(request.state, "user", None)
        route = model_router.restrict_personal(db, route, user.id if user else None)
    except NoModelAvailable as exc:
        raise HTTPException(409, str(exc)) from exc
    kn = {"user": user, "cloud": any(t.is_cloud for t in route.chain())}
    system, used_ids = memory.build_system_prompt(db, agent, body.content,
                                                  top_k=int(get_setting("chat_memory_top_k", db)), knowledge=kn)
    sources, kn_note = kn.get("sources") or [], kn.get("note")
    task_class = smart_router.classify(body.content)
    window = agent.memory_window if agent else 20
    history = [ChatMessage(m.role, m.content) for m in memory.conversation_window(c, window)]
    user_msg = Message(conversation_id=c.id, role="user", content=body.content)
    db.add(user_msg)
    if c.title == "New conversation":
        c.title = body.content.strip().splitlines()[0][:60] or c.title
    db.commit()
    messages = [ChatMessage("system", system), *history, ChatMessage("user", body.content)]
    options = ChatOptions(temperature=agent.temperature if agent else None,
                          max_tokens=agent.max_tokens if agent else None,
                          think=bool(get_setting("model_thinking", db)))
    agent_id = agent.id if agent else None
    user_payload = message_dict(user_msg)

    async def events():
        yield _sse({"type": "start", "user_message": user_payload, "model": route.label,
                    "provider": route.provider_name, "memory_ids": used_ids, "sources": sources,
                    "knowledge_note": kn_note})
        parts: list[str] = []
        status, error = "complete", None
        served: dict = {}
        try:
            async for piece in model_router.stream(route, messages, options, agent_id=agent_id,
                                                   purpose="chat", served=served):
                parts.append(piece)
                yield _sse({"type": "token", "content": piece})
                if await request.is_disconnected():
                    status = "partial"
                    break
        except ProviderError as exc:
            status, error = "error", str(exc)
        except Exception as exc:  # noqa: BLE001
            status, error = "error", f"{type(exc).__name__}: {exc}"
        content = "".join(parts) if parts or not error else f"Error: {error}"
        with session_scope() as s:
            m = Message(conversation_id=conv_id, role="assistant", content=content, model_name=route.label,
                        status=status, meta={"provider": served.get("provider", route.provider_name),
                                             "model": served.get("model", route.model), "class": task_class,
                                             "memory_ids": used_ids,
                                             **({"sources": sources} if sources else {}),
                                             **({"error": error} if error else {})})
            s.add(m)
            conv = s.get(Conversation, conv_id)
            conv.updated_at = m.created_at
            m.token_count = usage.estimate_tokens(content)
            usage.record_exchange(s, conv, route.label, messages_added=2,
                                  prompt_text="".join(x.content for x in messages), reply_text=content)
            s.flush()
            payload = message_dict(m)
            total = conv.message_count
        t = asyncio.get_running_loop().create_task(
            compress.maybe_auto_compress(conv_id, total, user.id if user else None))
        _BACKGROUND.add(t)
        t.add_done_callback(_BACKGROUND.discard)
        yield _sse({"type": "error", "error": error, "message": payload} if error
                   else {"type": "done", "message": payload})

    return StreamingResponse(events(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, default=str)}\n\n"


def _get(db: Session, conv_id: int) -> Conversation:
    c = db.get(Conversation, conv_id)
    if c is None:
        raise HTTPException(404, "conversation not found")
    return c


class FeedbackIn(BaseModel):
    rating: Literal[1, -1, 0]  # 0 clears it
    note: str = Field(default="", max_length=2000)


@router.post("/{conv_id}/messages/{message_id}/feedback")
def feedback(conv_id: int, message_id: int, body: FeedbackIn, db: Session = Depends(get_db)):
    """👍 / 👎 on an assistant reply. Autopilot uses these to find and fix weak spots."""
    from hub.database.models import ChatFeedback

    _get(db, conv_id)
    m = db.get(Message, message_id)
    if m is None or m.conversation_id != conv_id or m.role != "assistant":
        raise HTTPException(404, "assistant message not found")
    row = db.scalar(select(ChatFeedback).where(ChatFeedback.message_id == message_id))
    if body.rating == 0:
        if row is not None:
            db.delete(row)
    else:
        meta = m.meta or {}
        prev_user = db.scalar(select(Message).where(Message.conversation_id == conv_id, Message.id < m.id,
                                                    Message.role == "user").order_by(Message.id.desc()))
        if row is None:
            row = ChatFeedback(message_id=m.id, conversation_id=conv_id, rating=body.rating)
            db.add(row)
        row.rating, row.note = body.rating, body.note
        row.provider = str(meta.get("provider") or "")
        row.model = str(meta.get("model") or m.model_name or "")
        row.task_class = str(meta.get("class") or smart_router.classify(prev_user.content if prev_user else ""))
    m.meta = {**(m.meta or {}), "feedback": body.rating or None}
    db.commit()
    return {"message_id": m.id, "rating": body.rating}
