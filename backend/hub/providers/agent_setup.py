"""Install and sign in to agent apps from the dashboard, so no Terminal is needed.

* Install: ``npm install -g <official package>``.
* Sign in: run the app's own login flow. The app opens its vendor's sign-in page in your browser,
  you sign in there, and the app stores its own credentials. The hub only shows progress and any
  link or device code the app prints. It never reads, copies or stores the credentials.

Jobs run in the background; the UI polls ``GET /api/subscriptions/jobs/{id}``.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from hub.core.audit import audit
from hub.tools.cli_agents import cli_env, find_cli

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07")
URL = re.compile(r"https://[^\s'\"<>)\]]+")
CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")  # device codes such as ABCD-1234
LOG_LIMIT = 20_000


@dataclass
class SetupStep:
    argv: list[str]  # argv[0] is a program name, resolved on the hub's search path
    stdin: str | None = None
    timeout: int = 600
    prepare: str | None = None  # name of a function in PREPARE, run before the command


@dataclass
class Job:
    id: str
    agent: str
    action: str  # install | login
    status: str = "running"  # running | succeeded | failed | cancelled
    log: str = ""
    urls: list[str] = field(default_factory=list)
    codes: list[str] = field(default_factory=list)
    message: str = ""
    task: asyncio.Task | None = None

    def as_dict(self) -> dict:
        return {"id": self.id, "agent": self.agent, "action": self.action, "status": self.status,
                "log": self.log[-4000:], "urls": self.urls, "codes": self.codes, "message": self.message}


# --------------------------------------------------------------------------- per-agent recipes
NPM_PACKAGE = {"claude": "@anthropic-ai/claude-code", "codex": "@openai/codex", "gemini": "@google/gemini-cli",
               "qwen": "@qwen-code/qwen-code", "copilot": "@github/copilot"}

LOGIN: dict[str, SetupStep] = {
    "claude": SetupStep(["claude", "auth", "login", "--claudeai"], timeout=600),
    "codex": SetupStep(["codex", "login"], timeout=600),
    "copilot": SetupStep(["copilot", "login"], timeout=900),
}
LOGIN_HELP = {"gemini": "Personal Google accounts no longer work with Gemini CLI (Google's change). Use a free "
                        "Gemini API key from aistudio.google.com/apikey on Connections → Cloud AI with an API key.",
              "qwen": "Qwen Code can only be signed in from its own window for now: open it once with `qwen` "
                      "and choose how to sign in. After that the hub can use it."}


def _gemini_google_login() -> str | None:
    """Select "Sign in with Google" in ~/.gemini/settings.json (what Gemini's own menu writes)."""
    path = Path(os.environ.get("HOME", str(Path.home()))) / ".gemini" / "settings.json"
    data: dict = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text() or "{}")
        except json.JSONDecodeError:
            return f"{path} is not plain JSON; left unchanged. Pick 'Sign in with Google' in Gemini itself."
    auth = data.setdefault("security", {}).setdefault("auth", {})
    if auth.get("selectedType") and auth["selectedType"] != "oauth-personal":
        return None  # the user chose another sign-in method; respect it
    auth["selectedType"] = "oauth-personal"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2))
    return None


PREPARE = {"gemini_google_login": _gemini_google_login}


def install_step(agent: str, package: str | None = None) -> SetupStep | None:
    pkg = package or NPM_PACKAGE.get(agent)
    return SetupStep(["npm", "install", "-g", pkg], timeout=900) if pkg else None


# --------------------------------------------------------------------------- job runner
_jobs: dict[str, Job] = {}


def get_job(job_id: str) -> Job | None:
    return _jobs.get(job_id)


def running_job(agent: str) -> Job | None:
    return next((j for j in _jobs.values() if j.agent == agent and j.status == "running"), None)


def start(agent: str, action: str, step: SetupStep, workdir: Path) -> Job:
    job = Job(id=uuid.uuid4().hex[:12], agent=agent, action=action)
    _jobs[job.id] = job
    for old in [j for j in _jobs.values() if j.status != "running"][:-20]:  # keep the last few
        _jobs.pop(old.id, None)
    job.task = asyncio.get_running_loop().create_task(_run(job, step, workdir))
    return job


def cancel(job_id: str) -> bool:
    j = _jobs.get(job_id)
    if j and j.task and j.status == "running":
        j.task.cancel()
        return True
    return False


def _add(job: Job, text: str) -> None:
    text = ANSI.sub("", text).replace("\r", "\n")
    job.log = (job.log + text)[-LOG_LIMIT:]
    for u in URL.findall(text):
        u = u.rstrip(".,;")
        if u not in job.urls:
            job.urls.append(u)
    for c in CODE.findall(text):
        if c not in job.codes:
            job.codes.append(c)


async def _run(job: Job, step: SetupStep, workdir: Path) -> None:
    exe = find_cli(step.argv[0])
    if exe is None:
        job.status, job.message = "failed", f"'{step.argv[0]}' was not found on this Mac."
        return
    if step.prepare:
        problem = PREPARE[step.prepare]()
        if problem:
            _add(job, problem + "\n")
    env = cli_env()
    workdir.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        exe, *step.argv[1:], cwd=str(workdir), env=env, stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT, start_new_session=True)
    if step.stdin:
        proc.stdin.write(step.stdin.encode())
        await proc.stdin.drain()

    async def pump() -> None:
        while chunk := await proc.stdout.read(1024):
            _add(job, chunk.decode(errors="replace"))

    try:
        await asyncio.wait_for(asyncio.gather(pump(), proc.wait()), timeout=step.timeout)
    except asyncio.TimeoutError:
        proc.kill()
        job.status, job.message = "failed", f"Stopped after {step.timeout // 60} minutes without finishing."
    except asyncio.CancelledError:
        proc.kill()
        job.status, job.message = "cancelled", "Cancelled."
    else:
        ok = proc.returncode == 0
        job.status = "succeeded" if ok else "failed"
        job.message = "Done." if ok else f"Finished with an error (exit {proc.returncode}). See the log."
    finally:
        if proc.returncode is None:
            await proc.wait()
        audit("provider", f"agent_{job.action}", f"{job.agent} {job.action}: {job.status}",
              level="info" if job.status == "succeeded" else "warning")
