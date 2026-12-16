"""Run model-written Python against MBPP's unit tests, inside a macOS sandbox.

Model output is untrusted code. Each program runs:
* under ``sandbox-exec`` with no network, and file writes allowed only in its own temp folder;
* with private folders (SSH keys, keychains, the hub's data, browsers) unreadable;
* as ``python -I`` (no user site-packages, no PYTHON* env), a clean environment, a CPU-time limit and
  a wall-clock timeout; output is capped.
Without sandbox-exec (not macOS) it refuses to run unless explicitly allowed with ``unsafe=True``.
"""
from __future__ import annotations

import os
import re
import resource
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HOME = str(Path.home())
PRIVATE = [".ssh", ".gnupg", ".aws", ".config", ".local-ai-hub", ".netrc", "Library/Keychains",
           "Library/Application Support/Google", "Library/Application Support/Firefox", "Library/Cookies",
           "Library/Mail", "Library/Messages", "Documents", "Desktop", "Downloads", "Pictures"]


def _profile(workdir: str) -> str:
    deny_reads = "\n".join(f'(deny file-read* (subpath "{HOME}/{p}"))' for p in PRIVATE)
    return f"""(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath "{workdir}") (subpath "/private{workdir}") (literal "/dev/null"))
{deny_reads}
"""


def interpreter() -> str:
    """The base Python install (stdlib only), not the project venv: it lives outside private folders."""
    exe = getattr(sys, "_base_executable", None) or sys.executable
    return str(Path(exe).resolve())


def extract_code(text: str) -> str:
    """The Python in a model reply: the first ```python block, else the whole reply."""
    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.S)
    blocks = re.findall(r"```(?:python|py)?\s*\n(.*?)```", text, flags=re.S)
    return (blocks[0] if blocks else text).strip()


def _limits() -> None:  # runs in the child before exec
    resource.setrlimit(resource.RLIMIT_CPU, (10, 10))
    resource.setrlimit(resource.RLIMIT_FSIZE, (10 << 20, 10 << 20))
    os.setsid()


def run_tests(code: str, tests: list[str], imports: list[str] | None = None, *, timeout: float = 15.0,
              unsafe: bool = False) -> dict[str, object]:
    """{"passed": bool, "error": str}: all asserts must pass."""
    sandbox = shutil.which("sandbox-exec")
    if sandbox is None and not unsafe:
        raise RuntimeError("sandbox-exec not found: refusing to run model-written code (pass --unsafe-exec "
                           "only inside a throwaway VM or container)")
    program = "\n".join([*(imports or []), code, "", *tests, "print('__ALL_PASSED__')"])
    with tempfile.TemporaryDirectory(prefix="mbpp-") as work:
        work = str(Path(work).resolve())
        (Path(work) / "prog.py").write_text(program)
        argv = [interpreter(), "-I", "prog.py"]
        if sandbox:
            argv = [sandbox, "-p", _profile(work), *argv]
        try:
            r = subprocess.run(argv, cwd=work, capture_output=True, timeout=timeout, preexec_fn=_limits,  # noqa: S603
                               env={"PATH": "/usr/bin:/bin", "HOME": work, "TMPDIR": work, "LANG": "C.UTF-8"})
        except subprocess.TimeoutExpired:
            return {"passed": False, "error": "timeout"}
        out = r.stdout.decode(errors="replace")[-4000:]
        err = r.stderr.decode(errors="replace")[-2000:]
        ok = r.returncode == 0 and "__ALL_PASSED__" in out
        return {"passed": ok, "error": "" if ok else (err.strip().splitlines() or [f"exit {r.returncode}"])[-1][:300]}
