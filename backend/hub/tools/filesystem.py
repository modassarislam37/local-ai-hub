from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import os
import re
from pathlib import Path
from typing import Any

from pydantic import Field

from hub.governance.paths import resolve_path
from hub.tools.base import Tool, ToolArgs, ToolContext, ToolError

MAX_LIST = 500
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", ".DS_Store"}


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_binary(chunk: bytes) -> bool:
    return b"\x00" in chunk[:4096]


class ListApprovedDirectories(Tool):
    name = "list_approved_directories"
    description = "List the directories you are allowed to access and their access level."
    risk_level = "low"

    class Args(ToolArgs):
        pass

    async def run(self, args, ctx):
        return {"directories": [{"path": str(d.path), "access": d.access} for d in ctx.directories]}


class ListDirectory(Tool):
    name = "list_directory"
    description = "List files and folders inside an approved directory."
    risk_level = "low"

    class Args(ToolArgs):
        path: str = Field(description="directory path")

    def check(self, args, ctx):
        resolve_path(args.path, ctx.directories)

    async def run(self, args, ctx):
        p = resolve_path(args.path, ctx.directories)
        if not p.is_dir():
            raise ToolError(f"not a directory: {p}")

        def _list():
            entries = []
            for e in sorted(p.iterdir(), key=lambda x: x.name.lower())[:MAX_LIST]:
                try:
                    st = e.stat()
                    entries.append({"name": e.name, "type": "dir" if e.is_dir() else "file",
                                    "size": st.st_size if e.is_file() else None})
                except OSError:
                    continue
            return entries

        entries = await asyncio.to_thread(_list)
        return {"path": str(p), "entries": entries, "count": len(entries)}

    async def verify(self, args, result, ctx):
        ok = Path(result["path"]).is_dir()
        return {"passed": ok, "checks": [f"directory exists: {ok}"]}


class ReadFile(Tool):
    name = "read_file"
    description = "Read a text file (or extract text from a PDF) inside an approved directory."
    risk_level = "low"

    class Args(ToolArgs):
        path: str = Field(description="file path")
        max_bytes: int | None = Field(default=None, description="optional read limit")

    def check(self, args, ctx):
        resolve_path(args.path, ctx.directories)

    async def run(self, args, ctx):
        p = resolve_path(args.path, ctx.directories)
        if not p.is_file():
            raise ToolError(f"file not found: {p}")
        limit = min(args.max_bytes or 10**9, int(ctx.limits.get("file_read_limit_bytes", 200000)))

        def _read() -> dict[str, Any]:
            raw = p.read_bytes()
            digest = _sha256(raw)
            if p.suffix.lower() == ".pdf":
                try:
                    from pypdf import PdfReader
                    reader = PdfReader(str(p))
                    text = "\n\n".join((pg.extract_text() or "") for pg in reader.pages)
                except Exception as exc:  # noqa: BLE001
                    raise ToolError(f"could not extract PDF text: {exc}") from exc
                kind = "pdf"
            else:
                if _is_binary(raw):
                    raise ToolError("binary file; only text and PDF files can be read")
                text = raw.decode("utf-8", errors="replace")
                kind = "text"
            truncated = len(text) > limit
            return {"path": str(p), "kind": kind, "size": len(raw), "sha256": digest,
                    "content": text[:limit], "truncated": truncated}

        return await asyncio.to_thread(_read)

    async def verify(self, args, result, ctx):
        p = Path(result["path"])
        same = p.is_file() and _sha256(p.read_bytes()) == result["sha256"]
        return {"passed": same, "checks": [f"file exists and content hash matches what was read: {same}"]}


class WriteFile(Tool):
    name = "write_file"
    description = "Write a UTF-8 text file inside a read-write approved directory."
    risk_level = "high"
    mutating = True

    class Args(ToolArgs):
        path: str = Field(description="file path")
        content: str = Field(description="full file content")
        overwrite: bool = Field(default=False, description="replace the file if it exists")

    def check(self, args, ctx):
        p = resolve_path(args.path, ctx.directories, write=True)
        resolve_path(str(p.parent), ctx.directories, write=True)
        if len(args.content.encode()) > 5_000_000:
            raise ToolError("content too large (max 5MB)")

    async def run(self, args, ctx):
        p = resolve_path(args.path, ctx.directories, write=True)
        if p.exists() and not args.overwrite:
            raise ToolError(f"file exists (set overwrite=true to replace): {p}")
        if p.exists() and p.is_dir():
            raise ToolError(f"path is a directory: {p}")
        if not p.parent.is_dir():
            raise ToolError(f"parent directory does not exist: {p.parent}")
        data = args.content.encode("utf-8")
        await asyncio.to_thread(p.write_bytes, data)
        return {"path": str(p), "bytes_written": len(data), "sha256": _sha256(data)}

    async def verify(self, args, result, ctx):
        p = Path(result["path"])
        ok = p.is_file() and _sha256(p.read_bytes()) == result["sha256"]
        return {"passed": ok, "checks": [f"file on disk matches written content: {ok}"]}


class CreateFolder(Tool):
    name = "create_folder"
    description = "Create a folder (and missing parents) inside a read-write approved directory."
    risk_level = "medium"
    mutating = True

    class Args(ToolArgs):
        path: str = Field(description="folder path")

    def check(self, args, ctx):
        resolve_path(args.path, ctx.directories, write=True)

    async def run(self, args, ctx):
        p = resolve_path(args.path, ctx.directories, write=True)
        existed = p.is_dir()
        await asyncio.to_thread(p.mkdir, parents=True, exist_ok=True)
        return {"path": str(p), "created": not existed}

    async def verify(self, args, result, ctx):
        ok = Path(result["path"]).is_dir()
        return {"passed": ok, "checks": [f"folder exists: {ok}"]}


def _walk(root: Path, max_files: int = 20000):
    n = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for f in filenames:
            n += 1
            if n > max_files:
                return
            yield Path(dirpath) / f


class SearchFiles(Tool):
    name = "search_files"
    description = "Find files by name pattern (glob, e.g. '*.pdf') under an approved directory, recursively."
    risk_level = "low"

    class Args(ToolArgs):
        directory: str = Field(description="directory to search")
        pattern: str = Field(description="glob pattern matched against file names, e.g. *.pdf")
        max_results: int = Field(default=100, ge=1, le=1000)

    def check(self, args, ctx):
        resolve_path(args.directory, ctx.directories)

    async def run(self, args, ctx):
        root = resolve_path(args.directory, ctx.directories)
        if not root.is_dir():
            raise ToolError(f"not a directory: {root}")

        def _search():
            out = []
            for f in _walk(root):
                if fnmatch.fnmatch(f.name.lower(), args.pattern.lower()):
                    try:  # never report anything that resolves outside the sandbox
                        resolve_path(str(f), ctx.directories)
                    except Exception:  # noqa: BLE001
                        continue
                    out.append({"path": str(f), "size": f.stat().st_size})
                    if len(out) >= args.max_results:
                        break
            return out

        matches = await asyncio.to_thread(_search)
        return {"directory": str(root), "pattern": args.pattern, "matches": matches, "count": len(matches)}

    async def verify(self, args, result, ctx):
        ok = all(Path(m["path"]).is_file() for m in result["matches"])
        return {"passed": ok, "checks": [f"all reported matches exist: {ok}"]}


class SearchFileContents(Tool):
    name = "search_file_contents"
    description = "Search text files under an approved directory for a phrase (case-insensitive)."
    risk_level = "low"

    class Args(ToolArgs):
        directory: str = Field(description="directory to search")
        query: str = Field(min_length=1, max_length=500, description="text to find")
        file_pattern: str = Field(default="*", description="glob filter for file names")
        max_results: int = Field(default=50, ge=1, le=500)

    def check(self, args, ctx):
        resolve_path(args.directory, ctx.directories)

    async def run(self, args, ctx):
        root = resolve_path(args.directory, ctx.directories)
        if not root.is_dir():
            raise ToolError(f"not a directory: {root}")
        needle = re.compile(re.escape(args.query), re.IGNORECASE)

        def _search():
            out = []
            for f in _walk(root):
                if not fnmatch.fnmatch(f.name.lower(), args.file_pattern.lower()):
                    continue
                try:
                    resolve_path(str(f), ctx.directories)
                    if f.stat().st_size > 2_000_000:
                        continue
                    raw = f.read_bytes()
                except Exception:  # noqa: BLE001
                    continue
                if _is_binary(raw):
                    continue
                for i, line in enumerate(raw.decode("utf-8", errors="replace").splitlines(), 1):
                    if needle.search(line):
                        out.append({"path": str(f), "line": i, "text": line.strip()[:300]})
                        if len(out) >= args.max_results:
                            return out
            return out

        hits = await asyncio.to_thread(_search)
        return {"directory": str(root), "query": args.query, "matches": hits, "count": len(hits)}
