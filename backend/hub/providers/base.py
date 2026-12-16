"""Provider abstraction. Every inference runtime is wrapped in a ``ModelProvider``."""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


class ProviderError(Exception):
    """Raised for any provider failure (connection, HTTP, protocol)."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class ChatMessage:
    role: str  # system | user | assistant
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass
class ModelInfo:
    name: str
    family: str | None = None
    parameter_size: str | None = None
    quantization: str | None = None
    size_bytes: int | None = None
    context_length: int | None = None
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class HealthResult:
    ok: bool
    latency_ms: float | None = None
    version: str | None = None
    error: str | None = None


@dataclass
class ChatOptions:
    temperature: float | None = None
    max_tokens: int | None = None
    json_mode: bool = False
    timeout: float | None = None
    # Reasoning ("thinking") for models that support it. None = runtime default.
    think: bool | None = None


@dataclass
class ChatResult:
    content: str
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    raw: dict[str, Any] = field(default_factory=dict)


class ModelProvider(ABC):
    kind: str = "base"

    def __init__(self, base_url: str, *, api_key: str | None = None, timeout: float = 120.0,
                 connect_timeout: float = 3.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.connect_timeout = connect_timeout

    @abstractmethod
    async def health(self) -> HealthResult: ...

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]: ...

    async def model_details(self, name: str) -> ModelInfo | None:  # noqa: ARG002
        return None

    @abstractmethod
    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult: ...

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:  # noqa: ARG002
        """Embedding vectors, one per text. Runtimes without an embeddings endpoint raise."""
        raise ProviderError(f"{self.kind} runtimes do not provide embeddings here")

    @abstractmethod
    def stream_chat(
        self, model: str, messages: list[ChatMessage], options: ChatOptions
    ) -> AsyncIterator[str]: ...
