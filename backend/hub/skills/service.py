"""Skills: the agents' procedural memory ("how to do X").

Same format as Hermes Agent (MIT, see third_party/hermes-agent/NOTICE.md): a skill is a
folder with a ``SKILL.md`` (YAML front matter with ``name`` and ``description``, then
Markdown) plus optional ``references/ templates/ scripts/ assets/`` files.

Two roots are searched. ``<data_dir>/skills`` holds your own and agent-made skills and is
writable. ``hub/skills/bundled`` holds the Hermes library and is read-only: editing a bundled
skill copies it into the user root first, where it then shadows the bundled one.
Agents see a short index (name + description) and load a full skill with ``skill_view``
only when it is relevant (progressive disclosure).
"""
from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from hub.core.config import get_settings

BUNDLED_ROOT = Path(__file__).resolve().parent / "bundled"
ALLOWED_SUBDIRS = {"references", "templates", "scripts", "assets"}
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
CATEGORY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_SKILL_CHARS = 100_000
MAX_FILE_CHARS = 500_000
INDEX_DESC_LIMIT = 160


class SkillError(Exception):
    pass


def user_root() -> Path:
    root = get_settings().data_dir / "skills"
    root.mkdir(parents=True, exist_ok=True)
    return root


@dataclass
class Skill:
    name: str
    description: str
    category: str
    source: str  # user | bundled
    dir: Path
    meta: dict[str, Any] = field(default_factory=dict)

    @property
    def tags(self) -> list[str]:
        h = (self.meta.get("metadata") or {}).get("hermes") or {}
        tags = h.get("tags") or self.meta.get("tags") or []
        return [str(t) for t in tags] if isinstance(tags, list) else []

    def files(self) -> list[str]:
        out = []
        for sub in sorted(ALLOWED_SUBDIRS):
            d = self.dir / sub
            if d.is_dir():
                out += sorted(str(p.relative_to(self.dir)) for p in d.rglob("*")
                              if p.is_file() and "__pycache__" not in p.parts)
        return out


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    try:
        meta = yaml.safe_load(text[3:end]) or {}
    except yaml.YAMLError:
        meta = {}
    body = text[end + 4:].lstrip("\n")
    return (meta if isinstance(meta, dict) else {}), body


def _load(skill_md: Path, root: Path, source: str) -> Skill | None:
    try:
        meta, body = parse_frontmatter(skill_md.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    d = skill_md.parent
    name = str(meta.get("name") or d.name).strip()
    desc = str(meta.get("description") or "").strip()
    if not desc:
        first = next((ln.strip("# ").strip() for ln in body.splitlines() if ln.strip()), "")
        desc = first[:200]
    rel = d.relative_to(root).parts
    category = rel[0] if len(rel) > 1 else "general"
    return Skill(name=name, description=desc, category=category, source=source, dir=d, meta=meta)


def _scan(root: Path, source: str) -> list[Skill]:
    if not root.is_dir():
        return []
    out = []
    for md in sorted(root.rglob("SKILL.md")):
        if any(p in ALLOWED_SUBDIRS for p in md.relative_to(root).parts[:-1]):
            continue  # a SKILL.md inside references/ etc. is a file, not a skill
        s = _load(md, root, source)
        if s is not None:
            out.append(s)
    return out


def all_skills() -> list[Skill]:
    """User skills first; a user skill shadows a bundled one with the same name."""
    seen: set[str] = set()
    out = []
    for s in _scan(user_root(), "user") + _scan(BUNDLED_ROOT, "bundled"):
        if s.name not in seen:
            seen.add(s.name)
            out.append(s)
    return sorted(out, key=lambda s: (s.category, s.name))


def find(name: str) -> Skill:
    for s in all_skills():
        if s.name == name:
            return s
    raise SkillError(f"skill '{name}' not found. Use skills_list to see available skills.")


def skill_dict(s: Skill, disabled: set[str] | None = None, with_content: bool = False) -> dict[str, Any]:
    d = {"name": s.name, "description": s.description, "category": s.category, "source": s.source,
         "tags": s.tags, "version": s.meta.get("version"), "author": s.meta.get("author"),
         "files": s.files(), "enabled": s.name not in (disabled or set())}
    if with_content:
        d["content"] = (s.dir / "SKILL.md").read_text(encoding="utf-8", errors="replace")
    return d


def index(disabled: set[str], max_chars: int = 6000) -> str:
    """Compact skill index for system prompts."""
    lines, used = [], 0
    current = None
    for s in all_skills():
        if s.name in disabled:
            continue
        if s.category != current:
            current = s.category
            lines.append(f"[{current}]")
        desc = s.description if len(s.description) <= INDEX_DESC_LIMIT else s.description[:INDEX_DESC_LIMIT] + "…"
        line = f"- {s.name}: {desc}"
        if used + len(line) > max_chars:
            lines.append("- … more skills: call skills_list")
            break
        lines.append(line)
        used += len(line)
    return "\n".join(lines)


def read_skill_file(name: str, file_path: str | None = None) -> dict[str, Any]:
    s = find(name)
    if not file_path or file_path == "SKILL.md":
        return {"name": s.name, "content": (s.dir / "SKILL.md").read_text(encoding="utf-8", errors="replace"),
                "files": s.files()}
    target = _safe_sub(s.dir, file_path)
    if not target.is_file():
        raise SkillError(f"file not found in skill '{name}': {file_path}")
    data = target.read_bytes()
    if b"\x00" in data[:4096]:
        raise SkillError("binary file; not shown")
    return {"name": s.name, "file": file_path, "content": data.decode("utf-8", errors="replace")[:MAX_FILE_CHARS]}


# --------------------------------------------------------------------------- writing
def _safe_sub(skill_dir: Path, file_path: str) -> Path:
    rel = Path(file_path)
    if rel.is_absolute() or ".." in rel.parts or not rel.parts or rel.parts[0] not in ALLOWED_SUBDIRS \
            or len(rel.parts) < 2:
        raise SkillError(f"file_path must be inside one of {sorted(ALLOWED_SUBDIRS)}, e.g. references/notes.md")
    target = (skill_dir / rel).resolve()
    if skill_dir.resolve() not in target.parents:
        raise SkillError("file_path escapes the skill folder")
    return target


def _writable(name: str) -> Skill:
    """The user-root copy of a skill, copying a bundled skill on first write."""
    s = find(name)
    if s.source == "user":
        return s
    dest = user_root() / s.category / s.dir.name
    if dest.exists():
        raise SkillError(f"a folder already exists at {dest}")
    shutil.copytree(s.dir, dest, ignore=shutil.ignore_patterns("__pycache__"))
    loaded = _load(dest / "SKILL.md", user_root(), "user")
    assert loaded is not None
    return loaded


def _compose(name: str, content: str | None, description: str | None) -> str:
    if content and content.lstrip().startswith("---"):
        meta, body = parse_frontmatter(content.lstrip())
        if not meta.get("description"):
            raise SkillError("SKILL.md front matter needs a 'description'")
        if meta.get("name") and meta["name"] != name:
            raise SkillError(f"front matter name '{meta['name']}' does not match '{name}'")
        if not body.strip():
            raise SkillError("SKILL.md needs instructions after the front matter")
        text = content.lstrip()
    else:
        if not description:
            raise SkillError("give a description (or full SKILL.md content with front matter)")
        if not (content or "").strip():
            raise SkillError("skill content (instructions) is empty")
        fm = yaml.safe_dump({"name": name, "description": description, "version": "1.0.0"},
                            sort_keys=False, allow_unicode=True)
        text = f"---\n{fm}---\n\n{content.strip()}\n"
    if len(text) > MAX_SKILL_CHARS:
        raise SkillError(f"SKILL.md too large (max {MAX_SKILL_CHARS} characters)")
    return text


def create(name: str, content: str | None = None, description: str | None = None,
           category: str | None = None) -> Skill:
    if not NAME_RE.match(name):
        raise SkillError("name must be lowercase letters, digits, '.', '_' or '-' (max 64)")
    if any(s.name == name for s in all_skills()):
        raise SkillError(f"skill '{name}' already exists; use edit or patch")
    category = category or "custom"
    if not CATEGORY_RE.match(category):
        raise SkillError("category must be lowercase letters, digits, '_' or '-'")
    text = _compose(name, content, description)
    d = user_root() / category / name
    d.mkdir(parents=True, exist_ok=False)
    (d / "SKILL.md").write_text(text, encoding="utf-8")
    return find(name)


def edit(name: str, content: str | None = None, description: str | None = None) -> Skill:
    s = _writable(name)
    text = _compose(name, content, description)
    (s.dir / "SKILL.md").write_text(text, encoding="utf-8")
    return find(name)


def patch(name: str, old_string: str, new_string: str, file_path: str | None = None) -> Skill:
    if not old_string:
        raise SkillError("old_string is empty")
    s = _writable(name)
    target = s.dir / "SKILL.md" if not file_path or file_path == "SKILL.md" else _safe_sub(s.dir, file_path)
    if not target.is_file():
        raise SkillError(f"file not found: {file_path}")
    text = target.read_text(encoding="utf-8")
    n = text.count(old_string)
    if n != 1:
        raise SkillError(f"old_string must match exactly once (found {n} matches)")
    text = text.replace(old_string, new_string, 1)
    if target.name == "SKILL.md" and target.parent == s.dir:
        meta, _ = parse_frontmatter(text)
        if not meta.get("description"):
            raise SkillError("the patch would remove the front matter description")
    target.write_text(text, encoding="utf-8")
    return find(name)


def delete(name: str) -> None:
    s = find(name)
    if s.source != "user":
        raise SkillError("bundled skills cannot be deleted; disable them instead")
    shutil.rmtree(s.dir)


def write_file(name: str, file_path: str, content: str) -> str:
    if len(content) > MAX_FILE_CHARS:
        raise SkillError(f"file too large (max {MAX_FILE_CHARS} characters)")
    s = _writable(name)
    target = _safe_sub(s.dir, file_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target)


def remove_file(name: str, file_path: str) -> None:
    s = _writable(name)
    target = _safe_sub(s.dir, file_path)
    if not target.is_file():
        raise SkillError(f"file not found: {file_path}")
    target.unlink()
