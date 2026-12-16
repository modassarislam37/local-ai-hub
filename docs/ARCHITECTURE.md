# Architecture

Local AI Hub is a single local process: a FastAPI backend that also serves the
statically exported Next.js UI. State lives in one SQLite file (WAL mode). There are no
external services.

```
 Browser (Next.js static UI) ──REST/SSE──▶ FastAPI (127.0.0.1:8765) ◀──WebSocket events──
                                              │
   ┌───────────┬────────────┬─────────────┬───┴──────────┬──────────────┬─────────────┐
 providers   agents      memory        tools         governance    orchestration
 (discovery, (config,    (SQLite +     (sandboxed    (policy,      (plan → execute
  adapters,   lifecycle,  FTS5, context  file/cmd     approvals,    → verify → report,
  router)     selection)  assembly)      tools)       path sandbox) cancel, recovery)
   └───────────┴────────────┴─────────────┴──────────────┴──────────────┘
                                  SQLite (SQLAlchemy + Alembic)
```

## Modules

### Providers (`hub/providers`)
- `base.ModelProvider` is the interface: `health()`, `list_models()`, `model_details()`, `chat()`,
  and `stream_chat()`. Adapters raise only `ProviderError` (with a `retryable` flag).
- `ollama.OllamaProvider` uses `/api/version`, `/api/tags`, `/api/show` (context length and
  capabilities) and `/api/chat` (NDJSON streaming, `format: json` for tasks).
- `openai_compat.OpenAICompatProvider` uses `/v1/models` and `/v1/chat/completions` (SSE). It
  covers LM Studio, llama.cpp `server`, vLLM, LocalAI and Jan.
- `test_provider.TestProvider` is a deterministic scripted provider. It is only registered with
  `HUB_ENABLE_TEST_PROVIDER=1` and is labelled `test` everywhere it appears.
- `discovery` probes well-known endpoints, upserts providers and syncs models, then runs a
  periodic health loop. Status changes are audited.
- `router.resolve()` picks the provider and model in this order: explicit → agent →
  default setting → first online model. `router.chat()` adds one retry on retryable errors
  and audits every request.

**Adding a runtime:** subclass `ModelProvider`, register it in `registry.ADAPTERS`, and
optionally add a discovery `Candidate`. Nothing else changes.

### Memory (`hub/memory`)
`memory_records` holds typed records (`conversation | task | agent | preference | execution |
knowledge`) with optional agent, task and conversation links. An external-content FTS5
table (`memory_fts`) is maintained by triggers (migration `0002`). Chat messages have their
own index (`message_fts`).

Retrieval converts the query to quoted OR-terms (which makes FTS operator injection
impossible), ranks by `BM25 × importance × recency`, and scopes results to *this agent plus
global records*. Agent-private memories never leak to other agents.

The chat context is assembled as: the agent's instructions, then preferences (always
included), then the top-k relevant memories, then the last N messages (the agent's
`memory_window`). Finished tasks automatically write a `task` record and an `execution`
record.

> Honest scope: this is lexical retrieval, not semantic or vector search, and there is
> no automatic summarisation of long conversations yet. See DEVELOPMENT_STATUS.md.

### Tools (`hub/tools`)
Each tool declares a strict Pydantic `Args` model (`extra="forbid"`), a `risk_level`, a
`mutating` flag and a timeout, plus three hooks:
- `check()` runs permission and sandbox checks. It runs before approval is requested, and
  again immediately before execution.
- `run()` does the work, with blocking I/O moved to threads.
- `verify()` checks post-conditions independently. For example, `write_file` re-reads the
  file and compares its SHA-256, and `read_file` re-hashes the file.

`registry.prepare()` validates untrusted model output without side effects.
`registry.execute()` runs the tool with a timeout, verifies the result, and writes a
`tool_executions` row plus an audit log entry.

**Adding a tool:** subclass `Tool`, add it to `registry.TOOLS`, and it syncs into
`tool_definitions` on startup.

### Governance (`hub/governance`)
- `paths.resolve_path()` resolves the real path (`realpath`, so symlinks are followed) and
  requires it to sit inside an approved directory. It also enforces `read` vs `readwrite`
  access.
- `policy.decide(agent, tool, mode)` is the single authorisation point:

| mode | low risk | medium | high |
|---|---|---|---|
| supervised | approval | approval | approval |
| controlled | auto | approval (auto if pre-approved) | approval |
| restricted | auto *only if pre-approved*, else **deny** | same | same |

  A tool is denied outright if it is unassigned or disabled, and agents can only narrow
  the global directory allowlist, never widen it.
- `approvals` stores requests in the database. The runner waits on an in-process event
  with database polling as a fallback, so decisions survive restarts.

### Orchestration (`hub/orchestration/engine.py`)
1. **Create:** the task is persisted and an agent is chosen: explicitly, or by keyword
   overlap with agent name, role and description.
2. **Plan:** the model returns `{"steps": [...]}`. The plan is advisory and stored as a
   `plan` step.
3. **Execute loop:** the model returns one JSON action, `tool` or `finish`. Every tool
   action becomes a `task_step` and goes through
   `prepare → decide → (approval) → re-check → execute → verify`. Observations (truncated)
   are fed back. A step budget, a task wall-clock limit and an approval expiry bound each
   run.
4. **Verify:** this is deterministic and never trusts the model's claim. It checks that a
   finish action occurred, that every successful step passed its post-conditions, and that
   mutating effects are re-verified at the end. Failed, denied and rejected steps are
   surfaced as warnings. The task is `completed` only if every check passes; otherwise it
   is `failed`.
5. **Report:** the model's answer plus a system-generated execution record and checklist.

**Recovery:** on startup, active tasks become `interrupted`. If a mutating step was
mid-execution, its side effects are unknown, so that step is marked `interrupted` and the
task is **not** resumable. Read-only steps that were running reset to `pending`, and
pending approvals are kept. Resuming rebuilds the model context from stored steps and
continues where it stopped. Model-provider outages also produce a resumable `interrupted`
state.

**Cancellation** sets a persisted flag, cancels the asyncio task, kills any subprocess, and
closes pending approvals.

### Orchestrator and cloud providers (`hub/providers/router.py`, `anthropic.py`, `presets.py`)
- `ModelRoute` rows define virtual models: `{name, strategy: fallback|round_robin, targets: [{provider_id, model}]}`.
  `router.resolve()` checks routes before real model names, and route names may not shadow a real model.
- A resolved `Route` carries `fallbacks`. `router.chat()` tries each target in turn (with one retry for
  retryable errors) and records `served_by` and an audit entry for each attempt. `router.stream()` falls
  back only *before* the first token, so a half-written answer is never spliced with another model's.
- `allow_cloud=False` removes cloud targets. Tasks use it unless `cloud_models_in_tasks` is on, and API
  keys use it unless the key has `allow_cloud`.
- `is_cloud` is computed from the base URL (anything that isn't loopback, private or `.local` counts as
  cloud). Cloud providers are not polled by the 30 s health loop, because that costs API calls.
- `AnthropicProvider` speaks the native Messages API: it splits out system prompts, merges consecutive
  same-role turns, and supplies a default `max_tokens`. OpenAI-compatible cloud catalogues are filtered
  to hide embedding, audio and image models.
- Provider API keys: `hub/core/secrets.py` stores them in the OS keychain via `keyring` (service
  `local-ai-hub`, account `provider:<id>`). The database only records `has_secret`.

### OpenAI-compatible gateway (`hub/api/routes_gateway.py`, `hub/gateway`)
`GET /v1/models` and `POST /v1/chat/completions` (with SSE streaming) follow OpenAI's wire
format, including OpenAI-shaped error bodies. Requests authenticate with
`Authorization: Bearer lah_…` or `x-api-key`. Keys are stored as SHA-256 hashes only and
can carry a model allowlist, an agents on/off switch and a per-minute rate limit.
`model="agent:<name>"` prepends that agent's instructions, preferences and retrieved
memories, then runs on the agent's model. The gateway never executes tools. Reasoning
models get `think:false` unless the `model_thinking` setting is on, or the request sends
`reasoning_effort` / `think`. Every request is audited and counted per key; prompts are
never logged.

### API
REST lives under `/api/*`, chat streaming uses SSE (`POST /api/conversations/{id}/messages`),
and live events are pushed over `GET /ws` (`task.updated`, `step.updated`,
`approval.created`, `approval.decided`, `log.created`, `provider.updated`,
`memory.created`). OpenAPI docs are at `/docs`.

### Database
SQLAlchemy 2 models are in `hub/database/models.py`, and Alembic migrations in
`backend/migrations/versions` run automatically at startup. The tables are:
providers, models, agents, agent_config_versions, conversations, messages,
memory_records (+ memory_fts), tasks, task_steps, tool_definitions,
tool_executions, permission_policies, approval_requests, audit_logs and app_settings.

### Frontend (`apps/frontend`)
Next.js App Router with `output: "export"`: a static bundle served by FastAPI, so there is
one origin and no Node process at runtime. `lib/api.ts` is the typed client and SSE
parser, `lib/events.tsx` is the WebSocket context with auto-reconnect, and
`hooks/use-resource.ts` loads data and reloads it on matching live events.
`components/ui` holds shadcn/ui-style primitives (cva + tailwind-merge), written by hand
rather than generated by the CLI.
