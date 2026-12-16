# Hermes Agent: third-party notice

Parts of Local AI Hub are derived from **Hermes Agent** by Nous Research
(https://github.com/NousResearch/hermes-agent, commit `afad72d`), which is released
under the MIT License (see `LICENSE` in this folder). The MIT License requires this
copyright and permission notice to be kept with any copy or substantial portion.

What was taken, and how:

| In Local AI Hub | From Hermes Agent | How |
|---|---|---|
| `backend/hub/skills/bundled/**` | `skills/**` | Copied unchanged (43 skills with their references, templates and scripts). Some skills carry their own `LICENSE` files; those apply to them. |
| `backend/hub/skills/service.py` | `tools/skills_tool.py`, `tools/skill_manager_tool.py` | Re-implemented: same SKILL.md format, progressive disclosure (index, then view), and create/edit/patch/delete/write_file/remove_file actions with the same allowed sub-folders. |
| `backend/hub/tools/hermes_tools.py` | `tools/memory_tool.py`, `tools/session_search_tool.py`, `tools/todo_tool.py`, `tools/web_tools.py`, `tools/url_safety.py`, the `patch` and `execute_code` tools | Re-implemented on the hub's governed tool framework (validation, sandbox, approvals, audit). |
| `backend/hub/database/usage.py`, conversation columns in migration `0009` | `hermes_state.py` / `persistence/sqlite` session store | Re-implemented: per-conversation running totals, a per-model usage table (`session_model_usage`), and parent links for forks (`parent_session_id`). |
| `backend/hub/memory/compress.py` | Session compression (summary + continuation linked by `parent_session_id`) | Re-implemented on the hub's conversations: summary turn + recent messages in a linked continuation, summary saved as memory. |

Not taken: the Hermes runtime, CLI, messaging gateways (Telegram, Discord and others),
browser/computer-use tooling, kanban and TTS. Those depend on the Hermes runtime.

Nous Research's registered OAuth client credentials are **not** used or included.
