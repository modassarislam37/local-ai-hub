"""SQLAlchemy ORM models. The schema is owned by Alembic migrations in ``migrations/``."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from hub.core.timeutil import utcnow


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSON, list[Any]: JSON}


# --------------------------------------------------------------------------- providers / models
class Provider(Base):
    __tablename__ = "providers"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    kind: Mapped[str] = mapped_column(String(32))  # ollama | openai_compat | test
    base_url: Mapped[str] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_discovered: Mapped[bool] = mapped_column(Boolean, default=False)
    # Name of an environment variable holding an API key. The key itself is never stored.
    api_key_env: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # True when an API key is stored in the OS keychain for this provider.
    has_secret: Mapped[bool] = mapped_column(Boolean, default=False)
    # Requests leave this device (cloud API). Governs tasks and gateway access.
    is_cloud: Mapped[bool] = mapped_column(Boolean, default=False)
    # Personal agent connections (kind cli_agent: Claude Code, Codex, Gemini CLI, ...) belong to the
    # account that connected them; only that account's APIs may use them.
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="unknown")  # online|offline|error|unknown
    version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    models: Mapped[list[ModelRecord]] = relationship(
        back_populates="provider", cascade="all, delete-orphan"
    )


class ModelRecord(Base):
    __tablename__ = "models"
    __table_args__ = (UniqueConstraint("provider_id", "name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(200))
    family: Mapped[str | None] = mapped_column(String(100), nullable=True)
    parameter_size: Mapped[str | None] = mapped_column(String(50), nullable=True)
    quantization: Mapped[str | None] = mapped_column(String(50), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    context_length: Mapped[int | None] = mapped_column(Integer, nullable=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    provider: Mapped[Provider] = relationship(back_populates="models")


# --------------------------------------------------------------------------- agents
class Agent(Base):
    __tablename__ = "agents"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(200), default="")
    system_prompt: Mapped[str] = mapped_column(Text, default="")
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    model_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    temperature: Mapped[float] = mapped_column(Float, default=0.3)
    max_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tools: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # Tools this agent may run without approval in controlled/restricted mode.
    preapproved_tools: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # Optional narrowing of the global approved directories. Empty = all approved dirs.
    allowed_directories: Mapped[list[Any]] = mapped_column(JSON, default=list)
    autonomy_mode: Mapped[str | None] = mapped_column(String(20), nullable=True)  # null = global
    memory_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    memory_window: Mapped[int] = mapped_column(Integer, default=20)
    execution_mode: Mapped[str] = mapped_column(String(20), default="interactive")  # interactive|task
    max_steps: Mapped[int] = mapped_column(Integer, default=12)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Recruitment room personality (avatar, traits, voice, rules...). system_prompt is compiled from it.
    persona: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="created")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AgentConfigVersion(Base):
    """Immutable snapshot of an agent's configuration each time it changes."""

    __tablename__ = "agent_config_versions"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agents.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- conversations
class Conversation(Base):
    __tablename__ = "conversations"

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(200), default="New conversation")
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    model_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Set when the conversation belongs to an API. Such data is visible only to that API.
    api_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=True, index=True
    )
    session_key: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Lineage (Hermes-style): a fork or continuation points at the conversation it came from.
    parent_conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True, index=True
    )
    forked_from_message_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    # Running totals, kept by hub.database.usage (no COUNT(*) per list view).
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    last_activity_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    messages: Mapped[list[Message]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.id"
    )


class ConversationUsage(Base):
    """Per conversation and model: calls and tokens (Hermes ``session_model_usage``)."""

    __tablename__ = "conversation_usage"

    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True
    )
    model: Mapped[str] = mapped_column(String(200), primary_key=True)
    calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    # True when any count came from a length estimate rather than the provider.
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str] = mapped_column(String(20))  # user | assistant | system
    content: Mapped[str] = mapped_column(Text)
    model_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="complete")  # complete|partial|error
    token_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    conversation: Mapped[Conversation] = relationship(back_populates="messages")


# --------------------------------------------------------------------------- memory
class MemoryRecord(Base):
    """Durable memory. Indexed by the ``memory_fts`` FTS5 table (see migration)."""

    __tablename__ = "memory_records"

    id: Mapped[int] = mapped_column(primary_key=True)
    # conversation | task | agent | preference | execution | knowledge
    kind: Mapped[str] = mapped_column(String(20), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    content: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[Any]] = mapped_column(JSON, default=list)
    importance: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(50), default="user")  # user|agent|system
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=True, index=True
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="SET NULL"), nullable=True
    )
    # Set when the record belongs to an API. Such data is visible only to that API.
    api_key_id: Mapped[int | None] = mapped_column(
        ForeignKey("api_keys.id", ondelete="CASCADE"), nullable=True, index=True
    )
    access_count: Mapped[int] = mapped_column(Integer, default=0)
    last_accessed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- tasks
class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[int] = mapped_column(primary_key=True)
    objective: Mapped[str] = mapped_column(Text)
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    provider_id: Mapped[int | None] = mapped_column(
        ForeignKey("providers.id", ondelete="SET NULL"), nullable=True
    )
    model_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    autonomy_mode: Mapped[str] = mapped_column(String(20), default="supervised")
    # pending | planning | running | awaiting_approval | verifying | completed | failed
    # | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    plan: Mapped[list[Any]] = mapped_column(JSON, default=list)
    report: Mapped[str | None] = mapped_column(Text, nullable=True)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    resumable: Mapped[bool] = mapped_column(Boolean, default=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    max_steps: Mapped[int] = mapped_column(Integer, default=12)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    steps: Mapped[list[TaskStep]] = relationship(
        back_populates="task", cascade="all, delete-orphan", order_by="TaskStep.index"
    )


class TaskStep(Base):
    __tablename__ = "task_steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    index: Mapped[int] = mapped_column(Integer)
    kind: Mapped[str] = mapped_column(String(20))  # plan | tool | finish | verify | note
    description: Mapped[str] = mapped_column(Text, default="")
    thought: Mapped[str | None] = mapped_column(Text, nullable=True)
    tool_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    tool_args: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # pending | awaiting_approval | running | succeeded | failed | denied | rejected
    # | cancelled | interrupted
    status: Mapped[str] = mapped_column(String(20), default="pending")
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    approval_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    task: Mapped[Task] = relationship(back_populates="steps")


# --------------------------------------------------------------------------- tools / governance
class ToolDefinition(Base):
    __tablename__ = "tool_definitions"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    description: Mapped[str] = mapped_column(Text)
    risk_level: Mapped[str] = mapped_column(String(10))  # low | medium | high
    mutating: Mapped[bool] = mapped_column(Boolean, default=False)
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=30.0)


class ToolExecution(Base):
    __tablename__ = "tool_executions"

    id: Mapped[int] = mapped_column(primary_key=True)
    tool_name: Mapped[str] = mapped_column(String(100), index=True)
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="SET NULL"), nullable=True
    )
    step_id: Mapped[int | None] = mapped_column(
        ForeignKey("task_steps.id", ondelete="SET NULL"), nullable=True
    )
    args: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    # succeeded | failed | denied | timeout | cancelled
    status: Mapped[str] = mapped_column(String(20))
    decision: Mapped[str] = mapped_column(String(30), default="")  # how it was authorised
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PermissionPolicy(Base):
    """Governance rules.

    kind=directory : value is an absolute path. access = read | readwrite
    kind=command   : value is an executable name allowed for run_command
    Rules with agent_id=NULL are global.
    """

    __tablename__ = "permission_policies"
    __table_args__ = (UniqueConstraint("kind", "value", "agent_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[str] = mapped_column(String(1000))
    access: Mapped[str] = mapped_column(String(20), default="read")
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="CASCADE"), nullable=True
    )
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ApprovalRequest(Base):
    __tablename__ = "approval_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_id: Mapped[int | None] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE"), nullable=True, index=True
    )
    step_id: Mapped[int | None] = mapped_column(
        ForeignKey("task_steps.id", ondelete="CASCADE"), nullable=True
    )
    agent_id: Mapped[int | None] = mapped_column(
        ForeignKey("agents.id", ondelete="SET NULL"), nullable=True
    )
    tool_name: Mapped[str] = mapped_column(String(100))
    args: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    risk_level: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)
    # agent | tool | model | approval | task | provider | memory | security | system
    category: Mapped[str] = mapped_column(String(20), index=True)
    action: Mapped[str] = mapped_column(String(100))
    level: Mapped[str] = mapped_column(String(10), default="info")  # info | warning | error
    actor: Mapped[str] = mapped_column(String(100), default="system")
    message: Mapped[str] = mapped_column(Text, default="")
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    task_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class AppSetting(Base):
    __tablename__ = "app_settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class ApiKey(Base):
    """Key for the OpenAI-compatible gateway (/v1). Only a SHA-256 hash is stored."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(20))  # shown in the UI to identify the key
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    # Model names this key may use. Empty list = every available model.
    allowed_models: Mapped[list[Any]] = mapped_column(JSON, default=list)
    # Whether "agent:<name>" models (agent instructions + memory) are allowed.
    allow_agents: Mapped[bool] = mapped_column(Boolean, default=True)
    # Cloud models cost money and send data off-device, so keys must opt in.
    allow_cloud: Mapped[bool] = mapped_column(Boolean, default=False)
    rate_limit_per_minute: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    owner_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    # Agent API: every request is answered by this agent, whatever "model" the client sends.
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # Keep this API's conversations (its own isolated history).
    store_history: Mapped[bool] = mapped_column(Boolean, default=True)
    # Let this API read (never write) the shared Local Mind knowledge.
    use_mind: Mapped[bool] = mapped_column(Boolean, default=False)
    # Spending guard: tokens (input + output) this key may use per UTC day. None = unlimited.
    daily_token_limit: Mapped[int | None] = mapped_column(Integer, nullable=True)
    request_count: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ModelRoute(Base):
    """Orchestrator route: a virtual model name served by an ordered set of real models.

    strategy=fallback    : try targets in order until one succeeds
    strategy=round_robin : rotate the starting target per request, others are fallbacks
    targets: [{"provider_id": int, "model": str}, ...]
    """

    __tablename__ = "model_routes"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    strategy: Mapped[str] = mapped_column(String(20), default="fallback")
    targets: Mapped[list[Any]] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


# --------------------------------------------------------------------------- accounts
class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    display_name: Mapped[str] = mapped_column(String(100), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UserSession(Base):
    """Login session. Only a SHA-256 hash of the cookie token is stored."""

    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime)


# --------------------------------------------------------------------------- local mind
class MindExample(Base):
    """A prompt/response pair merged into the Local Mind (training data)."""

    __tablename__ = "mind_examples"

    id: Mapped[int] = mapped_column(primary_key=True)
    prompt: Mapped[str] = mapped_column(Text)
    response: Mapped[str] = mapped_column(Text)
    source_type: Mapped[str] = mapped_column(String(20))  # api | conversation
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_label: Mapped[str] = mapped_column(String(200), default="")
    content_hash: Mapped[str] = mapped_column(String(64), unique=True)
    distilled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MindMerge(Base):
    __tablename__ = "mind_merges"

    id: Mapped[int] = mapped_column(primary_key=True)
    source_type: Mapped[str] = mapped_column(String(20))
    source_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_label: Mapped[str] = mapped_column(String(200), default="")
    memories_added: Mapped[int] = mapped_column(Integer, default=0)
    examples_added: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class MindJob(Base):
    __tablename__ = "mind_jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # distill | export | finetune
    status: Mapped[str] = mapped_column(String(20), default="running")
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    log: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# --------------------------------------------------------------------------- labs
class Lab(Base):
    """A team of agents organised in departments that runs missions with a review protocol."""
    __tablename__ = "labs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # default brain for members without their own model
    model_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("providers.id", ondelete="SET NULL"), nullable=True)
    concurrency: Mapped[int] = mapped_column(Integer, default=3)
    rules: Mapped[str] = mapped_column(Text, default="")  # operating rules shared with every member
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    members: Mapped[list[LabMember]] = relationship(back_populates="lab", cascade="all, delete-orphan",
                                                    order_by="LabMember.number")


class LabMember(Base):
    __tablename__ = "lab_members"

    id: Mapped[int] = mapped_column(primary_key=True)
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    number: Mapped[int] = mapped_column(Integer, default=0)
    title: Mapped[str] = mapped_column(String(150))
    department: Mapped[str] = mapped_column(String(150), default="General")
    charter: Mapped[str] = mapped_column(Text, default="")
    role: Mapped[str] = mapped_column(String(20), default="member")  # member | lead | red_team
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | fired
    hired_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    fired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    fire_reason: Mapped[str] = mapped_column(Text, default="")

    lab: Mapped[Lab] = relationship(back_populates="members")


class LabMission(Base):
    __tablename__ = "lab_missions"

    id: Mapped[int] = mapped_column(primary_key=True)
    lab_id: Mapped[int] = mapped_column(ForeignKey("labs.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200))
    brief: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(20), default="quick")  # quick | full | custom
    member_ids: Mapped[list[Any]] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(20), default="queued")
    phase: Mapped[str] = mapped_column(String(20), default="mandate")
    final_report: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class LabArtifact(Base):
    """One piece of work on a mission's artefact board, with its receipt (who, phase, model, time)."""
    __tablename__ = "lab_artifacts"

    id: Mapped[int] = mapped_column(primary_key=True)
    mission_id: Mapped[int] = mapped_column(ForeignKey("lab_missions.id", ondelete="CASCADE"), index=True)
    member_id: Mapped[int | None] = mapped_column(ForeignKey("lab_members.id", ondelete="SET NULL"), nullable=True)
    author: Mapped[str] = mapped_column(String(200))
    department: Mapped[str] = mapped_column(String(150), default="")
    phase: Mapped[str] = mapped_column(String(20))  # mandate | independent | review | draft | redteam | final
    reviews_id: Mapped[int | None] = mapped_column(ForeignKey("lab_artifacts.id", ondelete="SET NULL"), nullable=True)
    content: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="done")  # done | failed
    model: Mapped[str] = mapped_column(String(200), default="")
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- orchestration (VNX-style)
class Dispatch(Base):
    """One unit of orchestrated work (a lab mission, a task, a delegated job) with a lease.

    The state machine is enforced by ``hub.database.dispatch``:
      queued -> running -> completed | failed | cancelled
      running -> stalled (lease expired, no heartbeat) -> running | failed | cancelled
    """

    __tablename__ = "dispatches"

    id: Mapped[int] = mapped_column(primary_key=True)
    dispatch_id: Mapped[str] = mapped_column(String(64), unique=True)  # e.g. 20261215-171455-lab-3f9a
    kind: Mapped[str] = mapped_column(String(30), index=True)  # lab_mission | task | job
    subject_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # id in the kind's own table
    title: Mapped[str] = mapped_column(String(300), default="")
    instruction: Mapped[str] = mapped_column(Text, default="")
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"), nullable=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    parent_dispatch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    state: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    lease_seconds: Mapped[int] = mapped_column(Integer, default=300)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    progress: Mapped[str] = mapped_column(String(300), default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class LedgerReceipt(Base):
    """Append-only, hash-chained receipt (VNX receipt ledger).

    Each row's ``hash`` is SHA-256 over its canonical content plus the previous row's hash, so
    any later edit or deletion breaks the chain and ``ledger.verify()`` reports where. SQLite
    triggers (migration 0009) refuse UPDATE and DELETE on this table.
    """

    __tablename__ = "ledger_receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    ts: Mapped[str] = mapped_column(String(32), index=True)  # ISO-8601 UTC, part of the hash
    event_type: Mapped[str] = mapped_column(String(60), index=True)  # model.call | dispatch.running | ...
    dispatch_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    actor: Mapped[str] = mapped_column(String(100), default="system")
    agent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(100), nullable=True)
    model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # ok | failed | info
    decision: Mapped[str] = mapped_column(String(20))  # accept | investigate | reject
    reason: Mapped[str] = mapped_column(String(300), default="")
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class ApiKeyUsageDaily(Base):
    """Tokens and requests per API key per UTC day (spending limits and spike alerts)."""

    __tablename__ = "api_key_usage_daily"

    api_key_id: Mapped[int] = mapped_column(ForeignKey("api_keys.id", ondelete="CASCADE"), primary_key=True)
    day: Mapped[str] = mapped_column(String(10), primary_key=True)  # YYYY-MM-DD (UTC)
    requests: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated: Mapped[bool] = mapped_column(Boolean, default=False)
    alerted: Mapped[bool] = mapped_column(Boolean, default=False)


class Embedding(Base):
    """A vector for semantic search: float32 little-endian, L2-normalised."""

    __tablename__ = "embeddings"
    __table_args__ = (UniqueConstraint("kind", "ref_id", "model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # memory
    ref_id: Mapped[int] = mapped_column(Integer, index=True)
    model: Mapped[str] = mapped_column(String(200))
    dim: Mapped[int] = mapped_column(Integer)
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)



# --------------------------------------------------------------------------- training center
class TrainingProgram(Base):
    """An AI being trained: its goal and skills, its teachers and judge, and how it is trained."""

    __tablename__ = "training_programs"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    goal: Mapped[str] = mapped_column(Text, default="")
    skills: Mapped[list[Any]] = mapped_column(JSON, default=list)  # ["SQL joins", "polite refusals", ...]
    # The trainee as it runs today (Ollama model), used for exams before training.
    trainee_model: Mapped[str] = mapped_column(String(200), default="")
    trainee_provider_id: Mapped[int | None] = mapped_column(ForeignKey("providers.id", ondelete="SET NULL"),
                                                            nullable=True)
    # Weights to fine-tune (Hugging Face id or local folder for mlx-lm).
    base_model: Mapped[str] = mapped_column(String(300), default="")
    output_name: Mapped[str] = mapped_column(String(100), default="")  # Ollama name for trained versions
    method: Mapped[str] = mapped_column(String(20), default="lora")  # lora | dataset
    # teachers: [{"type": "model", "model": "qwen3:8b", "provider_id": 1} | {"type": "agent", "agent_id": 3}]
    teachers: Mapped[list[Any]] = mapped_column(JSON, default=list)
    judge: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # same shape as a teacher; None = auto
    config: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # examples_per_skill, rounds, target, ...
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="idle")  # idle | training | graduated | failed
    best_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    current_model: Mapped[str | None] = mapped_column(String(200), nullable=True)  # newest trained version
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class TrainingRun(Base):
    """One round: lessons -> review -> dataset -> training -> exam."""

    __tablename__ = "training_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    program_id: Mapped[int] = mapped_column(ForeignKey("training_programs.id", ondelete="CASCADE"), index=True)
    round: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | completed | failed | cancelled
    phase: Mapped[str] = mapped_column(String(20), default="curriculum")
    dispatch_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    focus: Mapped[list[Any]] = mapped_column(JSON, default=list)  # skills weighted this round
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    scores_before: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # skill -> 0..10
    scores_after: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    model_trained: Mapped[str | None] = mapped_column(String(200), nullable=True)
    log: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class TrainingExample(Base):
    """A lesson written by a teacher and graded by the judge; or an exam question (split='exam')."""

    __tablename__ = "training_examples"
    __table_args__ = (UniqueConstraint("program_id", "content_hash"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    program_id: Mapped[int] = mapped_column(ForeignKey("training_programs.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[int | None] = mapped_column(ForeignKey("training_runs.id", ondelete="SET NULL"), nullable=True)
    skill: Mapped[str] = mapped_column(String(200), default="")
    prompt: Mapped[str] = mapped_column(Text)
    response: Mapped[str] = mapped_column(Text)
    teacher: Mapped[str] = mapped_column(String(200), default="")
    split: Mapped[str] = mapped_column(String(10), default="train")  # train | exam
    score: Mapped[float | None] = mapped_column(Float, nullable=True)  # judge 0..10
    verdict: Mapped[str] = mapped_column(String(20), default="pending")  # pending | accepted | rejected
    judge_note: Mapped[str] = mapped_column(Text, default="")
    content_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


# --------------------------------------------------------------------------- knowledge base
class KnowledgeBase(Base):
    """A searchable collection of your documents. Chats, agents and the Training Center draw on it."""

    __tablename__ = "knowledge_bases"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    auto_use: Mapped[bool] = mapped_column(Boolean, default=True)  # add relevant passages to chats
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    sources: Mapped[list[KnowledgeSource]] = relationship(back_populates="kb", cascade="all, delete-orphan",
                                                          passive_deletes=True, order_by="KnowledgeSource.id")


class KnowledgeSource(Base):
    """Where documents come from: a watched folder, an uploaded file or pasted text."""

    __tablename__ = "knowledge_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # folder | file | text
    path: Mapped[str] = mapped_column(Text, default="")  # folder path, or the upload's name
    title: Mapped[str] = mapped_column(String(300), default="")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | scanning | ready | error
    error: Mapped[str] = mapped_column(Text, default="")
    last_scanned_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    kb: Mapped[KnowledgeBase] = relationship(back_populates="sources")


class KnowledgeDocument(Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (UniqueConstraint("source_id", "path"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    source_id: Mapped[int] = mapped_column(ForeignKey("knowledge_sources.id", ondelete="CASCADE"), index=True)
    path: Mapped[str] = mapped_column(Text)  # file path (folder sources) or a name
    title: Mapped[str] = mapped_column(String(300), default="")
    content_hash: Mapped[str] = mapped_column(String(64), default="")
    mtime: Mapped[float] = mapped_column(Float, default=0.0)
    size: Mapped[int] = mapped_column(Integer, default=0)
    chunk_count: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class KnowledgeChunk(Base):
    """A passage of a document. Indexed by the ``knowledge_fts`` FTS5 table (see migration 0012)."""

    __tablename__ = "knowledge_chunks"

    id: Mapped[int] = mapped_column(primary_key=True)
    kb_id: Mapped[int] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"), index=True)
    doc_id: Mapped[int] = mapped_column(ForeignKey("knowledge_documents.id", ondelete="CASCADE"), index=True)
    ord: Mapped[int] = mapped_column(Integer, default=0)
    heading: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text)


# --------------------------------------------------------------------------- feedback & autopilot
class ChatFeedback(Base):
    """A 👍 / 👎 on an assistant reply: the quality signal Autopilot learns from."""

    __tablename__ = "chat_feedback"

    id: Mapped[int] = mapped_column(primary_key=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id", ondelete="CASCADE"), unique=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(200), default="")
    model: Mapped[str] = mapped_column(String(200), default="", index=True)
    task_class: Mapped[str] = mapped_column(String(30), default="general", index=True)
    rating: Mapped[int] = mapped_column(Integer)  # +1 | -1
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, index=True)


class AutopilotAssignment(Base):
    """A model Autopilot trained for one task class: on trial (canary), promoted, or rolled back."""

    __tablename__ = "autopilot_assignments"

    id: Mapped[int] = mapped_column(primary_key=True)
    task_class: Mapped[str] = mapped_column(String(30), index=True)
    provider_id: Mapped[int | None] = mapped_column(ForeignKey("providers.id", ondelete="SET NULL"), nullable=True)
    model: Mapped[str] = mapped_column(String(200))
    program_id: Mapped[int | None] = mapped_column(ForeignKey("training_programs.id", ondelete="SET NULL"),
                                                   nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="canary")  # canary | promoted | rolled_back
    share: Mapped[float] = mapped_column(Float, default=0.2)  # canary: fraction of `auto` requests
    verdict: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # numbers behind the decision
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
