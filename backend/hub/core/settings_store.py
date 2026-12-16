"""Runtime settings persisted in the ``app_settings`` table."""
from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from hub.database.models import AppSetting
from hub.database.session import session_scope

AUTONOMY_MODES = ("supervised", "controlled", "restricted")

DEFAULTS: dict[str, Any] = {
    "autonomy_mode": "supervised",
    "default_provider_id": None,
    "default_model": None,
    "task_max_steps": 12,
    "task_timeout_seconds": 900,
    "approval_timeout_seconds": 3600,
    "tool_timeout_seconds": 30,
    "command_output_limit": 20000,
    "file_read_limit_bytes": 200000,
    "auto_resume_tasks": False,
    "chat_memory_top_k": 5,
    "theme": "dark",
    "api_gateway_enabled": True,
    # Let reasoning models (qwen3, deepseek-r1, ...) think before answering in chat/API.
    # Slower; the reasoning text is not shown. Tasks always run with thinking off.
    "model_thinking": False,
    # Tasks read your files; with a cloud model that content leaves the device. Off by default.
    "cloud_models_in_tasks": False,
    # Skills (Hermes format) hidden from agents.
    "disabled_skills": [],
    # Python interpreter used for Local Mind fine-tuning (needs `pip install mlx-lm`). Empty = the hub's own.
    "mind_python": "",
    "mind_agent_seeded": False,
    # Personal subscription providers (Claude Code / Codex): requests per hour across all your APIs.
    "subscription_max_per_hour": 60,
    # Custom personal agent CLIs: [{id, label, binary, args, output, json_field, models}]. Edit on Connections.
    "custom_cli_agents": [],
    # Lab missions: a second model reviews the final report. off | advisory | blocking
    "lab_review_mode": "advisory",
    # Reviewer model for that check. Empty = the smart router's best model other than the author's.
    "lab_review_model": "",
    # Semantic memory search: local embeddings (Ollama) blended with keyword search.
    "semantic_search": True,
    # Embedding model. Empty = the first available of nomic-embed-text, mxbai-embed-large, all-minilm, …
    "embedding_model": "",
    # Compress a chat into a summarised continuation after this many messages. 0 = off.
    "auto_compress_after_messages": 0,
    # Automatic database backups every N hours (0 = off), keeping the newest `backup_keep`.
    "backup_interval_hours": 24,
    "backup_keep": 10,
    # Knowledge base: passages added to each chat (0 = never), and whether document text may be sent to
    # cloud models. Off: chats on cloud models get no passages, so your files stay on this machine.
    "knowledge_top_k": 5,
    "knowledge_cloud": False,
    # Autopilot: find weak task types from 👍/👎, train a model for the weakest overnight, trial it on a
    # share of `auto` requests, then promote or roll back. Off until you turn it on.
    "autopilot_enabled": False,
    "autopilot_hour": 3,                 # local hour for the daily cycle (0-23)
    "autopilot_trainee": "",             # Ollama model to improve; empty = most-used importable local model
    "autopilot_judge": "",               # judge model for its training; empty = smart router
    "autopilot_knowledge_base_id": 0,    # 0 = none
    "autopilot_canary_share": 0.2,       # share of `auto` requests a new model gets on trial
    "autopilot_min_ratings": 5,          # ratings needed before a task type (or a trial) is judged
    "autopilot_last_cycle": "",          # date of the last daily cycle (set by Autopilot)
}


def get_setting(key: str, db: Session | None = None) -> Any:
    if db is not None:
        row = db.get(AppSetting, key)
        return row.value if row is not None else DEFAULTS.get(key)
    with session_scope() as s:
        row = s.get(AppSetting, key)
        return row.value if row is not None else DEFAULTS.get(key)


def all_settings(db: Session) -> dict[str, Any]:
    out = dict(DEFAULTS)
    for row in db.query(AppSetting).all():
        out[row.key] = row.value
    return out


def set_setting(key: str, value: Any, db: Session) -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    if key == "autonomy_mode" and value not in AUTONOMY_MODES:
        raise ValueError(f"autonomy_mode must be one of {AUTONOMY_MODES}")
    if key == "lab_review_mode" and value not in ("off", "advisory", "blocking"):
        raise ValueError("lab_review_mode must be off, advisory or blocking")
    if key == "autopilot_hour" and (not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 23):
        raise ValueError("autopilot_hour must be 0-23")
    if key == "autopilot_canary_share" and (not isinstance(value, (int, float)) or isinstance(value, bool)
                                            or not 0.05 <= value <= 1):
        raise ValueError("autopilot_canary_share must be between 0.05 and 1")
    if key in ("autopilot_min_ratings", "autopilot_knowledge_base_id") and (
            not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 100000):
        raise ValueError(f"{key} must be a whole number from 0")
    if key == "knowledge_top_k" and (not isinstance(value, int) or isinstance(value, bool) or not 0 <= value <= 20):
        raise ValueError("knowledge_top_k must be a whole number from 0 to 20")
    if key in ("auto_compress_after_messages", "backup_interval_hours", "backup_keep") and (
            not isinstance(value, int) or isinstance(value, bool) or value < 0 or value > 100000):
        raise ValueError(f"{key} must be a whole number from 0")
    if key == "backup_keep" and value < 1:
        raise ValueError("backup_keep must be at least 1")
    row = db.get(AppSetting, key)
    if row is None:
        db.add(AppSetting(key=key, value=value))
    else:
        row.value = value
