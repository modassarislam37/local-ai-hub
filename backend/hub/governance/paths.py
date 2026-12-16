"""Filesystem sandbox: every path a tool touches must resolve inside an approved directory."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


class PermissionDenied(Exception):
    pass


@dataclass(frozen=True)
class ApprovedDir:
    path: Path  # fully resolved
    access: str  # read | readwrite


# Directories that may never be approved, regardless of user configuration.
_FORBIDDEN_ROOTS = [Path("/"), Path("/System"), Path("/bin"), Path("/sbin"), Path("/usr"),
                    Path("/etc"), Path("/private/etc"), Path("/dev"), Path("/proc")]


def validate_approved_dir(raw: str) -> Path:
    if not raw or "\x00" in raw:
        raise ValueError("invalid path")
    p = Path(os.path.expanduser(raw))
    if not p.is_absolute():
        raise ValueError("approved directories must be absolute paths")
    resolved = Path(os.path.realpath(p))
    if not resolved.is_dir():
        raise ValueError(f"not an existing directory: {resolved}")
    if resolved in _FORBIDDEN_ROOTS or resolved == Path.home().resolve():
        raise ValueError(f"refusing to approve a system or home root directory: {resolved}")
    for sensitive in (".ssh", ".gnupg", ".aws", "Library/Keychains"):
        s = (Path.home() / sensitive).resolve()
        if resolved == s or s in resolved.parents:
            raise ValueError(f"refusing to approve sensitive directory: {resolved}")
    return resolved


def resolve_path(raw: str, dirs: list[ApprovedDir], *, write: bool = False) -> Path:
    """Resolve a model-supplied path and ensure it is inside an approved directory.

    Relative paths are resolved against the first approved directory. Symlinks are
    resolved before the containment check, so links pointing outside are rejected.
    """
    if not dirs:
        raise PermissionDenied("no approved directories are configured")
    if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
        raise PermissionDenied("invalid path")
    p = Path(os.path.expanduser(raw.strip()))
    if not p.is_absolute():
        p = dirs[0].path / p
    resolved = Path(os.path.realpath(p))
    for d in dirs:
        if resolved == d.path or d.path in resolved.parents:
            if write and d.access != "readwrite":
                raise PermissionDenied(f"directory is read-only for agents: {d.path}")
            return resolved
    raise PermissionDenied(f"path is outside approved directories: {resolved}")
