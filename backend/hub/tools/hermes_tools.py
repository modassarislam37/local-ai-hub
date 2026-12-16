"""Agent tools modelled on Hermes Agent's core toolset (MIT; see third_party/hermes-agent).

Re-implemented on the hub's governed framework, so every call is validated, sandboxed,
permission-checked (approval where required), time-limited, verified and audited:

  skills_list / skill_view / skill_manage  - procedural memory (the learning loop)
  memory                                   - curated notes and user profile (add/replace/remove)
  session_search                           - full-text search of past hub conversations
  todo                                     - a working checklist for the current task
  web_search / web_extract                 - search the web; fetch pages as text (public hosts only)
  patch_file                               - exact find-and-replace inside an approved file
  execute_code                             - run a Python snippet in an approved read-write folder
"""
from __future__ import annotations

import asyncio
import html as htmllib
import ipaddress
import os
import re
import socket
import sys
from typing import Any, Literal
from urllib.parse import parse_qs, unquote, urljoin, urlparse

import httpx
from pydantic import Field
from sqlalchemy import select

from hub.core.settings_store import get_setting
from hub.database.models import Conversation, MemoryRecord
from hub.database.session import session_scope
from hub.governance.paths import PermissionDenied, resolve_path
from hub.memory import service as memory
from hub.skills import service as skills
from hub.tools.base import Tool, ToolArgs, ToolContext, ToolError


# =========================================================================== skills
class SkillsList(Tool):
    name = "skills_list"
    description = ("List available skills (reusable how-to procedures) with short descriptions. "
                   "Load one with skill_view before doing a task it covers.")
    risk_level = "low"

    class Args(ToolArgs):
        category: str | None = Field(default=None, max_length=64, description="only this category")
        query: str | None = Field(default=None, max_length=200, description="filter by keyword")

    async def run(self, args, ctx):
        disabled = set(get_setting("disabled_skills") or [])
        out = []
        for s in skills.all_skills():
            if s.name in disabled or (args.category and s.category != args.category):
                continue
            if args.query and args.query.lower() not in f"{s.name} {s.description} {s.category}".lower():
                continue
            out.append({"name": s.name, "category": s.category, "description": s.description[:300]})
        return {"skills": out, "count": len(out)}


class SkillView(Tool):
    name = "skill_view"
    description = ("Load a skill's full instructions (SKILL.md), or one of its files "
                   "(file_path like references/api.md).")
    risk_level = "low"

    class Args(ToolArgs):
        name: str = Field(min_length=1, max_length=64)
        file_path: str | None = Field(default=None, max_length=300)

    async def run(self, args, ctx):
        if args.name in set(get_setting("disabled_skills") or []):
            raise ToolError(f"skill '{args.name}' is disabled")
        try:
            return skills.read_skill_file(args.name, args.file_path)
        except skills.SkillError as exc:
            raise ToolError(str(exc)) from exc


class SkillManage(Tool):
    name = "skill_manage"
    description = ("Create or improve skills, your procedural memory. After solving something reusable, "
                   "save the procedure as a skill. Actions: create (name, description, content), "
                   "edit (name, content), patch (name, old_string, new_string, file_path?), delete (name), "
                   "write_file (name, file_path under references|templates|scripts|assets, file_content), "
                   "remove_file (name, file_path).")
    risk_level = "medium"
    mutating = True

    class Args(ToolArgs):
        action: Literal["create", "edit", "patch", "delete", "write_file", "remove_file"]
        name: str = Field(min_length=1, max_length=64)
        content: str | None = Field(default=None, max_length=skills.MAX_SKILL_CHARS,
                                    description="SKILL.md body (or full file with front matter)")
        description: str | None = Field(default=None, max_length=1000)
        category: str | None = Field(default=None, max_length=64)
        old_string: str | None = Field(default=None, max_length=50_000)
        new_string: str | None = Field(default=None, max_length=50_000)
        file_path: str | None = Field(default=None, max_length=300)
        file_content: str | None = Field(default=None, max_length=skills.MAX_FILE_CHARS)

    def check(self, args, ctx):
        need = {"create": ["content"], "edit": ["content"], "patch": ["old_string", "new_string"],
                "write_file": ["file_path", "file_content"], "remove_file": ["file_path"]}.get(args.action, [])
        missing = [f for f in need if getattr(args, f) is None]
        if missing:
            raise ToolError(f"action '{args.action}' needs: {', '.join(missing)}")

    async def run(self, args, ctx):
        try:
            if args.action == "create":
                s = skills.create(args.name, args.content, args.description, args.category)
            elif args.action == "edit":
                s = skills.edit(args.name, args.content, args.description)
            elif args.action == "patch":
                s = skills.patch(args.name, args.old_string, args.new_string, args.file_path)
            elif args.action == "delete":
                skills.delete(args.name)
                return {"action": "delete", "name": args.name, "deleted": True}
            elif args.action == "write_file":
                path = skills.write_file(args.name, args.file_path, args.file_content)
                return {"action": "write_file", "name": args.name, "path": path}
            else:
                skills.remove_file(args.name, args.file_path)
                return {"action": "remove_file", "name": args.name, "file_path": args.file_path}
        except skills.SkillError as exc:
            raise ToolError(str(exc)) from exc
        return {"action": args.action, "name": s.name, "category": s.category, "path": str(s.dir)}

    async def verify(self, args, result, ctx):
        try:
            exists = any(s.name == args.name for s in skills.all_skills())
        except Exception:  # noqa: BLE001
            exists = False
        ok = (not exists) if args.action == "delete" else exists
        return {"passed": ok, "checks": [f"skill '{args.name}' {'removed' if args.action == 'delete' else 'present'}: {ok}"]}


# =========================================================================== curated memory
class CuratedMemory(Tool):
    name = "memory"
    description = ("Curate long-term memory. target 'memory' = your own notes (facts, lessons, environment); "
                   "target 'user' = the user's profile and preferences. Actions: add (content), "
                   "replace (old_text, content), remove (old_text). Keep entries short and durable.")
    risk_level = "low"
    mutating = True

    class Args(ToolArgs):
        action: Literal["add", "replace", "remove"]
        target: Literal["memory", "user"] = "memory"
        content: str | None = Field(default=None, max_length=4000)
        old_text: str | None = Field(default=None, max_length=1000,
                                     description="unique text identifying the entry to change")

    def check(self, args, ctx):
        if args.action in ("add", "replace") and not (args.content or "").strip():
            raise ToolError("content is required")
        if args.action in ("replace", "remove") and not (args.old_text or "").strip():
            raise ToolError("old_text is required")

    def _scope(self, args, ctx):
        kind = "preference" if args.target == "user" else "agent"
        agent_id = None if args.target == "user" else ctx.agent_id
        cond = [MemoryRecord.kind == kind, MemoryRecord.api_key_id.is_(None)]
        cond.append(MemoryRecord.agent_id.is_(None) if agent_id is None else MemoryRecord.agent_id == agent_id)
        return kind, agent_id, cond

    async def run(self, args, ctx):
        kind, agent_id, cond = self._scope(args, ctx)
        with session_scope() as db:
            if args.action == "add":
                dup = db.scalar(select(MemoryRecord).where(*cond, MemoryRecord.content == args.content.strip()))
                if dup is not None:
                    return {"action": "add", "memory_id": dup.id, "duplicate": True}
                rec = memory.add_memory(db, kind=kind, content=args.content, source="agent",
                                        agent_id=agent_id, task_id=ctx.task_id, importance=3)
                return {"action": "add", "memory_id": rec.id}
            matches = [r for r in db.scalars(select(MemoryRecord).where(*cond)) if args.old_text in r.content]
            if len(matches) != 1:
                raise ToolError(f"old_text must match exactly one {args.target} entry (matched {len(matches)})")
            rec = matches[0]
            if args.action == "remove":
                db.delete(rec)
                return {"action": "remove", "memory_id": rec.id}
            rec.content = args.content.strip()
            return {"action": "replace", "memory_id": rec.id}

    async def verify(self, args, result, ctx):
        with session_scope() as db:
            rec = db.get(MemoryRecord, result["memory_id"])
            ok = rec is None if args.action == "remove" else rec is not None
        return {"passed": ok, "checks": [f"memory #{result['memory_id']} {args.action} persisted: {ok}"]}


# =========================================================================== session search
class SessionSearch(Tool):
    name = "session_search"
    description = "Full-text search across past hub chat conversations (not API conversations)."
    risk_level = "low"

    class Args(ToolArgs):
        query: str = Field(min_length=1, max_length=500)
        limit: int = Field(default=8, ge=1, le=30)

    async def run(self, args, ctx):
        with session_scope() as db:
            msgs = memory.search_messages(db, args.query, limit=args.limit)
            titles = {c.id: c.title for c in db.scalars(
                select(Conversation).where(Conversation.id.in_({m.conversation_id for m in msgs})))}
            return {"results": [{"conversation_id": m.conversation_id, "conversation": titles.get(m.conversation_id),
                                 "role": m.role, "content": m.content[:800], "at": m.created_at.isoformat()}
                                for m in msgs]}


# =========================================================================== todo
_TODOS: dict[Any, list[dict[str, str]]] = {}


class TodoItem(ToolArgs):
    id: str = Field(min_length=1, max_length=50)
    content: str = Field(default="", max_length=500)
    status: Literal["pending", "in_progress", "completed", "cancelled"] = "pending"


class Todo(Tool):
    name = "todo"
    description = ("Keep a checklist for the current task. Send items [{id, content, status}] with status "
                   "pending|in_progress|completed|cancelled; merge=true updates by id, false replaces the list. "
                   "Send no items to read the list.")
    risk_level = "low"

    class Args(ToolArgs):
        items: list[TodoItem] | None = Field(default=None, max_length=50)
        merge: bool = True

    async def run(self, args, ctx):
        key = ctx.task_id or f"agent:{ctx.agent_id}"
        cur = _TODOS.setdefault(key, [])
        if args.items is not None:
            if not args.merge:
                cur.clear()
            by_id = {t["id"]: t for t in cur}
            for it in args.items:
                if it.id in by_id:
                    by_id[it.id]["status"] = it.status
                    if it.content:
                        by_id[it.id]["content"] = it.content
                else:
                    cur.append(it.model_dump())
        done = sum(1 for t in cur if t["status"] == "completed")
        return {"todos": cur, "summary": f"{done}/{len(cur)} completed"}



# =========================================================================== web
MAX_FETCH_BYTES = 2_000_000
_UA = "LocalAIHub/0.2 (+local agent; web_extract)"


def _check_public_url(url: str) -> None:
    """Allow only http(s) URLs whose host resolves to public addresses (no localhost/LAN)."""
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise PermissionDenied(f"only public http(s) URLs are allowed: {url}")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    except socket.gaierror as exc:
        raise ToolError(f"cannot resolve host {u.hostname}") from exc
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise PermissionDenied(f"{u.hostname} resolves to a non-public address ({ip}); blocked")


def html_to_text(raw: str) -> tuple[str, str]:
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S | re.I)
    title = htmllib.unescape(re.sub(r"\s+", " ", title_m.group(1))).strip() if title_m else ""
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head|nav|footer|form)\b.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr|section|article)>", "\n", raw)
    raw = re.sub(r"(?i)<li[^>]*>", "\n- ", raw)
    text = htmllib.unescape(re.sub(r"<[^>]+>", " ", raw))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return title, text.strip()


async def fetch_public(url: str, max_redirects: int = 5) -> httpx.Response:
    async with httpx.AsyncClient(timeout=20, follow_redirects=False, headers={"User-Agent": _UA}) as client:
        for _ in range(max_redirects + 1):
            await asyncio.to_thread(_check_public_url, url)
            async with client.stream("GET", url) as r:
                if r.is_redirect and r.headers.get("location"):
                    url = urljoin(url, r.headers["location"])
                    continue
                body = b""
                async for chunk in r.aiter_bytes():
                    body += chunk
                    if len(body) > MAX_FETCH_BYTES:
                        break
                return httpx.Response(r.status_code, headers=r.headers, content=body[:MAX_FETCH_BYTES],
                                      request=httpx.Request("GET", url))
    raise ToolError("too many redirects")


class WebExtract(Tool):
    name = "web_extract"
    description = "Fetch up to 5 public web pages and return their readable text."
    risk_level = "medium"
    timeout_seconds = 60.0

    class Args(ToolArgs):
        urls: list[str] = Field(min_length=1, max_length=5)
        max_chars: int = Field(default=12000, ge=500, le=60000, description="per page")

    def check(self, args, ctx):
        for u in args.urls:
            p = urlparse(u)
            if p.scheme not in ("http", "https") or not p.hostname:
                raise PermissionDenied(f"only http(s) URLs are allowed: {u}")

    async def run(self, args, ctx):
        pages = []
        for url in args.urls:
            try:
                r = await fetch_public(url)
                ctype = r.headers.get("content-type", "")
                raw = r.content.decode(r.encoding or "utf-8", errors="replace")
                if "html" in ctype or raw.lstrip()[:15].lower().startswith(("<!doctype", "<html")):
                    title, text = html_to_text(raw)
                elif ctype.startswith("text/") or "json" in ctype:
                    title, text = "", raw
                else:
                    pages.append({"url": url, "error": f"unsupported content type {ctype}"})
                    continue
                pages.append({"url": str(r.request.url), "status": r.status_code, "title": title,
                              "content": text[:args.max_chars], "truncated": len(text) > args.max_chars})
            except (PermissionDenied, ToolError) as exc:
                pages.append({"url": url, "error": str(exc)})
            except httpx.HTTPError as exc:
                pages.append({"url": url, "error": f"{type(exc).__name__}: {exc}"})
        return {"pages": pages}

    async def verify(self, args, result, ctx):
        ok = any("content" in p for p in result.get("pages", []))
        return {"passed": ok, "checks": [f"at least one page fetched: {ok}"]}


def parse_ddg(raw: str, limit: int) -> list[dict[str, str]]:
    out = []
    blocks = re.findall(r'(?s)<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>(.*?)(?=<a[^>]+class="result__a"|$)',
                        raw)
    for href, title_html, rest in blocks:
        href = htmllib.unescape(href)
        if "uddg=" in href:
            href = unquote(parse_qs(urlparse(href).query).get("uddg", [href])[0])
        if href.startswith("//"):
            href = "https:" + href
        snip_m = re.search(r'(?s)class="result__snippet"[^>]*>(.*?)</a>', rest)
        title = htmllib.unescape(re.sub(r"<[^>]+>", "", title_html)).strip()
        snippet = htmllib.unescape(re.sub(r"<[^>]+>", "", snip_m.group(1))).strip() if snip_m else ""
        if href.startswith("http") and "duckduckgo.com/y.js" not in href:
            out.append({"title": title, "url": href, "snippet": snippet})
        if len(out) >= limit:
            break
    return out


class WebSearch(Tool):
    name = "web_search"
    description = "Search the web (DuckDuckGo, no API key) and return titles, URLs and snippets."
    risk_level = "medium"
    timeout_seconds = 30.0

    class Args(ToolArgs):
        query: str = Field(min_length=1, max_length=400)
        limit: int = Field(default=8, ge=1, le=20)

    async def run(self, args, ctx):
        async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "Mozilla/5.0 (LocalAIHub)"}) as c:
            r = await c.post("https://html.duckduckgo.com/html/", data={"q": args.query})
        if r.status_code != 200:
            raise ToolError(f"search failed: HTTP {r.status_code}")
        results = parse_ddg(r.text, args.limit)
        return {"query": args.query, "results": results}


# =========================================================================== files & code
class PatchFile(Tool):
    name = "patch_file"
    description = ("Edit a text file in a read-write approved directory by exact find-and-replace. "
                   "old_string must match exactly once unless replace_all is true.")
    risk_level = "high"
    mutating = True

    class Args(ToolArgs):
        path: str
        old_string: str = Field(min_length=1, max_length=200_000)
        new_string: str = Field(max_length=200_000)
        replace_all: bool = False

    def check(self, args, ctx):
        resolve_path(args.path, ctx.directories, write=True)

    async def run(self, args, ctx):
        p = resolve_path(args.path, ctx.directories, write=True)
        if not p.is_file():
            raise ToolError(f"not a file: {p}")
        text = await asyncio.to_thread(p.read_text, encoding="utf-8")
        n = text.count(args.old_string)
        if n == 0:
            raise ToolError("old_string not found")
        if n > 1 and not args.replace_all:
            raise ToolError(f"old_string matches {n} times; make it unique or set replace_all")
        new = text.replace(args.old_string, args.new_string) if args.replace_all \
            else text.replace(args.old_string, args.new_string, 1)
        await asyncio.to_thread(p.write_text, new, encoding="utf-8")
        return {"path": str(p), "replacements": n if args.replace_all else 1}

    async def verify(self, args, result, ctx):
        from pathlib import Path
        ok = args.new_string in Path(result["path"]).read_text(encoding="utf-8") if args.new_string else True
        return {"passed": ok, "checks": [f"new text present in file: {ok}"]}


class ExecuteCode(Tool):
    name = "execute_code"
    description = ("Run a Python 3 snippet in a read-write approved directory and return stdout/stderr. "
                   "Not a sandbox: always shown for approval unless pre-approved.")
    risk_level = "high"
    mutating = True
    timeout_seconds = 130.0

    class Args(ToolArgs):
        code: str = Field(min_length=1, max_length=100_000)
        workdir: str = Field(description="read-write approved directory to run in")
        timeout: int = Field(default=60, ge=1, le=120)

    def check(self, args, ctx):
        d = resolve_path(args.workdir, ctx.directories, write=True)
        if not d.is_dir():
            raise PermissionDenied("workdir is not a directory")

    async def run(self, args, ctx: ToolContext):
        cwd = str(resolve_path(args.workdir, ctx.directories, write=True))
        limit = int(ctx.limits.get("command_output_limit", 20000))
        env = {"PATH": "/usr/bin:/bin", "HOME": cwd, "LANG": os.environ.get("LANG", "en_US.UTF-8"),
               "PYTHONDONTWRITEBYTECODE": "1"}
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-", cwd=cwd, env=env, stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, start_new_session=True)
        try:
            out, err = await asyncio.wait_for(proc.communicate(args.code.encode()), timeout=args.timeout)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            proc.kill()
            await proc.wait()
            raise
        return {"exit_code": proc.returncode, "stdout": out.decode(errors="replace")[:limit],
                "stderr": err.decode(errors="replace")[:limit], "cwd": cwd}

    async def verify(self, args, result, ctx):
        ok = result.get("exit_code") == 0
        return {"passed": ok, "checks": [f"exit code 0: {ok} (got {result.get('exit_code')})"]}


HERMES_TOOLS: tuple[Tool, ...] = (SkillsList(), SkillView(), SkillManage(), CuratedMemory(), SessionSearch(),
                                  Todo(), WebSearch(), WebExtract(), PatchFile(), ExecuteCode())
