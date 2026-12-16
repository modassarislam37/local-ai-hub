# Security

Local AI Hub lets language models act on your computer. The core assumption is that
**model output is untrusted input**: a model can be wrong, confused or prompt-injected by
the contents of a file it reads. The system is designed so that none of that can exceed
the permissions you granted.

## Threats considered and controls

| Threat | Control |
|---|---|
| Agent reads/writes outside intended folders | Directory allowlist; every path goes through `realpath` (symlinks followed) and is checked for containment; `..` and absolute paths are covered by the same check; write needs `readwrite`; symlink escapes are tested. |
| Approving a dangerous root | `/`, the home directory itself, system directories, `~/.ssh`, `~/.gnupg`, `~/.aws` and Keychains are refused. |
| Arbitrary command execution | No shell (`create_subprocess_exec`); only allowlisted bare executable names resolved via a fixed `PATH`; path-like arguments must be inside approved dirs; `-exec`/`-delete` style flags rejected; minimal env; timeout; output cap; process killed on cancel. `run_command` is high risk, so it needs approval in supervised and controlled modes. |
| Malformed/malicious tool arguments | Strict Pydantic schemas with `extra="forbid"`; unknown tools rejected; validation happens before approval is even requested. |
| Agent bypassing governance | Tools are only reachable via `orchestration → registry.prepare → policy.decide → registry.execute`. Agents have no other code path to tools. Checks are re-run right before execution (TOCTOU). |
| Model claims success that didn't happen | Independent verification (hash checks, existence checks, exit codes) decides task status. |
| Runaway tasks | Step budget, per-tool timeout, task wall-clock limit, approval expiry, user cancellation. |
| Network exposure | Binds to `127.0.0.1` by default, with a warning when it doesn't. `TrustedHostMiddleware` blocks DNS rebinding (Host must be localhost). |
| CSRF from websites you visit | State-changing requests with a foreign `Origin` are rejected (403) and audited; the WebSocket checks `Origin`; CORS allows only the app's own origin and the dev server; JSON bodies are required. |
| Other apps using local models | The `/v1` gateway requires an API key (hashed at rest, shown once, revocable, optional model allowlist and rate limit). It is chat-only and can never run tools. Failed authentication is audited. It is exempt from the browser origin check because bearer keys are not ambient credentials, but it is still localhost-only. The whole gateway can be switched off in Settings. |
| Unauthorised use of the UI/API | Local accounts: passwords hashed with scrypt (random salt); login sessions are random tokens in an `HttpOnly`, `SameSite=Strict` cookie, and only their SHA-256 is stored; 30-day expiry; password change ends other sessions; 5 failed logins lock that username for 30 s. Once an account exists, every `/api` route and the WebSocket require a session (only health, status, setup, login and logout are public). |
| One API reading another API's data | Conversations and memories carry `api_key_id`. One SQL rule (`memory.scope_filter`) is used for all retrieval: an API sees only its own records, its agent's *knowledge/preferences* (never task or execution records, which can quote local files), and the Local Mind only if it opted in. The hub's own chats and tasks never see API data. `/v1/memory` and `/v1/sessions` only touch the calling key's data. Covered by `tests/test_accounts_apis_mind.py`. |
| Accounts seeing each other's APIs | Each API has an owner; non-admin accounts can list, change, inspect or merge only their own APIs. |
| Agent-written skills | `skill_manage` is medium risk (approval in supervised mode); names and file paths are validated, and files are confined to the skill folder's `references/ templates/ scripts/ assets/`. Bundled skills are read-only (copy-on-write). Skills are instructions only: nothing in a skill runs unless an agent calls a governed tool. |
| Web tools (SSRF) | `web_extract` only fetches http(s) URLs whose host resolves to public addresses, and it re-checks every redirect hop (no localhost, LAN or link-local addresses). Responses are capped at 2 MB. `web_search` sends the query to DuckDuckGo. Both are medium risk. |
| `execute_code` | High risk: needs approval unless pre-approved for that agent. It runs in a read-write approved folder with a minimal environment, an isolated interpreter (`-I`) and a timeout. **It is not a sandbox:** approved code can do anything your user can. |
| `claude_code` / `codex` tools | High risk (approval unless pre-approved). Run the official CLI by absolute path from a fixed search path, argv only, prompt on stdin (never parsed as flags), cwd in a read-write approved folder. Read-only by default (Claude `plan` mode, Codex `read-only` sandbox); `allow_edits` gives Claude `acceptEdits` or Codex `workspace-write`, and permission bypass is never used. API-key env vars are removed, and the hub never reads the CLIs' login tokens. The CLI's own agent can read files the CLI is allowed to read, which can be beyond the approved folder; treat each approval as letting that agent work for you. |
| Fine-tuning subprocess | Runs `python -m mlx_lm.*` with an argv list (no shell). The base model and Ollama name are validated against strict patterns, and `mind_python` must be an absolute path to a `python*` executable. |
| Cloud provider keys | Stored only in the OS keychain (macOS Keychain) via `keyring`, write-only through the API, never returned or logged, and deleted with the provider. |
| Data leaving the device | Cloud providers are flagged `is_cloud`. Tasks, which read your files, cannot use cloud models unless "Allow cloud models in tasks" is on, and routes skip cloud targets in that case. API keys are local-only unless created with "Allow cloud". The UI labels cloud models everywhere. |
| Secret leakage | API keys are never stored: providers reference an env-var name. Audit details redact key-like fields. |
| FTS query injection | User text is converted to quoted terms only. |
| Repudiation | Append-only `audit_logs` record every model request, tool call (including denials), approval decision, setting change and security event. |

## Known limitations (be aware)
- **Before the first account is created, there is no login** (setup mode, the same trust
  boundary as Ollama). The UI asks you to create the owner account on first visit; do that
  right away. Do not bind to `0.0.0.0`; to reach an API from elsewhere, use a tunnel or
  reverse proxy with TLS.
- Accounts separate **APIs** from each other. Hub-level chats, agents, tasks and memory are
  shared by every account on this machine.
- Reading files exposes their content to the model you chose. If you use a remote
  OpenAI-compatible endpoint, that content leaves your machine.
- Prompt injection inside documents can steer the model's *proposals*. Governance limits
  what those proposals can do, but in controlled or restricted mode, auto-approved tools
  (for example reading any file in an approved directory) will run without asking.
  Approve directories accordingly.
- Allowlisted commands are only as safe as the programs you allow. Do not allow
  interpreters (`python`, `node`, `bash`), `find`, `xargs`, `git` or `env`.
- PDF parsing uses `pypdf` on files inside approved directories only.

## Reporting
Please open a private security advisory in the repository rather than a public issue.
