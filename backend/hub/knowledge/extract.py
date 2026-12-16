"""Turn files into plain text, and plain text into overlapping passages (chunks).

Supported: text and code files, Markdown, HTML, PDF (pypdf) and Word .docx (read with the standard
library). Anything that looks like a secret (.env, keys, credentials) is never read, because passages
can end up in prompts.
"""
from __future__ import annotations

import html
import io
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".mdx", ".rst", ".org", ".tex", ".csv", ".tsv", ".json", ".jsonl", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".conf", ".xml", ".sql", ".log",
    ".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".go", ".rs", ".java", ".kt", ".swift", ".c", ".h", ".cc",
    ".cpp", ".hpp", ".cs", ".rb", ".php", ".sh", ".zsh", ".bash", ".lua", ".r", ".scala", ".css", ".scss",
    ".vue", ".svelte", ".dart",
}
HTML_EXT = {".html", ".htm"}
SUPPORTED = TEXT_EXT | HTML_EXT | {".pdf", ".docx"}
SKIP_DIRS = {".git", ".hg", ".svn", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build",
             ".next", ".cache", "target", ".idea", ".vscode", "Pods", ".terraform"}
SECRET_NAMES = re.compile(
    r"(^\.env(\..*)?$|^\.netrc$|^\.npmrc$|^\.pypirc$|^id_(rsa|dsa|ecdsa|ed25519)|\.pem$|\.key$|\.p12$|\.pfx$|"
    r"\.keystore$|^credentials|(^|[._-])(secrets?|passwords?|tokens?)([._-]|$))", re.I)
MAX_TEXT_BYTES = 3 * 1024 * 1024
MAX_BINARY_BYTES = 40 * 1024 * 1024
MAX_CHARS = 2_000_000  # per document, after extraction


class Unsupported(ValueError):
    pass


def is_secret(name: str) -> bool:
    return bool(SECRET_NAMES.search(name))


def wanted(path: Path) -> bool:
    return path.suffix.lower() in SUPPORTED and not is_secret(path.name) and not path.name.startswith(".")


def extract(name: str, data: bytes) -> str:
    """Plain text of a file, given its name (for the type) and bytes."""
    if is_secret(name):
        raise Unsupported("looks like a secrets file; not indexed")
    ext = Path(name).suffix.lower()
    if ext == ".pdf":
        if len(data) > MAX_BINARY_BYTES:
            raise Unsupported("PDF larger than 40 MB")
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception as exc:  # noqa: BLE001
                raise Unsupported("password-protected PDF") from exc
        pages = []
        for i, page in enumerate(reader.pages):
            t = (page.extract_text() or "").strip()
            if t:
                pages.append(f"[page {i + 1}]\n{t}")
        text = "\n\n".join(pages)
        if not text.strip():
            raise Unsupported("no text in this PDF (scanned images need OCR)")
        return text[:MAX_CHARS]
    if ext == ".docx":
        if len(data) > MAX_BINARY_BYTES:
            raise Unsupported("document larger than 40 MB")
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                xml = z.read("word/document.xml").decode("utf-8", errors="replace")
        except (zipfile.BadZipFile, KeyError) as exc:
            raise Unsupported("not a valid .docx file") from exc
        xml = re.sub(r"</w:p>", "\n", xml)
        xml = re.sub(r"<w:tab/>", "\t", xml)
        return html.unescape(re.sub(r"<[^>]+>", "", xml))[:MAX_CHARS]
    if ext in TEXT_EXT | HTML_EXT or not ext:
        if len(data) > MAX_TEXT_BYTES:
            raise Unsupported("text file larger than 3 MB")
        if b"\x00" in data[:4096]:
            raise Unsupported("binary file")
        text = data.decode("utf-8", errors="replace")
        if ext in HTML_EXT:
            text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
            text = re.sub(r"(?i)<(br|/p|/div|/h[1-6]|/li|/tr)[^>]*>", "\n", text)
            text = html.unescape(re.sub(r"<[^>]+>", " ", text))
            text = re.sub(r"[ \t]+", " ", text)
        return text[:MAX_CHARS]
    raise Unsupported(f"{ext} files are not supported")


@dataclass
class Chunk:
    heading: str
    text: str


_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


def chunk(text: str, size: int = 1100, overlap: int = 150, max_chunks: int = 3000) -> list[Chunk]:
    """Split on Markdown headings, then paragraphs, into passages of about ``size`` characters.

    Consecutive passages share ``overlap`` characters so a fact on a boundary is in one of them whole."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    sections: list[tuple[str, str]] = []
    heading, buf = "", []
    for line in text.split("\n"):
        m = _HEADING.match(line)
        if m:
            if "".join(buf).strip():
                sections.append((heading, "\n".join(buf)))
            heading, buf = m.group(2)[:300], []
        else:
            buf.append(line)
    if "".join(buf).strip():
        sections.append((heading, "\n".join(buf)))

    out: list[Chunk] = []
    for head, body in sections:
        paras = [p.strip() for p in re.split(r"\n\s*\n", body) if p.strip()]
        cur = ""
        for para in paras:
            while len(para) > size:  # a single huge paragraph: cut at a sentence or space
                cut = max(para.rfind(". ", 0, size), para.rfind(" ", 0, size))
                cut = cut + 1 if cut > size // 2 else size
                piece, para = para[:cut].strip(), para[max(0, cut - overlap):].strip()
                if cur:
                    out.append(Chunk(head, cur))
                    cur = ""
                out.append(Chunk(head, piece))
            if cur and len(cur) + len(para) + 2 > size:
                out.append(Chunk(head, cur))
                tail = cur[-overlap:]
                sp = tail.find(" ")
                cur = (tail[sp + 1:] if sp >= 0 else tail) + "\n\n" + para
            else:
                cur = f"{cur}\n\n{para}" if cur else para
        if cur.strip():
            out.append(Chunk(head, cur))
        if len(out) >= max_chunks:
            break
    return out[:max_chunks]


def title_of(name: str, text: str) -> str:
    for line in text.splitlines()[:30]:
        m = _HEADING.match(line)
        if m:
            return m.group(2)[:300]
    return Path(name).name[:300]
