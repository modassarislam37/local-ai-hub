"""Personal agent connections: answer through official AI agent CLIs signed in to your own account.

Built in: Claude Code (Claude Pro/Max), Codex (ChatGPT), Gemini CLI (Google account), Qwen Code
(Qwen account), GitHub Copilot CLI (Copilot plan). Any other agent CLI can be added as a *custom*
agent (a command line you define).

The hub never reads, copies or relays the CLIs' login tokens. Each request runs the official
program the way its vendor intended, in an empty sandbox folder, read-only/plan mode, with
API-key variables removed (only HOME, USER, LANG and PATH are passed), so your own sign-in is used.

Guard rails (keep usage personal and human-paced):
* only APIs owned by the account that connected an agent can use it (gateway check);
* one request at a time per agent, and an hourly cap (setting ``subscription_max_per_hour``);
* never picked automatically as a fallback model;
* usage-limit errors are recognised, so a fallback route can answer instead.
"""
from __future__ import annotations

import asyncio
import json
import re
import tempfile
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from pathlib import Path

from hub.core.config import get_settings
from hub.providers.base import (ChatMessage, ChatOptions, ChatResult, HealthResult, ModelInfo, ModelProvider,
                                ProviderError)
from hub.tools.cli_agents import _run, find_cli

KIND = "cli_agent"
LEGACY_KINDS = {"claude_subscription": "claude", "codex_subscription": "codex"}
PERSONAL_KINDS = (KIND, *LEGACY_KINDS)
DEFAULT_MAX_PER_HOUR = 60
TEST_PROMPT = "Reply with exactly the word OK and nothing else."
SLUG = re.compile(r"^[a-z][a-z0-9-]{1,30}$")

_locks: dict[str, asyncio.Lock] = {}
_recent: dict[str, deque[float]] = {}
_LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "hit your limit", "quota", "too many requests",
                "resource_exhausted", "429")


@dataclass
class Call:
    argv: list[str]
    stdin: bytes | None = None
    outfile: Path | None = None


@dataclass
class CliSpec:
    id: str
    label: str
    binary: str
    account: str  # what you sign in with
    install_hint: str
    models: dict[str, str | None]  # hub model name -> value for the CLI's model flag (None = its default)
    build: Callable[[CliSpec, str, str | None, str, Path], Call]
    parse: Callable[[int, str, str, Path | None], str]
    status_argv: list[str] | None = None
    status_ok: Callable[[int, str, str], tuple[bool, str]] | None = None
    custom: bool = False
    config: dict = field(default_factory=dict)

    @property
    def default_model(self) -> str:
        return next(iter(self.models))

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "binary": self.binary, "account": self.account,
                "install_hint": self.install_hint, "models": list(self.models), "custom": self.custom,
                **({"config": self.config} if self.custom else {})}


def _full_prompt(system: str, prompt: str) -> str:
    return f"Instructions:\n{system}\n\n---\n\n{prompt}" if system else prompt


def _limit_or(cli: str, text: str, fallback: str) -> ProviderError:
    if any(w in text.lower() for w in _LIMIT_WORDS):
        return ProviderError(f"{cli}: your plan's usage limit was reached. {text[:300]}")
    return ProviderError(fallback)


# --------------------------------------------------------------------------- built-in agents
def _claude_build(spec, prompt, model, system, tmp):
    argv = [spec.binary, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config",
            "--setting-sources", "", "--no-session-persistence", "--max-turns", "1"]
    if system:
        (tmp / "system.txt").write_text(system)
        argv += ["--system-prompt-file", str(tmp / "system.txt")]
    if model:
        argv += ["--model", model]
    return Call(argv, prompt.encode())


def _claude_parse(code, out, err, _):
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError):
        text = (out + err).strip()
        raise _limit_or("Claude Code", text, f"Claude Code failed (exit {code}): {text[:500]}") from None
    if data.get("is_error"):
        text = str(data.get("result") or data.get("subtype") or "error")
        raise _limit_or("Claude Code", text, f"Claude Code error: {text[:500]}")
    return str(data.get("result", ""))


def _claude_status(code, out, err):
    try:
        data = json.loads(out or "{}")
    except json.JSONDecodeError:
        return False, f"could not read Claude Code's sign-in status: {(out + err)[:200]}"
    if not data.get("loggedIn"):
        return False, "Claude Code is not signed in. Run `claude` once in Terminal and log in."
    return True, f"Claude Code · {data.get('authMethod', 'signed in')}"


def _codex_build(spec, prompt, model, system, tmp):
    last = tmp / "last.txt"
    argv = [spec.binary, "exec", "--skip-git-repo-check", "-C", str(sandbox_dir(spec.id)),
            "--sandbox", "read-only", "--output-last-message", str(last)]
    if model:
        argv += ["-m", model]
    return Call([*argv, "-"], _full_prompt(system, prompt).encode(), last)


def _codex_parse(code, out, err, outfile):
    final = outfile.read_text(errors="replace").strip() if outfile and outfile.is_file() else ""
    if code != 0 or not final:
        text = (err or out).strip()
        raise _limit_or("Codex", text, f"Codex failed (exit {code}): {text[-500:]}")
    return final


def _codex_status(code, out, err):
    text = (out + err).strip()
    if code != 0 or "not logged in" in text.lower():
        return False, "Codex is not signed in. Run `codex login` in Terminal."
    return True, f"Codex · {text[:60]}"


def _gemini_like_build(spec, prompt, model, system, tmp):
    # The message goes on stdin; -p makes the run non-interactive and is appended to stdin.
    argv = [spec.binary, "-p", "(Reply to the message above. Give only the reply.)",
            "--output-format", "json", "--approval-mode", "plan"]
    if spec.id == "gemini":
        # The sandbox folder is empty; without this Gemini drops read-only "plan" mode in untrusted folders.
        argv.append("--skip-trust")
    if model:
        argv += ["-m", model]
    return Call(argv, _full_prompt(system, prompt).encode())


def _json_tail(out: str):
    """Parse the JSON document in out, skipping notice lines printed before it."""
    starts = [i for i, ch in enumerate(out) if ch in "{[" and (i == 0 or out[i - 1] == "\n")]
    for i in starts:
        try:
            return json.loads(out[i:])
        except json.JSONDecodeError:
            continue
    return json.loads(out)


GEMINI_PERSONAL_ENDED = (
    "Google no longer lets personal Google accounts use Gemini CLI (it now points to its Antigravity apps). "
    "Free alternative: get a free Gemini API key at aistudio.google.com/apikey and add it on Connections → "
    "Cloud AI with an API key → Google Gemini, then use \"Turn any model into an agent API\".")


def _gemini_parse(code, out, err, _):
    if "no longer supported for Gemini Code Assist for individuals" in out + err:
        raise ProviderError(GEMINI_PERSONAL_ENDED)
    try:
        data = _json_tail(out)
    except json.JSONDecodeError:
        text = (out + err).strip()
        raise _limit_or("Gemini CLI", text, f"Gemini CLI failed (exit {code}): {text[-500:]}") from None
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, dict) and (error.get("code") == 41 or "Auth method" in str(error.get("message"))):
        raise ProviderError("Gemini CLI is not signed in yet. Open Terminal, run `gemini`, choose "
                            "\"Sign in with Google\" and finish in the browser, then type /quit and try again.")
    if error or code != 0:
        text = json.dumps(error) if error else err
        raise _limit_or("Gemini CLI", text, f"Gemini CLI error: {text[:500]}")
    return str(data.get("response", ""))


def _qwen_parse(code, out, err, _):
    try:
        data = _json_tail(out)
        items = data if isinstance(data, list) else [data]
        res = next(i for i in reversed(items) if isinstance(i, dict) and i.get("type") == "result")
    except (json.JSONDecodeError, StopIteration):
        text = (out + err).strip()
        raise _limit_or("Qwen Code", text, f"Qwen Code failed (exit {code}): {text[-500:]}") from None
    if res.get("is_error"):
        text = str(res.get("result") or res.get("terminal_reason") or "error")
        raise _limit_or("Qwen Code", text, f"Qwen Code error: {text[:500]}")
    return str(res.get("result", ""))


def _copilot_build(spec, prompt, model, system, tmp):
    # Non-interactive: tools that need approval are denied (no --allow-* flags are ever passed).
    argv = [spec.binary, f"--prompt={_full_prompt(system, prompt)}", "-s", "--no-ask-user"]
    if model:
        argv.append(f"--model={model}")
    return Call(argv, None)


def _text_parse(name):
    def parse(code, out, err, _):
        if code != 0 or not out.strip():
            text = (err or out).strip()
            raise _limit_or(name, text, f"{name} failed (exit {code}): {text[-500:]}")
        return out.strip()
    return parse


BUILTIN: dict[str, CliSpec] = {s.id: s for s in (
    CliSpec("claude", "Claude (subscription)", "claude", "Claude Pro / Max",
            "Install Claude Code (https://claude.com/claude-code), run `claude` once and log in.",
            {"claude-subscription": None, "claude-subscription-sonnet": "sonnet",
             "claude-subscription-opus": "opus", "claude-subscription-haiku": "haiku"},
            _claude_build, _claude_parse, ["auth", "status", "--json"], _claude_status),
    CliSpec("codex", "ChatGPT / Codex (subscription)", "codex", "ChatGPT Plus / Pro",
            "Install Codex (`npm install -g @openai/codex`), then run `codex login`.",
            {"codex-subscription": None}, _codex_build, _codex_parse, ["login", "status"], _codex_status),
    CliSpec("gemini", "Gemini CLI (Google Cloud account)", "gemini",
            "Google Cloud / Workspace project (personal Google accounts are no longer supported by Google)",
            "Install Gemini CLI (`npm install -g @google/gemini-cli`). For a personal Google account, use a free "
            "Gemini API key instead (Connections → Cloud AI with an API key).",
            {"gemini-cli": None, "gemini-cli-pro": "pro", "gemini-cli-flash": "flash"},
            _gemini_like_build, _gemini_parse),
    CliSpec("qwen", "Qwen Code (Qwen account)", "qwen", "Qwen account",
            "Install Qwen Code (`npm install -g @qwen-code/qwen-code`), run `qwen` once and sign in.",
            {"qwen-code": None}, _gemini_like_build, _qwen_parse),
    CliSpec("copilot", "GitHub Copilot (subscription)", "copilot", "GitHub Copilot plan",
            "Install Copilot CLI (`npm install -g @github/copilot`), then run `copilot login`.",
            {"copilot-cli": None}, _copilot_build, _text_parse("Copilot CLI")),
)}


# --------------------------------------------------------------------------- custom agents
def _custom_spec(cfg: dict) -> CliSpec:
    """A user-defined agent CLI. args may contain {prompt} and {model}; without {prompt} the
    message goes on stdin. output: "text", or "json" with json_field (dot path, e.g. result or data.text)."""
    args: list[str] = list(cfg.get("args") or [])
    output, json_field = cfg.get("output", "text"), cfg.get("json_field") or "result"
    label = cfg.get("label") or cfg["id"]

    def build(spec, prompt, model, system, tmp):
        full = _full_prompt(system, prompt)
        argv = [spec.binary]
        for a in args:
            if "{model}" in a and not model:
                continue
            argv.append(a.replace("{prompt}", full).replace("{model}", model or ""))
        return Call(argv, None if any("{prompt}" in a for a in args) else full.encode())

    def parse(code, out, err, _):
        if code != 0:
            text = (err or out).strip()
            raise _limit_or(label, text, f"{label} failed (exit {code}): {text[-500:]}")
        if output != "json":
            if not out.strip():
                raise ProviderError(f"{label} returned nothing")
            return out.strip()
        try:
            data = json.loads(out.strip().splitlines()[-1] if "\n" in out.strip() else out)
            for part in json_field.split("."):
                data = data[int(part)] if isinstance(data, list) else data[part]
        except (json.JSONDecodeError, KeyError, IndexError, ValueError, TypeError) as exc:
            raise ProviderError(f"{label}: could not read '{json_field}' from its JSON output ({exc})") from exc
        return str(data)

    slug = cfg["id"]
    models = {f"{slug}-cli": None, **{f"{slug}-{m}": m for m in cfg.get("models") or []}}
    return CliSpec(slug, label, cfg["binary"], cfg.get("account") or "your own account",
                   cfg.get("install_hint") or f"Install `{cfg['binary']}` and sign in to it.", models, build, parse,
                   custom=True, config=cfg)


def custom_configs() -> list[dict]:
    from hub.core.settings_store import get_setting
    try:
        return list(get_setting("custom_cli_agents") or [])
    except Exception:  # noqa: BLE001
        return []


def all_specs() -> dict[str, CliSpec]:
    specs = dict(BUILTIN)
    for cfg in custom_configs():
        try:
            if cfg.get("id") not in BUILTIN:
                specs[cfg["id"]] = _custom_spec(cfg)
        except (KeyError, TypeError):
            continue
    return specs


def spec_for(agent_id: str) -> CliSpec:
    s = all_specs().get(agent_id)
    if s is None:
        raise ProviderError(f"unknown agent connection '{agent_id}'")
    return s


# --------------------------------------------------------------------------- provider
def sandbox_dir(cli: str) -> Path:
    d = get_settings().data_dir / "subscription-sandbox" / cli
    d.mkdir(parents=True, exist_ok=True)
    return d


def _max_per_hour() -> int:
    from hub.core.settings_store import get_setting
    try:
        return int(get_setting("subscription_max_per_hour"))
    except Exception:  # noqa: BLE001
        return DEFAULT_MAX_PER_HOUR


def _take_slot(cli: str, label: str) -> None:
    now = time.monotonic()
    q = _recent.setdefault(cli, deque())
    while q and now - q[0] > 3600:
        q.popleft()
    cap = _max_per_hour()
    if len(q) >= cap:
        raise ProviderError(f"{label}: the hub's limit of {cap} requests per hour was reached. "
                            "It keeps your personal plan's use human-paced; change it in Settings.")
    q.append(now)


def as_prompt(messages: list[ChatMessage], json_mode: bool) -> tuple[str, str]:
    """(system prompt, user prompt). Earlier turns are written out as a transcript."""
    system = "\n\n".join(m.content for m in messages if m.role == "system")
    turns = [m for m in messages if m.role != "system"]
    if len(turns) == 1 and turns[0].role == "user":
        prompt = turns[0].content
    else:
        lines = [f"{'User' if m.role == 'user' else 'Assistant'}: {m.content}" for m in turns]
        prompt = ("Conversation so far:\n\n" + "\n\n".join(lines)
                  + "\n\nReply to the last User message as the Assistant. Give only the reply.")
    if json_mode:
        prompt += "\n\nRespond with a single JSON object only, no other text."
    return system, prompt


def agent_id_of(kind: str, base_url: str) -> str:
    return LEGACY_KINDS.get(kind) or base_url.removeprefix("cli://")


class CliAgentProvider(ModelProvider):
    """One personal agent connection. base_url is ``cli://<agent id>``."""
    kind = KIND

    @property
    def agent_id(self) -> str:
        return self.base_url.removeprefix("cli://")

    def _spec(self) -> tuple[CliSpec, str]:
        spec = spec_for(self.agent_id)
        exe = find_cli(spec.binary) if "/" not in spec.binary else (spec.binary if Path(spec.binary).is_file() else None)
        if exe is None:
            raise ProviderError(f"'{spec.binary}' is not installed on this Mac. {spec.install_hint}")
        return spec, exe

    @property
    def _timeout(self) -> int:
        return int(max(self.timeout, 300))

    async def health(self) -> HealthResult:
        start = time.perf_counter()
        try:
            spec, exe = self._spec()
        except ProviderError as exc:
            return HealthResult(ok=False, error=str(exc))
        if not spec.status_argv:
            return HealthResult(ok=True, latency_ms=0, version=f"{spec.label} · installed")
        try:
            code, out, err = await _run([exe, *spec.status_argv], str(sandbox_dir(spec.id)), 30)
        except (asyncio.TimeoutError, OSError) as exc:
            return HealthResult(ok=False, error=f"could not read {spec.label}'s sign-in status ({exc})")
        ok, msg = spec.status_ok(code, out, err) if spec.status_ok else (code == 0, "")
        return (HealthResult(ok=True, latency_ms=(time.perf_counter() - start) * 1000, version=msg) if ok
                else HealthResult(ok=False, error=msg))

    async def list_models(self) -> list[ModelInfo]:
        spec = spec_for(self.agent_id)
        return [ModelInfo(name=n, family="personal agent", details={"cli": spec.id, "cli_model": m or "default"})
                for n, m in spec.models.items()]

    def stream_chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> AsyncIterator[str]:
        async def gen() -> AsyncIterator[str]:
            res = await self.chat(model, messages, options)
            yield res.content  # agent CLIs answer in one piece
        return gen()

    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult:
        spec, exe = self._spec()
        if model not in spec.models:
            raise ProviderError(f"unknown model '{model}' for {spec.label}")
        async with _locks.setdefault(spec.id, asyncio.Lock()):  # one request at a time per agent
            _take_slot(spec.id, spec.label)
            system, prompt = as_prompt(messages, options.json_mode)
            runner = CliSpec(**{**spec.__dict__, "binary": exe})
            with tempfile.TemporaryDirectory() as tmp:
                call = spec.build(runner, prompt, spec.models[model], system, Path(tmp))
                try:
                    code, out, err = await _run(call.argv, str(sandbox_dir(spec.id)), self._timeout, stdin=call.stdin)
                except asyncio.TimeoutError as exc:
                    raise ProviderError(f"{spec.label} did not answer within {self._timeout}s", retryable=True) from exc
                text = spec.parse(code, out, err, call.outfile)
        return ChatResult(content=text, model=model, raw={"via": spec.id})
