"""Dashboard command center: run the whole hub from one command box.

Commands are typed as ``/slash`` shortcuts (deterministic, no model needed) or as plain
English, which the default local model turns into a list of proposed actions. Every action
is executed by calling the hub's own REST routes in-process with the caller's session
cookie, so it gets exactly the same validation, ownership checks and audit logging as the
UI. Nothing here bypasses governance: tasks still ask for tool approvals, and secrets
(cloud API keys) are entered in a password field, never passed through a model.
"""
from __future__ import annotations

import re
import shlex
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError


class CommandError(Exception):
    pass


class Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


Handler = Callable[["Ctx", Any], Awaitable[dict[str, Any]]]


@dataclass
class Command:
    name: str
    summary: str
    args: type[Args]
    handler: Handler
    mutating: bool = True
    dangerous: bool = False
    secret_fields: tuple[str, ...] = ()
    slash: str = ""  # usage hint


class Ctx:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client

    async def call(self, method: str, path: str, json: Any = None, ok: tuple[int, ...] = (200, 201, 202, 204)) -> Any:
        r = await self.client.request(method, path, json=json)
        if r.status_code not in ok:
            try:
                detail = r.json().get("detail")
            except ValueError:
                detail = r.text
            raise CommandError(detail if isinstance(detail, str) else str(detail))
        return r.json() if r.status_code != 204 and r.content else None

    async def agent(self, name: str) -> dict:
        return _pick(await self.call("GET", "/api/agents"), name, "agent", lambda a: [a["name"]])

    async def model(self, name: str) -> dict:
        """A real model or orchestrator route; never a made-up name."""
        models = await self.call("GET", "/api/models")
        routes = [{"name": r["name"], "provider_id": None,
                   "is_cloud": any(t.get("is_cloud") for t in r.get("targets") or [])}
                  for r in await self.call("GET", "/api/routes") if r["enabled"]]
        items = [{"name": m["name"], "provider_id": m["provider_id"], "is_cloud": m["is_cloud"]} for m in models] + routes
        return _pick(items, name, "model", lambda m: [m["name"]])

    async def api(self, name: str) -> dict:
        return _pick(await self.call("GET", "/api/api-keys"), name, "API", lambda k: [k["name"], k["prefix"]])


def _pick(items: list[dict], query: str, what: str, keys: Callable[[dict], list[str]]) -> dict:
    q = query.strip().lower().rstrip("…")
    if not q:
        raise CommandError(f"which {what}?")
    for test in (lambda v: v.lower() == q, lambda v: v.lower().startswith(q), lambda v: q in v.lower()):
        hits = [it for it in items if any(test(v) for v in keys(it))]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            raise CommandError(f"'{query}' matches several {what}s: " + ", ".join(keys(h)[0] for h in hits[:8]))
    names = ", ".join(keys(i)[0] for i in items[:12]) or "none yet"
    raise CommandError(f"no {what} matches '{query}'. Available: {names}")


def _api_brief(k: dict) -> dict:
    return {"name": k["name"], "prefix": k["prefix"], "agent": k.get("agent_name"), "enabled": k["enabled"],
            "use_mind": k["use_mind"], "sessions": k.get("conversation_count"), "memories": k.get("memory_count"),
            "requests": k["request_count"]}


# =========================================================================== commands
class NoArgs(Args):
    pass


async def _help(ctx: Ctx, a: NoArgs):
    return {"message": "Commands", "data": [{"command": c.name, "usage": c.slash, "does": c.summary}
                                           for c in COMMANDS.values()]}


async def _agents(ctx: Ctx, a: NoArgs):
    agents = await ctx.call("GET", "/api/agents")
    return {"message": f"{len(agents)} agents",
            "data": [{"name": x["name"], "enabled": x["enabled"], "model": x["model_name"] or "default",
                      "tools": len(x["tools"]), "status": x["status"]} for x in agents]}


class AgentCreate(Args):
    name: str = Field(min_length=1, max_length=100)
    role: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="", max_length=20000)
    model: str | None = Field(default=None, max_length=200)
    tools: list[str] | None = Field(default=None, max_length=40)
    create_api: bool = Field(default=False, description="also create an API for it")


async def _agent_create(ctx: Ctx, a: AgentCreate):
    body: dict[str, Any] = {"name": a.name, "role": a.role, "description": a.description,
                            "system_prompt": a.instructions}
    cloud = False
    if a.model and a.model.lower() != "default":
        m = await ctx.model(a.model)
        body.update(model_name=m["name"], provider_id=m["provider_id"])
        cloud = bool(m.get("is_cloud"))
    if a.tools:  # an empty list from a planner means "not specified": keep the default tools
        body["tools"] = a.tools
    agent = await ctx.call("POST", "/api/agents", body)
    out: dict[str, Any] = {"message": f"Agent '{agent['name']}' created.", "link": "/agents"}
    if a.create_api:
        # an agent on a cloud model needs an API that may use cloud models
        k = await ctx.call("POST", f"/api/api-keys/connect-agent/{agent['id']}", {"allow_cloud": cloud})
        out.update(message=out["message"] + f" API '{k['name']}' created.", key=k["key"], api=_api_brief(k),
                   link="/gateway")
    return out


class AgentUpdate(Args):
    agent: str
    enabled: bool | None = None
    model: str | None = Field(default=None, max_length=200)
    instructions: str | None = Field(default=None, max_length=20000)
    add_tools: list[str] = Field(default_factory=list, max_length=40)
    remove_tools: list[str] = Field(default_factory=list, max_length=40)


async def _agent_update(ctx: Ctx, a: AgentUpdate):
    agent = await ctx.agent(a.agent)
    body: dict[str, Any] = {}
    if a.enabled is not None:
        body["enabled"] = a.enabled
    if a.model is not None:
        if a.model.lower() in ("", "default"):
            body.update(model_name=None, provider_id=None)
        else:
            m = await ctx.model(a.model)
            body.update(model_name=m["name"], provider_id=m["provider_id"])
    if a.instructions is not None:
        body["system_prompt"] = a.instructions
    if a.add_tools or a.remove_tools:
        tools = [t for t in agent["tools"] if t not in a.remove_tools] + [t for t in a.add_tools if t not in agent["tools"]]
        body["tools"] = tools
        body["preapproved_tools"] = [t for t in agent["preapproved_tools"] if t in tools]
    if not body:
        raise CommandError("nothing to change")
    await ctx.call("PATCH", f"/api/agents/{agent['id']}", body)
    return {"message": f"Agent '{agent['name']}' updated: {', '.join(body)}.", "link": "/agents"}


class AgentRef(Args):
    agent: str


async def _agent_delete(ctx: Ctx, a: AgentRef):
    agent = await ctx.agent(a.agent)
    await ctx.call("DELETE", f"/api/agents/{agent['id']}")
    return {"message": f"Agent '{agent['name']}' deleted."}


async def _apis(ctx: Ctx, a: NoArgs):
    keys = await ctx.call("GET", "/api/api-keys")
    return {"message": f"{len(keys)} APIs", "data": [_api_brief(k) for k in keys], "link": "/gateway"}


class Connect(Args):
    agent: str
    name: str | None = Field(default=None, max_length=100)
    use_mind: bool = False
    store_history: bool = True
    allow_cloud: bool = False


async def _connect(ctx: Ctx, a: Connect):
    agent = await ctx.agent(a.agent)
    k = await ctx.call("POST", f"/api/api-keys/connect-agent/{agent['id']}",
                       {"name": a.name, "use_mind": a.use_mind, "store_history": a.store_history,
                        "allow_cloud": a.allow_cloud})
    return {"message": f"API '{k['name']}' created; it answers as {agent['name']}. Copy the key now.",
            "key": k["key"], "api": _api_brief(k), "link": "/gateway"}


class ApiCreate(Args):
    name: str = Field(min_length=1, max_length=100)
    models: list[str] = Field(default_factory=list, max_length=200)
    allow_cloud: bool = False
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=100000)


async def _api_create(ctx: Ctx, a: ApiCreate):
    k = await ctx.call("POST", "/api/api-keys", {"name": a.name, "allowed_models": a.models,
                                                 "allow_cloud": a.allow_cloud,
                                                 "rate_limit_per_minute": a.rate_limit_per_minute})
    return {"message": f"API '{k['name']}' created. Copy the key now.", "key": k["key"], "api": _api_brief(k),
            "link": "/gateway"}


class ApiUpdate(Args):
    api: str
    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    use_mind: bool | None = None
    store_history: bool | None = None
    allow_cloud: bool | None = None
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=100000)


async def _api_update(ctx: Ctx, a: ApiUpdate):
    k = await ctx.api(a.api)
    body = a.model_dump(exclude={"api"}, exclude_none=True)
    if not body:
        raise CommandError("nothing to change")
    k2 = await ctx.call("PATCH", f"/api/api-keys/{k['id']}", body)
    return {"message": f"API '{k['name']}' updated: " + ", ".join(f"{f}={v}" for f, v in body.items()) + ".",
            "api": _api_brief(k2), "link": "/gateway"}


class ApiRef(Args):
    api: str


async def _api_enable(ctx: Ctx, a: ApiRef):
    return await _api_update(ctx, ApiUpdate(api=a.api, enabled=True))


async def _api_disable(ctx: Ctx, a: ApiRef):
    return await _api_update(ctx, ApiUpdate(api=a.api, enabled=False))


async def _api_revoke(ctx: Ctx, a: ApiRef):
    k = await ctx.api(a.api)
    await ctx.call("DELETE", f"/api/api-keys/{k['id']}")
    return {"message": f"API '{k['name']}' revoked; its {k.get('conversation_count', 0)} sessions and "
                       f"{k.get('memory_count', 0)} memories were deleted."}


async def _api_data(ctx: Ctx, a: ApiRef):
    k = await ctx.api(a.api)
    convs = await ctx.call("GET", f"/api/api-keys/{k['id']}/conversations")
    mems = await ctx.call("GET", f"/api/api-keys/{k['id']}/memory")
    return {"message": f"Private data of '{k['name']}'", "data": {
        "sessions": [{"session": c["session_key"], "messages": c["message_count"]} for c in convs[:20]],
        "memories": [m["content"][:200] for m in mems[:20]]}, "link": "/gateway"}


class Merge(Args):
    apis: list[str] = Field(min_length=1, max_length=100, description='API names, or ["all"]')


async def _merge(ctx: Ctx, a: Merge):
    keys = await ctx.call("GET", "/api/api-keys")
    if [x.lower() for x in a.apis] == ["all"]:
        ids = [k["id"] for k in keys]
    else:
        ids = [_pick(keys, n, "API", lambda k: [k["name"], k["prefix"]])["id"] for n in a.apis]
    if not ids:
        raise CommandError("no APIs to merge")
    r = await ctx.call("POST", "/api/mind/merge", {"api_key_ids": ids})
    return {"message": "Merged into the Local Mind: " + "; ".join(
        f"{x['source']} +{x['memories_added']} memories, +{x['examples_added']} examples" for x in r["results"]),
        "link": "/mind"}


class Distill(Args):
    model: str | None = Field(default=None, max_length=200)


async def _distill(ctx: Ctx, a: Distill):
    j = await ctx.call("POST", "/api/mind/jobs/distill", {"model": a.model})
    return {"message": f"Distill job #{j['id']} started.", "link": "/mind"}


async def _mind_status(ctx: Ctx, a: NoArgs):
    s = await ctx.call("GET", "/api/mind/status")
    return {"message": f"Local Mind: {s['knowledge']} facts, {s['examples']} examples ({s['undistilled']} not "
                       f"distilled), {len(s['merges'])} merges.", "link": "/mind"}


class TaskRun(Args):
    objective: str = Field(min_length=3, max_length=5000)
    agent: str | None = None
    autonomy_mode: Literal["supervised", "controlled", "restricted"] | None = None


async def _task(ctx: Ctx, a: TaskRun):
    body: dict[str, Any] = {"objective": a.objective, "autonomy_mode": a.autonomy_mode}
    if a.agent:
        body["agent_id"] = (await ctx.agent(a.agent))["id"]
    t = await ctx.call("POST", "/api/tasks", body)
    return {"message": f"Task #{t['id']} started. Tool calls that need approval appear in the approvals dock.",
            "link": f"/tasks?id={t['id']}"}


async def _approvals(ctx: Ctx, a: NoArgs):
    items = await ctx.call("GET", "/api/approvals?status=pending")
    return {"message": f"{len(items)} pending approvals", "data": [
        {"id": x["id"], "tool": x["tool_name"], "risk": x["risk_level"], "task": x["task_id"], "args": x["args"]}
        for x in items], "link": "/tasks"}


class Decide(Args):
    id: int
    approve: bool


async def _decide(ctx: Ctx, a: Decide):
    await ctx.call("POST", f"/api/approvals/{a.id}/decide", {"approve": a.approve})
    return {"message": f"Approval #{a.id} {'approved' if a.approve else 'rejected'}."}


async def _models(ctx: Ctx, a: NoArgs):
    ms = await ctx.call("GET", "/api/models")
    return {"message": f"{len(ms)} models", "data": [{"model": m["name"], "provider": m["provider_name"],
                                                       "cloud": m["is_cloud"], "status": m["provider_status"]}
                                                      for m in ms], "link": "/models"}


async def _discover(ctx: Ctx, a: NoArgs):
    await ctx.call("POST", "/api/providers/discover")
    ms = await ctx.call("GET", "/api/models")
    return {"message": f"Discovery finished: {len(ms)} models available.", "link": "/models"}


class DefaultModel(Args):
    model: str = Field(min_length=1, max_length=200)


async def _default_model(ctx: Ctx, a: DefaultModel):
    ms = await ctx.call("GET", "/api/models")
    m = _pick(ms, a.model, "model", lambda x: [x["name"]])
    await ctx.call("PATCH", "/api/settings", {"values": {"default_model": m["name"], "default_provider_id": m["provider_id"]}})
    return {"message": f"Default model is now {m['name']}."}


class ConnectCloud(Args):
    preset: str = Field(min_length=1, max_length=50, description="anthropic, openai, gemini, qwen, deepseek, groq, ...")
    api_key: str = Field(default="", max_length=500, description="entered by the user in a password field")


async def _connect_cloud(ctx: Ctx, a: ConnectCloud):
    presets = await ctx.call("GET", "/api/providers/presets")
    p = _pick(presets, a.preset, "provider preset", lambda x: [x["id"], x["name"]])
    if not a.api_key:
        raise CommandError(f"enter your {p['name']} API key (from {p['key_url']})")
    prov = await ctx.call("POST", "/api/providers", {"name": p["name"], "kind": p["kind"], "base_url": p["base_url"],
                                                     "api_key": a.api_key})
    return {"message": f"{p['name']} connected ({prov['status']}, {prov['model_count']} models). "
                       "The key is in your macOS Keychain.", "link": "/models"}


class SubscriptionConnect(Args):
    service: str = Field(pattern=r"^[a-z][a-z0-9-]{1,30}$",
                         description="claude, codex, gemini, qwen, copilot, or a custom agent id")
    fallback_model: str | None = Field(default=None, max_length=200)


async def _subscription_connect(ctx: Ctx, a: SubscriptionConnect):
    body = {"fallback_model": a.fallback_model} if a.fallback_model else {}
    r = await ctx.call("POST", f"/api/subscriptions/{a.service}/connect", body)
    return {"message": f"{r['label']} connected. API '{r['api']['name']}' created: copy the key now. {r['notice']}",
            "key": r["key"], "api": _api_brief(r["api"]), "link": "/gateway"}


async def _subscriptions(ctx: Ctx, a: NoArgs):
    subs = await ctx.call("GET", "/api/subscriptions")
    return {"message": "Your subscriptions", "data": [
        {"id": s["id"], "service": s["label"], "account": s["account"], "installed": s["installed"], "connected": s["connected"] and s["mine"],
         "status": s["status"] or "—", "apis": len(s["apis"])} for s in subs]}


def _cmd(name, summary, args, handler, slash="", mutating=True, dangerous=False, secret=()):
    return Command(name, summary, args, handler, mutating, dangerous, tuple(secret), slash)


COMMANDS: dict[str, Command] = {c.name: c for c in (
    _cmd("help", "List every command.", NoArgs, _help, "/help", mutating=False),
    _cmd("agents.list", "List agents.", NoArgs, _agents, "/agents", mutating=False),
    _cmd("agent.create", "Create an agent (optionally with its API).", AgentCreate, _agent_create,
         "/new-agent <name>"),
    _cmd("agent.update", "Change an agent: enable/disable, model, instructions, add/remove tools.", AgentUpdate,
         _agent_update, "/agent <name> model <model>"),
    _cmd("agent.delete", "Delete an agent.", AgentRef, _agent_delete, "/delete-agent <name>", dangerous=True),
    _cmd("apis.list", "List APIs with their isolated data counts.", NoArgs, _apis, "/apis", mutating=False),
    _cmd("api.connect_agent", "Create an API that answers as an agent.", Connect, _connect, "/connect <agent>"),
    _cmd("api.create", "Create a custom model-access API.", ApiCreate, _api_create, "/new-api <name>"),
    _cmd("api.update", "Change an API: name, enabled, use_mind, store_history, allow_cloud, rate limit.",
         ApiUpdate, _api_update, "/mind-on <api>"),
    _cmd("api.enable", "Enable an API.", ApiRef, _api_enable, "/enable <api>"),
    _cmd("api.disable", "Disable an API (the key stops working, data is kept).", ApiRef, _api_disable,
         "/disable <api>"),
    _cmd("api.revoke", "Revoke an API and delete its private data.", ApiRef, _api_revoke, "/revoke <api>",
         dangerous=True),
    _cmd("api.data", "Show an API's private sessions and memories.", ApiRef, _api_data, "/data <api>",
         mutating=False),
    _cmd("mind.merge", "Merge APIs into the Local Mind (copies data).", Merge, _merge, "/merge <api|all>"),
    _cmd("mind.distill", "Distill merged conversations into Mind knowledge.", Distill, _distill, "/distill"),
    _cmd("mind.status", "Show the Local Mind's size.", NoArgs, _mind_status, "/mind", mutating=False),
    _cmd("task.run", "Start a governed task, optionally with a given agent.", TaskRun, _task,
         "/task [agent:] <objective>"),
    _cmd("approvals.list", "List pending tool approvals.", NoArgs, _approvals, "/approvals", mutating=False),
    _cmd("approval.decide", "Approve or reject a pending tool call.", Decide, _decide, "/approve <id> · /reject <id>"),
    _cmd("models.list", "List available models.", NoArgs, _models, "/models", mutating=False),
    _cmd("models.discover", "Re-scan for local model runtimes.", NoArgs, _discover, "/discover"),
    _cmd("settings.default_model", "Set the default model.", DefaultModel, _default_model, "/default-model <model>"),
    _cmd("subscription.connect", "Connect an AI agent signed in to your own account (Claude, ChatGPT/Codex, "
         "Gemini, Qwen, Copilot or a custom agent CLI) and create a personal API for it.", SubscriptionConnect,
         _subscription_connect, "/connect-claude · /connect-gemini · /connect-agent <id>"),
    _cmd("subscriptions.list", "Show your agent connections.", NoArgs, _subscriptions, "/subscriptions",
         mutating=False),
    _cmd("provider.connect_cloud", "Connect a cloud AI provider with an API key (entered privately).",
         ConnectCloud, _connect_cloud, "/connect-cloud <anthropic|openai|…>", secret=("api_key",)),
)}


# =========================================================================== parsing
@dataclass
class Proposal:
    command: str
    args: dict[str, Any]
    preview: str
    mutating: bool
    dangerous: bool
    secret_fields: tuple[str, ...]
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"command": self.command, "args": self.args, "preview": self.preview, "mutating": self.mutating,
                "dangerous": self.dangerous, "secret_fields": list(self.secret_fields), "error": self.error}


def propose(command: str, args: dict[str, Any]) -> Proposal:
    c = COMMANDS.get(command)
    if c is None:
        return Proposal(command, args, f"unknown command '{command}'", False, False, (), "unknown command")
    args = {k: v for k, v in (args or {}).items() if k not in c.secret_fields}
    err = None
    try:
        c.args.model_validate({**args, **{f: "x" for f in c.secret_fields}})
    except ValidationError as exc:
        err = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
    shown = ", ".join(f"{k}={v!r}" for k, v in args.items())
    return Proposal(command, args, f"{c.summary} ({shown})" if shown else c.summary, c.mutating, c.dangerous,
                    c.secret_fields, err)


_BOOL_FLAG = {"mind-on": ("api.update", "use_mind", True), "mind-off": ("api.update", "use_mind", False),
              "history-on": ("api.update", "store_history", True), "history-off": ("api.update", "store_history", False)}
_SIMPLE = {"help": "help", "agents": "agents.list", "apis": "apis.list", "mind": "mind.status",
           "approvals": "approvals.list", "models": "models.list", "discover": "models.discover",
           "distill": "mind.distill", "subscriptions": "subscriptions.list", "connections": "subscriptions.list"}
_ONE_ARG = {"connect": ("api.connect_agent", "agent"), "new-agent": ("agent.create", "name"),
            "delete-agent": ("agent.delete", "agent"), "new-api": ("api.create", "name"),
            "enable": ("api.enable", "api"), "disable": ("api.disable", "api"), "revoke": ("api.revoke", "api"),
            "data": ("api.data", "api"), "default-model": ("settings.default_model", "model"),
            "connect-cloud": ("provider.connect_cloud", "preset")}


def parse_slash(text: str) -> list[Proposal] | None:
    """Deterministic ``/command args`` parsing. Returns None when the text is not a slash command."""
    text = text.strip()
    if not text.startswith("/"):
        return None
    head, _, rest = text[1:].partition(" ")
    head, rest = head.lower(), rest.strip()
    if head in _SIMPLE:
        return [propose(_SIMPLE[head], {})]
    if head in _ONE_ARG:
        cmd, field = _ONE_ARG[head]
        return [propose(cmd, {field: rest} if rest else {})]
    if head in _BOOL_FLAG:
        cmd, field, val = _BOOL_FLAG[head]
        return [propose(cmd, {"api": rest, field: val})]
    if head == "connect-agent" or (head.startswith("connect-") and head[8:] in
                                   ("claude", "codex", "chatgpt", "gemini", "qwen", "copilot")):
        service, _, extra = (rest.partition(" ") if head == "connect-agent" else (head[8:], "", rest))
        service = {"chatgpt": "codex"}.get(service, service)
        return [propose("subscription.connect", {"service": service, **({"fallback_model": extra.strip()}
                                                                        if extra.strip() else {})})]
    if head == "merge":
        names = ["all"] if rest.lower() in ("", "all") else [n.strip() for n in rest.split(",") if n.strip()]
        return [propose("mind.merge", {"apis": names})]
    if head in ("approve", "reject"):
        return [propose("approval.decide", {"id": int(rest) if rest.isdigit() else rest, "approve": head == "approve"})]
    if head == "task":
        m = re.match(r"^([^:]{1,100}):\s*(.+)$", rest)
        return [propose("task.run", {"agent": m.group(1).strip(), "objective": m.group(2)} if m else {"objective": rest})]
    if head == "agent":
        try:
            parts = shlex.split(rest)
        except ValueError:
            parts = rest.split()
        if len(parts) >= 3 and parts[-2].lower() == "model":
            return [propose("agent.update", {"agent": " ".join(parts[:-2]), "model": parts[-1]})]
        if len(parts) >= 2 and parts[-1].lower() in ("on", "off"):
            return [propose("agent.update", {"agent": " ".join(parts[:-1]), "enabled": parts[-1].lower() == "on"})]
    return [Proposal(head, {}, f"unknown command '/{head}'. Type /help.", False, False, (), "unknown command")]


def catalog_for_prompt() -> str:
    lines = []
    for c in COMMANDS.values():
        props = c.args.model_json_schema().get("properties", {})
        sig = ", ".join(f"{k}: {v.get('type') or '|'.join(str(o.get('type')) for o in v.get('anyOf', []))}"
                        for k, v in props.items() if k not in c.secret_fields)
        lines.append(f"- {c.name}({sig}): {c.summary}")
    return "\n".join(lines)


PLANNER_PROMPT = """You turn the user's request into Local AI Hub commands.
Available commands:
{catalog}

Current agents: {agents}
Current APIs: {apis}
Available models: {models}

Rules:
- Use only the commands above, with argument names exactly as listed. Refer to agents and APIs by name.
- Leave out optional arguments the user did not ask for. Only set "model" if the user names one, and
  then only one of the available models.
- Never invent API keys or passwords; for provider.connect_cloud give only "preset".
- If the request is unclear or needs no command, return no actions and ask in "reply".
Reply with ONLY JSON: {{"reply": "<one short sentence>", "actions": [{{"command": "<name>", "args": {{...}}}}]}}"""
