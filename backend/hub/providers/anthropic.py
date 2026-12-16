"""Anthropic Messages API adapter (Claude). https://docs.anthropic.com/en/api/messages"""
from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator

from hub.providers.base import (
    ChatMessage,
    ChatOptions,
    ChatResult,
    HealthResult,
    ModelInfo,
    ModelProvider,
    ProviderError,
)
from hub.providers.http import make_client, to_provider_error

API_VERSION = "2023-06-01"
DEFAULT_MAX_TOKENS = 4096


def to_anthropic(messages: list[ChatMessage]) -> tuple[str | None, list[dict]]:
    """Split out system prompts and merge consecutive same-role turns (required by the API)."""
    system = "\n\n".join(m.content for m in messages if m.role == "system") or None
    out: list[dict] = []
    for m in messages:
        if m.role == "system":
            continue
        if out and out[-1]["role"] == m.role:
            out[-1]["content"] += "\n\n" + m.content
        else:
            out.append({"role": m.role, "content": m.content})
    if out and out[0]["role"] != "user":
        out.insert(0, {"role": "user", "content": "(continue)"})
    return system, out


class AnthropicProvider(ModelProvider):
    kind = "anthropic"

    def _client(self, timeout: float | None = None):
        if not self.api_key:
            raise ProviderError("Anthropic API key is not configured")
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION}
        root = self.base_url if self.base_url.endswith("/v1") else self.base_url + "/v1"
        return make_client(root, timeout or self.timeout, self.connect_timeout, headers)

    async def health(self) -> HealthResult:
        start = time.perf_counter()
        try:
            async with self._client(timeout=10) as c:
                r = await c.get("/models", params={"limit": 1})
                r.raise_for_status()
            return HealthResult(ok=True, latency_ms=(time.perf_counter() - start) * 1000)
        except Exception as exc:  # noqa: BLE001
            return HealthResult(ok=False, error=str(to_provider_error(exc, "anthropic health")))

    async def list_models(self) -> list[ModelInfo]:
        try:
            async with self._client(timeout=15) as c:
                r = await c.get("/models", params={"limit": 100})
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, "anthropic list models") from exc
        return [ModelInfo(name=m["id"], family="claude",
                          details={"display_name": m.get("display_name"), "created_at": m.get("created_at")})
                for m in data.get("data", [])]

    def _payload(self, model: str, messages: list[ChatMessage], options: ChatOptions, stream: bool) -> dict:
        system, msgs = to_anthropic(messages)
        payload: dict = {"model": model, "messages": msgs, "stream": stream,
                         "max_tokens": options.max_tokens or DEFAULT_MAX_TOKENS}
        if system:
            payload["system"] = system
        if options.temperature is not None:
            payload["temperature"] = min(options.temperature, 1.0)
        return payload

    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult:
        try:
            async with self._client(options.timeout) as c:
                r = await c.post("/messages", json=self._payload(model, messages, options, False))
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"anthropic chat ({model})") from exc
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return ChatResult(content=text, model=model, prompt_tokens=usage.get("input_tokens"),
                          completion_tokens=usage.get("output_tokens"))

    async def stream_chat(self, model: str, messages: list[ChatMessage],
                          options: ChatOptions) -> AsyncIterator[str]:
        try:
            async with self._client(options.timeout) as c:
                async with c.stream("POST", "/messages",
                                    json=self._payload(model, messages, options, True)) as r:
                    if r.status_code >= 400:
                        body = (await r.aread()).decode(errors="replace")[:300]
                        raise ProviderError(f"anthropic chat ({model}): HTTP {r.status_code} {body}",
                                            retryable=r.status_code >= 500 or r.status_code == 429)
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        ev = json.loads(line[5:].strip())
                        if ev.get("type") == "content_block_delta":
                            text = (ev.get("delta") or {}).get("text")
                            if text:
                                yield text
                        elif ev.get("type") == "error":
                            raise ProviderError(f"anthropic chat ({model}): {ev.get('error')}")
                        elif ev.get("type") == "message_stop":
                            break
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"anthropic chat ({model})") from exc
