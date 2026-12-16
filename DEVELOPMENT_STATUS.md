# Development Status: v0.2

_Last updated: 2026-12-15_

## Summary
All ten build phases are implemented, plus an OpenAI-compatible API gateway. Every UI
control is wired to a real backend endpoint. **87 backend tests pass**, including the
real-Ollama test, plus **9 frontend tests**, the type check and the production build.

**Real-model validation (2026-12-15)** was done with Ollama 0.40.22 running `qwen3:8b`
(Apple M5):
- **Real task:** "Find the Project Falcon file… tell me its launch date and budget". The model planned 6 steps and called `list_approved_directories → search_files → list_directory → read_file`. The answer was correct, independent verification **passed**, and the task ran in controlled mode.
- **Gateway with the official `openai` Python SDK:** `models.list`, a regular completion, a streamed completion (15 chunks), `agent:General Assistant`, and a bad key rejected with 401.
- `tests/test_real_ollama.py` passes: generation and streaming.
- This validation found and fixed a real issue: reasoning models (qwen3) spent the whole
  token budget on hidden "thinking" and returned empty answers. The hub now sends
  `think:false`, but only to models whose Ollama capabilities include `thinking`.

## v0.2: accounts, agent APIs, Local Mind, Hermes skills (2026-12-15)
- **Accounts and login** (`hub/auth`, `/api/auth/*`, `/login`, `/account`): owner set-up on first visit, scrypt passwords, cookie sessions, throttling, admin-managed extra accounts.
- **Agent APIs** (`/api/api-keys/connect-agent/{id}`, Agents → *Create API*): one click creates a key bound to an agent. Each API keeps its own sessions and memory (`api_key_id` on conversations and memory, migration `0005`). New endpoints: `POST /v1/respond`, `GET/POST/DELETE /v1/memory`, `GET/DELETE /v1/sessions[/{id}]`. The OpenAI `user` field, `X-Session-Id` or Anthropic `metadata.user_id` select the session.
- **Local Mind** (`hub/mind`, `/api/mind/*`, `/mind`): merge (copy) APIs and chats, distill with a local model, export JSONL, and LoRA fine-tune via `mlx-lm` (optionally fuse and `ollama create`). A *Local Mind* agent is seeded once.
- **Hermes Agent** (MIT, `third_party/hermes-agent/`): 43 bundled skills copied unchanged. Skill manager plus 10 tools re-implemented on the governed tool framework. The task prompt shows a skills index and a "save what you learned" nudge.
- **Automated:** 119 backend tests (14 new in `tests/test_accounts_apis_mind.py`), 9 frontend tests, typecheck and production build all pass.
- **Real (qwen2.5:7b and qwen3:8b on Ollama, throwaway data dir):** set-up/login/401, two agent APIs (one knew its private fact, the other said "I do not know"), session memory, merge → distill (+2 facts) → the second API answered correctly once *use Mind* was on, dataset export, and a controlled task where qwen3:8b called `skills_list` → `skill_view` and answered from the Hermes skill (verification passed). All UI pages loaded in headless Chrome with zero console errors, and logged-out visits redirect to `/login`.
- **Not validated:** real LoRA training (mlx-lm is not installed here; the job fails cleanly with install instructions), `ollama create` from a fused model, `web_search`/`web_extract` against the live internet (parser and SSRF blocking are unit-tested), the OpenAI SDK against an agent API (the SDK is not installed in the venv; curl and the test client were used).

## Recruitment room (2026-12-15)
- `hub/recruit/service.py`: a `Persona` model (identity, 8 trait sliders mapped to 5 levels each with 40–60 meaning neutral, voice, expertise, goals, do/don't, examples). `compile_prompt` turns it into the system prompt; creativity sets the temperature (0.1–1.0). 8 templates.
- Migration 0007 adds `agents.persona`. `/api/recruit/templates|preview|interview|hire` and `PUT /agents/{id}` (retrain). Interviews are stateless and respect personal-subscription ownership. 3 tests (146 backend total).
- **Real (qwen2.5:7b):** a pirate-themed support persona answered in character in the interview and through its hired API. A 7B model sometimes ignores "never" rules (it invented opening hours); stronger models follow them better.
- Known gap: editing `system_prompt` on the Agents page doesn't update the persona. The Recruitment room overwrites it on the next save.

## Install and sign in from the dashboard (2026-12-15)
- `hub/providers/agent_setup.py`: background jobs for `npm install -g <official package>` and each app's own login, with captured log, links and device codes. Endpoints `POST /api/subscriptions/{id}/install|login` (admin only), `GET /api/subscriptions/jobs/{id}` and `…/cancel`. The cards show progress live, and a test message is sent automatically after a successful sign-in.
- Gemini sign-in: sets `security.auth.selectedType = oauth-personal` in `~/.gemini/settings.json` (only if no other method was chosen), then a headless run answers "y" to the consent question. The browser OAuth flow uses a local callback. Checked against the real Gemini CLI 0.73.0 up to the consent step, answering "n" so no browser opened. Qwen has no automatic sign-in yet.
- Also: Gemini runs with `--skip-trust` (otherwise it silently leaves plan mode in an untrusted folder). JSON parsing skips notice lines, and a clear message is shown when Gemini isn't signed in. 142 backend tests.

## All-agent connections (2026-12-15)
- `subscription.py` is now a generic registry (`CliSpec`): built-in Claude Code, Codex, Gemini CLI, Qwen Code and Copilot CLI, plus admin-defined custom agent CLIs (setting `custom_cli_agents`, which can't be changed through the generic settings PATCH). Provider kind `cli_agent` with `cli://<id>`; the older kinds are still accepted.
- Connect sends a real test message first. `/api/subscriptions/{id}/test` and `/custom` (admin) endpoints were added.
- Flags come from official docs (2026-12-15): Gemini (`-p`, stdin, `--output-format json` → `response`, `--approval-mode plan`), Qwen (same; JSON array → last `type=result` `.result`), Copilot (`--prompt=… -s --no-ask-user`, no `--allow-*`, so tool requests are denied). **Only Claude Code was tested for real**; the others were tested with fake CLIs. Cursor and OpenCode have no built-in entry (their docs were unavailable or didn't list the options); they can be added as custom agents.
- New Connections page: agents, cloud key, OpenAI-compatible endpoint, local runtimes, and "turn any model into an agent API". Fixed: agent APIs created on a cloud model now get `allow_cloud`. 139 backend tests.

## Personal subscription APIs (2026-12-15)
- `hub/providers/subscription.py`: provider kinds `claude_subscription` and `codex_subscription`. They run the official CLI in chat-only mode (`claude -p --tools "" --strict-mcp-config --setting-sources "" --no-session-persistence --max-turns 1 --system-prompt-file`; `codex exec --sandbox read-only`) in `<data>/subscription-sandbox/<cli>`. API-key variables are stripped. Guard rails: one request at a time per CLI, an hourly cap, and usage-limit errors mapped so a fallback route can take over.
- Migration 0006 adds `providers.owner_user_id`. `router.restrict_personal` drops targets the caller doesn't own; it is applied in the gateway (403) and in hub chat. `/v1/models` hides other accounts' subscriptions, and auto-selection never picks one.
- `/api/subscriptions` (status / connect / disconnect), commands `subscription.connect` (`/connect-claude`, `/connect-codex`) and `subscriptions.list`, and a dashboard card. 6 tests with a fake CLI (134 backend total).
- **Real:** connected a Claude Pro login on a throwaway hub. `/v1/respond` answered, session memory recalled "teal", and `/v1/chat/completions` worked. Codex is untested (not installed).
- Limitation: tasks (the orchestration engine) don't check account ownership. On a hub shared by several accounts, another account could run a task with the subscription agent.

## Dashboard command center (2026-12-15)
- `hub/commands/service.py` and `/api/commands` (catalog, plan, run): 23 commands covering agents, APIs, Mind, tasks, approvals, models and cloud providers. They are executed in-process through the hub's own routes with the caller's cookie. Plain-English planning uses a local model only; cloud keys go in a password field and are never sent to the model or written to logs. 4 tests (126 backend total).
- **Real (qwen2.5:7b):** "create an agent called Support Bot … and give it an API" was planned as `agent.create(create_api=true)` and ran. "make Support Bot use qwen3:8b" was planned as `agent.update(model=qwen3:8b)`. One problem found and fixed: the model invented a model name (`text-davinci-003`). Agent commands now accept only real models and routes, and the planner is told which ones exist.

## Claude Code / Codex tools (2026-12-15)
- `hub/tools/cli_agents.py`: `claude_code` and `codex`, which hand tasks to the official CLIs on the user's subscription. 3 tests with fake CLIs (argv, read-only default, no API key leaks, stdin prompt, governance). **Real:** one read-only `claude_code` call on the user's Claude Pro login succeeded (2 turns, correct answer). Codex is **not installed**, so the real Codex path is untested.

## Orchestrator & cloud update (2026-12-15)
- Added cloud providers (native Anthropic adapter, plus 8 OpenAI-compatible presets) with keys stored in the macOS Keychain, orchestrator routes (fallback and round robin), cloud-data governance, an Anthropic-compatible `/v1/messages` endpoint, and a LaunchAgent script for an always-on, device-wide API.
- **Automated:** 105 backend tests (18 new in `tests/test_orchestrator.py`, using HTTP fakes of the OpenAI and Anthropic APIs and an in-memory secret store).
- **Real:** on Ollama, route `private` (missing model → `qwen2.5:7b` → `qwen3:8b`) fell back correctly. The official **OpenAI SDK** and **Anthropic SDK** (including streaming) worked against real models and routes, and a bad key got a 401.
- **Not validated:** real Claude/GPT/Qwen-cloud calls (no cloud API keys were available) and the macOS Keychain write path (tests use the in-memory backend; the real Keychain is only touched when you connect a provider). The login service script is written but **not installed**, because installing it needs your approval.

## Validation record

| # | Acceptance workflow | Automated test | Validated against |
|---|---|---|---|
| 1 | Install and launch | `test_01_install_and_launch`; `scripts/start.sh` launched and served UI + API | real app |
| 2 | Discover a running Ollama | `test_02_03_…`, `test_02b_ollama_offline_handled_gracefully` | HTTP-level Ollama fake; real "offline" path |
| 3 | Display installed models | `test_02_03_…` | HTTP-level Ollama fake |
| 4 | Prompt a local model, get a response | `test_04_prompt_model_and_stream_response` | HTTP-level Ollama fake (**not a real model**) |
| 5 | Conversation survives restart | `test_05_conversation_persists_across_restart` | real DB, full app restart |
| 6 | Create specialist agent | `test_06_07_…` | real |
| 7 | Assign a tool | `test_06_07_…` | real |
| 8 | Approved file-reading task | `test_08_…`, `test_08b_controlled_mode_auto_runs_low_risk` | scripted provider + real tools/governance |
| 9 | Reject unauthorized operation | `test_09_…`, `test_09b_user_rejects_approval`, `test_09c_restricted_mode_…`, `tests/test_security.py` | real |
| 10 | Cancel a running task | `test_10_cancel_running_task`, `test_10b_…waiting_for_approval` | real |
| 11 | Inspect execution logs | `test_11_inspect_execution_logs` | real |
| 12 | Recover a resumable task after restart | `test_12_…`, `test_12b_…not_resumable` | real DB, full app restart |

**Gateway:** `tests/test_gateway.py` (13 tests) covers key hashing and show-once, auth and revocation, model and agent restrictions, the non-stream and stream OpenAI formats, agent memory injection, rate limiting, disabling the gateway, and proxying to Ollama.

**Manual end-to-end check (2026-12-15):** I ran the built app as a single process and
drove the full milestone through the HTTP API: a Research Analyst agent ran a task
(plan → two approved tool calls → independent verification), produced its report, audit
trail and memory records, and then I restarted the app and confirmed the state was
intact. A second task left waiting for approval at shutdown came back as
`interrupted`, resumable, with its approval preserved. All nine UI pages were
screenshotted in headless Chrome and loaded with zero console errors in dev mode.
The model was the scripted test provider.

## Completed
- **Phase 1, Foundation:** repo structure, FastAPI app, SQLite + SQLAlchemy 2, Alembic migrations (auto-run), config via `HUB_*` env vars, Next.js static export served by the backend.
- **Phase 2, Discovery:** Ollama (`$OLLAMA_HOST`/:11434), LM Studio (:1234), llama.cpp (:8080) probing; model metadata (`/api/show` context length); periodic health loop; manual endpoints; graceful failure.
- **Phase 3, Chat:** SSE streaming, persistence, stop/partial saving, agent selection, model switching, clear/delete, FTS conversation search.
- **Phase 4, Memory:** 6 memory kinds, FTS5 BM25 retrieval with importance/recency, agent scoping, preferences always injected, "save message to memory", memory UI (browse/search/inspect/delete), task and execution memories written automatically.
- **Phase 5, Agents:** full configuration, lifecycle statuses, config version history, enable/disable, auto-selection, a seeded default agent.
- **Phase 6, Tools:** 10 tools including PDF text extraction and a restricted command runner; validation, sandbox, timeouts, post-condition verification, audit.
- **Phase 7, Governance:** three autonomy modes (global, per-agent, per-task), directory and command allowlists, approvals (UI dock + inline), tool enable/disable, origin/host protection.
- **Phase 8, Orchestration:** plan → execute → verify → report, step budget, task timeout, cancellation, restart recovery with side-effect safety analysis.
- **Phase 9, Integration:** all 9 pages live, with WebSocket push updates.
- **Phase 10, Validation:** test suite, docs, setup/start/dev/test scripts.

## Incomplete / known limitations
- Real-model validation has covered `qwen3:8b` only. Smaller models (≤3B) may struggle with the JSON action protocol.
- **Gateway scope:** chat completions, Anthropic messages (text) and model listing only. There are no `/v1/embeddings`, no OpenAI tool or function calling, and no image inputs. Keys are global, not per-user.
- **Memory is lexical (FTS5/BM25), not semantic.** There are no embeddings, and old conversation turns are not automatically summarised; only the last N messages plus retrieved memories are sent.
- **Chat does not use tools.** Tool use happens only in Tasks (by design, so all tool use is governed and recorded).
- **The planning step is advisory.** Execution is a step-by-step loop; there is no automatic re-planning.
- **"Restricted autonomy"** is implemented as *pre-approved tools only, everything else denied*. Saved, predefined workflow templates are not implemented.
- **Agent auto-selection** is keyword-overlap based, not model-based.
- **Login applies once the owner account exists.** Accounts isolate APIs; hub chats, agents, tasks and memory are shared by all accounts.
- **Gateway sessions:** history is injected only when the client sends no assistant turns, so clients that send full history are never duplicated.
- **web_search** scrapes DuckDuckGo's HTML page and may break if they change it.
- **Todo lists** (`todo` tool) live in memory and are lost on restart.
- **Concurrency:** tasks run as asyncio tasks in one process. SQLite is accessed synchronously from async code, which is fine for a single user but not tuned for many parallel tasks.
- **Not done:** Docker packaging (`docker/` omitted), Windows testing (only macOS was tested; Linux should work), Python 3.14 (setup pins 3.11–3.13; development used 3.12).
- **Frontend tests** cover the library code and UI primitives; page-level UI tests are not written. Pages were verified manually via screenshots.

## Blocked
- Nothing.

## Next steps
0. Run `./scripts/install-service.sh` for the always-on API; connect a cloud provider and run a real Claude/GPT call.
1. Gateway: tool/function-calling passthrough (needed for coding agents such as Claude Code), `/v1/embeddings` (Ollama `/api/embed`), and optionally an Ollama-native `/api/chat` passthrough.
2. Tune the task prompt and JSON protocol on 2–3 real models; consider Ollama native tool-calling where supported.
3. Semantic memory: optional local embeddings (Ollama `/api/embed`) alongside FTS5, plus conversation summarisation.
4. Workflow templates for restricted mode (saved, parameterised task recipes).
5. Playwright UI tests; Docker image; Windows support.
6. Future direction (from the brief): multi-agent collaboration, browser automation, model benchmarking, resource-aware routing.
