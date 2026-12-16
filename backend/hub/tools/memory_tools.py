from __future__ import annotations

from pydantic import Field

from hub.database.session import session_scope
from hub.memory import service as memory
from hub.tools.base import Tool, ToolArgs


class MemorySearch(Tool):
    name = "memory_search"
    description = "Search long-term memory (this agent's and global records) by keywords."
    risk_level = "low"

    class Args(ToolArgs):
        query: str = Field(min_length=1, max_length=500)
        limit: int = Field(default=5, ge=1, le=20)

    async def run(self, args, ctx):
        with session_scope() as db:
            hits = memory.search(db, args.query, agent_id=ctx.agent_id, limit=args.limit, touch=True)
            return {"results": [{"id": h.record.id, "kind": h.record.kind, "title": h.record.title,
                                 "content": h.record.content[:1000]} for h in hits]}


class MemorySave(Tool):
    name = "memory_save"
    description = "Save a durable fact to this agent's long-term memory."
    risk_level = "low"
    mutating = True

    class Args(ToolArgs):
        content: str = Field(min_length=1, max_length=4000)
        title: str = Field(default="", max_length=200)

    async def run(self, args, ctx):
        with session_scope() as db:
            rec = memory.add_memory(db, kind="agent", content=args.content, title=args.title,
                                    source="agent", agent_id=ctx.agent_id, task_id=ctx.task_id)
            return {"memory_id": rec.id}

    async def verify(self, args, result, ctx):
        from hub.database.models import MemoryRecord
        with session_scope() as db:
            ok = db.get(MemoryRecord, result["memory_id"]) is not None
        return {"passed": ok, "checks": [f"memory record persisted: {ok}"]}


class KnowledgeSearch(Tool):
    name = "knowledge_search"
    description = ("Search the user's knowledge base (their indexed documents, notes and files). Returns the "
                   "most relevant passages with their source document; cite the source when you use one.")
    risk_level = "low"

    class Args(ToolArgs):
        query: str = Field(min_length=1, max_length=1000)
        limit: int = Field(default=5, ge=1, le=15)

    async def run(self, args, ctx):
        from hub.knowledge import service as kb

        with session_scope() as db:
            hits = kb.search(db, args.query, limit=args.limit)
            return {"results": [{"source": h["title"], "section": h["heading"], "path": h["path"],
                                 "knowledge_base": h["kb"], "text": h["text"]} for h in hits]}
