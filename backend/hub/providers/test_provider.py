"""Deterministic scripted provider for automated tests and offline demos.

It is NOT a language model. It is only registered when HUB_ENABLE_TEST_PROVIDER=1
and is clearly labelled as ``kind=test`` everywhere it appears.

Behaviour:
* If a script has been queued with :func:`queue_responses`, responses are popped in order.
* Otherwise, chat replies echo the last user message.
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator

from hub.providers.base import (
    ChatMessage,
    ChatOptions,
    ChatResult,
    HealthResult,
    ModelInfo,
    ModelProvider,
)

_script: deque[str | float] = deque()
calls: list[list[ChatMessage]] = []


def queue_responses(*responses: str | float) -> None:
    """Queue responses. A float entry means 'sleep this many seconds' before the next response."""
    _script.extend(responses)


def reset() -> None:
    _script.clear()
    calls.clear()


class TestProvider(ModelProvider):
    kind = "test"
    __test__ = False  # not a pytest class

    async def health(self) -> HealthResult:
        return HealthResult(ok=True, latency_ms=0.1, version="test")

    async def list_models(self) -> list[ModelInfo]:
        return [ModelInfo(name="scripted-test-model", family="test", context_length=8192,
                          details={"note": "deterministic test provider, not a real model"})]

    async def _next(self, messages: list[ChatMessage]) -> str:
        calls.append(list(messages))
        while _script and isinstance(_script[0], float):
            await asyncio.sleep(_script.popleft())  # type: ignore[arg-type]
        if _script:
            return str(_script.popleft())
        last_user = next((m.content for m in reversed(messages) if m.role == "user"), "")
        return f"[test-provider echo] {last_user}"

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:  # noqa: ARG002
        """Deterministic bag-of-words hashing vectors (64 dims): texts sharing words are close."""
        import hashlib
        import math
        import re

        out = []
        for t in texts:
            v = [0.0] * 64
            for w in re.findall(r"[a-z0-9]+", t.lower()):
                v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 64] += 1.0
            n = math.sqrt(sum(x * x for x in v)) or 1.0
            out.append([x / n for x in v])
        return out

    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult:
        return ChatResult(content=await self._next(messages), model=model)

    async def stream_chat(self, model: str, messages: list[ChatMessage],
                          options: ChatOptions) -> AsyncIterator[str]:
        text = await self._next(messages)
        for i in range(0, len(text), 8):
            yield text[i : i + 8]
            await asyncio.sleep(0)
