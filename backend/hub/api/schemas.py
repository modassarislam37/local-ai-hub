"""Request schemas (strict validation of all API input)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from hub.memory.service import MEMORY_KINDS

Mode = Literal["supervised", "controlled", "restricted"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProviderCreate(Strict):
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["ollama", "openai_compat", "anthropic"]
    base_url: str = Field(min_length=1, max_length=500)
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,99}$")
    # Write-only: stored in the OS keychain, never in the database or any response.
    api_key: str | None = Field(default=None, min_length=1, max_length=500)
    enabled: bool = True

    @field_validator("base_url")
    @classmethod
    def http_only(cls, v: str) -> str:
        if not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return v.rstrip("/")


class ProviderUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    base_url: str | None = None
    api_key_env: str | None = Field(default=None, pattern=r"^[A-Z_][A-Z0-9_]{0,99}$")
    api_key: str | None = Field(default=None, min_length=1, max_length=500)
    enabled: bool | None = None


class AgentBase(Strict):
    description: str = Field(default="", max_length=2000)
    role: str = Field(default="", max_length=200)
    system_prompt: str = Field(default="", max_length=20000)
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)
    temperature: float = Field(default=0.3, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=131072)
    tools: list[str] = Field(default_factory=list)
    preapproved_tools: list[str] = Field(default_factory=list)
    allowed_directories: list[str] = Field(default_factory=list)
    autonomy_mode: Mode | None = None
    memory_enabled: bool = True
    memory_window: int = Field(default=20, ge=0, le=200)
    execution_mode: Literal["interactive", "task"] = "interactive"
    max_steps: int = Field(default=12, ge=1, le=50)
    enabled: bool = True


class AgentCreate(AgentBase):
    name: str = Field(min_length=1, max_length=100)


class AgentUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    role: str | None = Field(default=None, max_length=200)
    system_prompt: str | None = Field(default=None, max_length=20000)
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1, le=131072)
    tools: list[str] | None = None
    preapproved_tools: list[str] | None = None
    allowed_directories: list[str] | None = None
    autonomy_mode: Mode | None = None
    memory_enabled: bool | None = None
    memory_window: int | None = Field(default=None, ge=0, le=200)
    execution_mode: Literal["interactive", "task"] | None = None
    max_steps: int | None = Field(default=None, ge=1, le=50)
    enabled: bool | None = None


class ConversationCreate(Strict):
    title: str | None = Field(default=None, max_length=200)
    agent_id: int | None = None
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)


class ConversationUpdate(Strict):
    title: str | None = Field(default=None, max_length=200)
    agent_id: int | None = None
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)


class ChatSend(Strict):
    content: str = Field(min_length=1, max_length=100000)
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)


class MemoryCreate(Strict):
    kind: Literal[MEMORY_KINDS] = "knowledge"  # type: ignore[valid-type]
    title: str = Field(default="", max_length=300)
    content: str = Field(min_length=1, max_length=20000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    importance: int = Field(default=1, ge=1, le=5)
    agent_id: int | None = None


class TaskCreate(Strict):
    objective: str = Field(min_length=3, max_length=5000)
    agent_id: int | None = None
    provider_id: int | None = None
    model_name: str | None = Field(default=None, max_length=200)
    autonomy_mode: Mode | None = None
    max_steps: int | None = Field(default=None, ge=1, le=50)


class ApprovalDecision(Strict):
    approve: bool
    note: str | None = Field(default=None, max_length=1000)


class DirectoryCreate(Strict):
    path: str = Field(min_length=1, max_length=1000)
    access: Literal["read", "readwrite"] = "read"


class CommandCreate(Strict):
    command: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9._+-]+$")


class ToolUpdate(Strict):
    enabled: bool


class SettingsUpdate(Strict):
    values: dict[str, Any]


class RouteTarget(Strict):
    provider_id: int | None = None
    model: str = Field(min_length=1, max_length=200)


class RouteCreate(Strict):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    description: str = Field(default="", max_length=1000)
    strategy: Literal["fallback", "round_robin"] = "fallback"
    targets: list[RouteTarget] = Field(min_length=1, max_length=20)
    enabled: bool = True


class RouteUpdate(Strict):
    name: str | None = Field(default=None, min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    description: str | None = Field(default=None, max_length=1000)
    strategy: Literal["fallback", "round_robin"] | None = None
    targets: list[RouteTarget] | None = Field(default=None, min_length=1, max_length=20)
    enabled: bool | None = None


class RouteTest(Strict):
    prompt: str = Field(default="Reply with one short sentence saying which model you are.", max_length=2000)
