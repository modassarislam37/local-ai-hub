"""Adapter for OpenAI-compatible local servers: LM Studio, llama.cpp server, vLLM, LocalAI, Jan."""
from __future__ import annotations

import json
import re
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


# Cloud catalogues (OpenAI, Gemini, ...) list embedding/audio/image models too; hide them.
_NON_CHAT = re.compile(r"embed|whisper|tts|dall-e|moderation|davinci|babbage|transcribe|"
                       r"image|audio|realtime|search|computer-use|imagen|veo|aqa|rerank", re.I)


class OpenAICompatProvider(ModelProvider):
    kind = "openai_compat"

    def _root(self) -> str:
        # Accept both http://host:1234 and http://host:1234/v1
        return self.base_url if self.base_url.endswith("/v1") else self.base_url + "/v1"

    def _client(self, timeout: float | None = None):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        return make_client(self._root(), timeout or self.timeout, self.connect_timeout, headers)

    async def health(self) -> HealthResult:
        start = time.perf_counter()
        try:
            async with self._client(timeout=5) as c:
                r = await c.get("/models")
                r.raise_for_status()
                if "data" not in r.json():
                    raise ProviderError("unexpected /models response")
            return HealthResult(ok=True, latency_ms=(time.perf_counter() - start) * 1000)
        except Exception as exc:  # noqa: BLE001
            return HealthResult(ok=False, error=str(to_provider_error(exc, "openai-compat health")))

    async def list_models(self) -> list[ModelInfo]:
        try:
            async with self._client(timeout=10) as c:
                r = await c.get("/models")
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, "openai-compat list models") from exc
        out = []
        for m in data.get("data", []):
            if _NON_CHAT.search(m.get("id", "")):
                continue
            ctx = m.get("context_length") or (m.get("meta") or {}).get("n_ctx_train")
            out.append(ModelInfo(name=m["id"], context_length=ctx if isinstance(ctx, int) else None,
                                 details={"owned_by": m.get("owned_by")}))
        return out

    def _payload(self, model, messages, options: ChatOptions, stream: bool) -> dict:
        payload: dict = {"model": model, "messages": [m.as_dict() for m in messages], "stream": stream}
        if options.temperature is not None:
            payload["temperature"] = options.temperature
        if options.max_tokens:
            payload["max_tokens"] = options.max_tokens
        # json_mode is not sent: support for response_format varies across servers.
        # The orchestrator parses JSON defensively instead.
        return payload

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        try:
            async with self._client() as c:
                r = await c.post("/embeddings", json={"model": model, "input": texts})
                r.raise_for_status()
                return [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d.get("index", 0))]
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"embed {model}") from exc

    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult:
        try:
            async with self._client(options.timeout) as c:
                r = await c.post("/chat/completions", json=self._payload(model, messages, options, False))
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"openai-compat chat ({model})") from exc
        try:
            content = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError) as exc:
            raise ProviderError(f"openai-compat chat ({model}): malformed response") from exc
        usage = data.get("usage") or {}
        return ChatResult(content=content, model=model, prompt_tokens=usage.get("prompt_tokens"),
                          completion_tokens=usage.get("completion_tokens"))

    async def stream_chat(self, model: str, messages: list[ChatMessage],
                          options: ChatOptions) -> AsyncIterator[str]:
        try:
            async with self._client(options.timeout) as c:
                async with c.stream("POST", "/chat/completions",
                                    json=self._payload(model, messages, options, True)) as r:
                    if r.status_code >= 400:
                        body = (await r.aread()).decode(errors="replace")[:300]
                        raise ProviderError(f"openai-compat chat ({model}): HTTP {r.status_code} {body}")
                    async for line in r.aiter_lines():
                        line = line.strip()
                        if not line.startswith("data:"):
                            continue
                        data = line[5:].strip()
                        if data == "[DONE]":
                            break
                        chunk = json.loads(data)
                        choices = chunk.get("choices") or []
                        if choices:
                            piece = (choices[0].get("delta") or {}).get("content")
                            if piece:
                                yield piece
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"openai-compat chat ({model})") from exc
