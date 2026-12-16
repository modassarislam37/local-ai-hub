"""Provider adapter tests against HTTP-level fakes of each runtime's API."""
from __future__ import annotations

import json

import httpx
import pytest

from hub.providers import http as provider_http
from hub.providers.base import ChatMessage, ChatOptions, ProviderError
from hub.providers.discovery import normalize_url
from hub.providers.ollama import OllamaProvider
from hub.providers.openai_compat import OpenAICompatProvider
from tests.conftest import fake_ollama_transport


@pytest.fixture(autouse=True)
def _reset():
    yield
    provider_http.transport_override = None


async def test_ollama_adapter_roundtrip():
    provider_http.transport_override = fake_ollama_transport(reply="a b c")
    p = OllamaProvider("http://127.0.0.1:11434")
    assert (await p.health()).ok
    models = await p.list_models()
    assert models[0].name == "llama3.2:latest" and models[0].parameter_size == "3.2B"
    assert (await p.model_details("llama3.2:latest")).context_length == 131072
    res = await p.chat("llama3.2:latest", [ChatMessage("user", "hi")], ChatOptions())
    assert res.content == "a b c" and res.completion_tokens == 4
    chunks = [c async for c in p.stream_chat("llama3.2:latest", [ChatMessage("user", "hi")], ChatOptions())]
    assert "".join(chunks) == "a b c" and len(chunks) == 3


async def test_ollama_errors_are_provider_errors():
    provider_http.transport_override = fake_ollama_transport()
    p = OllamaProvider("http://127.0.0.1:11434")
    with pytest.raises(ProviderError, match="not found"):
        await p.chat("missing", [ChatMessage("user", "x")], ChatOptions())
    with pytest.raises(ProviderError):
        [c async for c in p.stream_chat("missing", [ChatMessage("user", "x")], ChatOptions())]


async def test_unreachable_runtime_is_graceful():
    provider_http.transport_override = None
    p = OllamaProvider("http://127.0.0.1:59998", connect_timeout=0.5)
    h = await p.health()
    assert not h.ok and "cannot connect" in h.error
    with pytest.raises(ProviderError) as ei:
        await p.chat("m", [ChatMessage("user", "x")], ChatOptions())
    assert ei.value.retryable


async def test_openai_compat_adapter():
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.path.startswith("/v1/")
        if req.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "qwen2.5-7b-instruct", "owned_by": "lmstudio"}]})
        body = json.loads(req.content)
        if body["stream"]:
            sse = "".join(f"data: {json.dumps({'choices': [{'delta': {'content': w}}]})}\n\n"
                          for w in ["Hel", "lo"]) + "data: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode())
        return httpx.Response(200, json={"choices": [{"message": {"content": "Hello"}}],
                                         "usage": {"prompt_tokens": 3, "completion_tokens": 1}})
    provider_http.transport_override = httpx.MockTransport(handler)
    p = OpenAICompatProvider("http://127.0.0.1:1234")
    assert (await p.health()).ok
    assert (await p.list_models())[0].name == "qwen2.5-7b-instruct"
    assert (await p.chat("m", [ChatMessage("user", "hi")], ChatOptions())).content == "Hello"
    assert [c async for c in p.stream_chat("m", [ChatMessage("user", "hi")], ChatOptions())] == ["Hel", "lo"]


@pytest.mark.parametrize("raw,expected", [
    ("127.0.0.1:11434", "http://127.0.0.1:11434"),
    ("0.0.0.0", "http://127.0.0.1:11434"),
    ("http://localhost:9999/", "http://localhost:9999"),
])
def test_normalize_ollama_host(raw, expected):
    assert normalize_url(raw, 11434) == expected


def test_manual_provider_and_router(client):
    provider_http.transport_override = fake_ollama_transport(models=("mistral:7b",))
    r = client.post("/api/providers", json={"name": "Remote box", "kind": "ollama",
                                            "base_url": "http://127.0.0.1:22222"})
    assert r.status_code == 201 and r.json()["status"] == "online"
    assert any(m["name"] == "mistral:7b" for m in client.get("/api/models").json())
    t = client.post(f"/api/providers/{r.json()['id']}/test", params={"model": "mistral:7b"}).json()
    assert t["ok"] and t["generation"]["ok"]
    # Selecting a model that does not exist fails cleanly
    conv = client.post("/api/conversations", json={"model_name": "nope"}).json()
    resp = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hi"})
    assert resp.status_code == 409


async def test_ollama_think_only_sent_to_thinking_models():
    sent = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/api/show":
            name = json.loads(req.content)["model"]
            caps = ["completion", "thinking"] if name == "qwen3:8b" else ["completion"]
            return httpx.Response(200, json={"model_info": {}, "capabilities": caps})
        sent.append(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": "ok"}, "done": True})

    provider_http.transport_override = httpx.MockTransport(handler)
    p = OllamaProvider("http://127.0.0.1:11434")
    OllamaProvider._caps.clear()
    await p.chat("qwen3:8b", [ChatMessage("user", "x")], ChatOptions(think=False))
    await p.chat("llama3.2", [ChatMessage("user", "x")], ChatOptions(think=False))
    await p.chat("qwen3:8b", [ChatMessage("user", "x")], ChatOptions())
    assert sent[0]["think"] is False and "think" not in sent[1] and "think" not in sent[2]
