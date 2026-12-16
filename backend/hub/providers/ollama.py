"""Ollama adapter (https://github.com/ollama/ollama/blob/main/docs/api.md)."""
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


class OllamaProvider(ModelProvider):
    kind = "ollama"
    # (base_url, model) -> capabilities, e.g. ["completion", "tools", "thinking"]
    _caps: dict[tuple[str, str], list[str]] = {}

    def _client(self, timeout: float | None = None):
        return make_client(self.base_url, timeout or self.timeout, self.connect_timeout)

    async def health(self) -> HealthResult:
        start = time.perf_counter()
        try:
            async with self._client(timeout=5) as c:
                r = await c.get("/api/version")
                r.raise_for_status()
                version = r.json().get("version")
            return HealthResult(ok=True, latency_ms=(time.perf_counter() - start) * 1000, version=version)
        except Exception as exc:  # noqa: BLE001
            return HealthResult(ok=False, error=str(to_provider_error(exc, "ollama health")))

    async def list_models(self) -> list[ModelInfo]:
        try:
            async with self._client(timeout=10) as c:
                r = await c.get("/api/tags")
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, "ollama list models") from exc
        out: list[ModelInfo] = []
        for m in data.get("models", []):
            d = m.get("details") or {}
            out.append(
                ModelInfo(
                    name=m.get("name") or m.get("model"),
                    family=d.get("family"),
                    parameter_size=d.get("parameter_size"),
                    quantization=d.get("quantization_level"),
                    size_bytes=m.get("size"),
                    details={"format": d.get("format"), "families": d.get("families"),
                             "modified_at": m.get("modified_at"), "digest": m.get("digest")},
                )
            )
        return out

    async def model_details(self, name: str) -> ModelInfo | None:
        try:
            async with self._client(timeout=10) as c:
                r = await c.post("/api/show", json={"model": name})
                r.raise_for_status()
                data = r.json()
        except Exception:  # noqa: BLE001
            return None
        ctx = None
        for k, v in (data.get("model_info") or {}).items():
            if k.endswith(".context_length") and isinstance(v, int):
                ctx = v
        caps = data.get("capabilities")
        return ModelInfo(name=name, context_length=ctx,
                         details={"capabilities": caps} if caps else {})

    async def _capabilities(self, model: str) -> list[str]:
        key = (self.base_url, model)
        if key not in self._caps:
            d = await self.model_details(model)
            caps = (d.details.get("capabilities") if d else None) or []
            if d is None:
                return []  # don't cache failures
            self._caps[key] = list(caps)
        return self._caps[key]

    async def _payload(self, model: str, messages: list[ChatMessage], options: ChatOptions, stream: bool):
        opts: dict = {}
        if options.temperature is not None:
            opts["temperature"] = options.temperature
        if options.max_tokens:
            opts["num_predict"] = options.max_tokens
        payload = {"model": model, "messages": [m.as_dict() for m in messages],
                   "stream": stream, "options": opts}
        if options.json_mode:
            payload["format"] = "json"
        # Only send "think" to models that support it; others reject the parameter.
        if options.think is not None and "thinking" in await self._capabilities(model):
            payload["think"] = options.think
        return payload

    async def embed(self, model: str, texts: list[str]) -> list[list[float]]:
        try:
            async with self._client() as c:
                r = await c.post("/api/embed", json={"model": model, "input": texts})
                r.raise_for_status()
                return r.json()["embeddings"]
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"Ollama embed {model}") from exc

    async def chat(self, model: str, messages: list[ChatMessage], options: ChatOptions) -> ChatResult:
        try:
            async with self._client(options.timeout) as c:
                r = await c.post("/api/chat", json=await self._payload(model, messages, options, False))
                r.raise_for_status()
                data = r.json()
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"ollama chat ({model})") from exc
        if "error" in data:
            raise ProviderError(f"ollama chat ({model}): {data['error']}")
        return ChatResult(
            content=(data.get("message") or {}).get("content", ""),
            model=model,
            prompt_tokens=data.get("prompt_eval_count"),
            completion_tokens=data.get("eval_count"),
        )

    async def stream_chat(self, model: str, messages: list[ChatMessage],
                          options: ChatOptions) -> AsyncIterator[str]:
        try:
            async with self._client(options.timeout) as c:
                async with c.stream(
                    "POST", "/api/chat", json=await self._payload(model, messages, options, True)
                ) as r:
                    if r.status_code >= 400:
                        body = (await r.aread()).decode(errors="replace")[:300]
                        raise ProviderError(f"ollama chat ({model}): HTTP {r.status_code} {body}")
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if "error" in chunk:
                            raise ProviderError(f"ollama chat ({model}): {chunk['error']}")
                        piece = (chunk.get("message") or {}).get("content")
                        if piece:
                            yield piece
                        if chunk.get("done"):
                            break
        except ProviderError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise to_provider_error(exc, f"ollama chat ({model})") from exc
