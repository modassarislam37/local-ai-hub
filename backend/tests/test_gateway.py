"""OpenAI-compatible gateway (/v1) and API key management."""
from __future__ import annotations

import json

from hub.providers import http as provider_http
from hub.providers import test_provider
from tests.conftest import fake_ollama_transport, running_app, wait_until


def _key(client, **kw) -> str:
    r = client.post("/api/api-keys", json={"name": "my app", **kw})
    assert r.status_code == 201, r.text
    return r.json()["key"]


def _h(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def test_key_is_shown_once_and_stored_hashed(client):
    key = _key(client)
    assert key.startswith("lah_") and len(key) > 40
    listed = client.get("/api/api-keys").json()
    assert "key" not in listed[0] and listed[0]["prefix"] == key[:12]
    from hub.database.models import ApiKey
    from hub.database.session import session_scope
    with session_scope() as db:
        assert db.query(ApiKey).one().key_hash != key


def test_auth_required_and_revocation(client):
    assert client.get("/v1/models").status_code == 401
    assert client.get("/v1/models", headers=_h("lah_wrong")).json()["error"]["code"] == "invalid_api_key"
    key = _key(client)
    assert client.get("/v1/models", headers=_h(key)).status_code == 200
    assert client.get("/v1/models", headers={"x-api-key": key}).status_code == 200
    kid = client.get("/api/api-keys").json()[0]["id"]
    client.patch(f"/api/api-keys/{kid}", json={"enabled": False})
    assert client.get("/v1/models", headers=_h(key)).status_code == 401
    client.patch(f"/api/api-keys/{kid}", json={"enabled": True})
    client.delete(f"/api/api-keys/{kid}")
    assert client.get("/v1/models", headers=_h(key)).status_code == 401
    assert any(l["action"] == "api_auth_failed" for l in client.get("/api/logs?category=security").json())


def test_models_list_includes_models_and_agents(client):
    key = _key(client)
    data = client.get("/v1/models", headers=_h(key)).json()
    ids = [m["id"] for m in data["data"]]
    assert data["object"] == "list" and "scripted-test-model" in ids and "agent:General Assistant" in ids


def test_chat_completion_non_stream(client):
    key = _key(client)
    test_provider.queue_responses("Hello from the hub")
    r = client.post("/v1/chat/completions", headers=_h(key), json={
        "model": "scripted-test-model", "messages": [{"role": "user", "content": "hi"}],
        "temperature": 0.1, "top_p": 0.9, "user": "ignored-extra-field"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["object"] == "chat.completion"
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "Hello from the hub"}
    assert body["choices"][0]["finish_reason"] == "stop" and "usage" in body
    assert client.get("/api/api-keys").json()[0]["request_count"] == 1


def test_chat_completion_stream_openai_format(client):
    key = _key(client)
    test_provider.queue_responses("streamed answer text")
    r = client.post("/v1/chat/completions", headers=_h(key), json={
        "model": "scripted-test-model", "stream": True,
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hi"}]}]})
    lines = [l[6:] for l in r.text.splitlines() if l.startswith("data: ")]
    assert lines[-1] == "[DONE]"
    chunks = [json.loads(l) for l in lines[:-1]]
    assert all(c["object"] == "chat.completion.chunk" for c in chunks)
    assert chunks[0]["choices"][0]["delta"]["role"] == "assistant"
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in chunks) == "streamed answer text"
    assert chunks[-1]["choices"][0]["finish_reason"] == "stop"


def test_agent_model_uses_agent_instructions_and_memory(client):
    key = _key(client)
    a = client.post("/api/agents", json={"name": "Pirate", "system_prompt": "Always talk like a pirate.",
                                         "model_name": "scripted-test-model"}).json()
    client.post("/api/memory", json={"kind": "agent", "content": "The treasure is buried at Skull Island",
                                     "agent_id": a["id"]})
    r = client.post("/v1/chat/completions", headers=_h(key), json={
        "model": "agent:Pirate", "messages": [{"role": "user", "content": "where is the treasure?"}]})
    assert r.status_code == 200
    system = test_provider.calls[-1][0].content
    assert "talk like a pirate" in system and "Skull Island" in system


def test_key_model_restrictions(client):
    key = _key(client, allowed_models=["some-other-model"], allow_agents=False)
    ids = [m["id"] for m in client.get("/v1/models", headers=_h(key)).json()["data"]]
    assert ids == []
    for model in ("scripted-test-model", "agent:General Assistant"):
        r = client.post("/v1/chat/completions", headers=_h(key),
                        json={"model": model, "messages": [{"role": "user", "content": "x"}]})
        assert r.status_code == 403 and r.json()["error"]["code"] == "model_not_allowed"


def test_errors_are_openai_shaped(client):
    key = _key(client)
    r = client.post("/v1/chat/completions", headers=_h(key),
                    json={"model": "nope", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 404 and r.json()["error"]["code"] == "model_not_found"
    r = client.post("/v1/chat/completions", headers=_h(key), json={
        "model": "scripted-test-model", "messages": [{"role": "user", "content": [{"type": "image_url"}]}]})
    assert r.status_code == 400 and r.json()["error"]["code"] == "unsupported_content"


def test_rate_limit(client):
    key = _key(client, rate_limit_per_minute=2)
    codes = [client.get("/v1/models", headers=_h(key)).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


def test_gateway_can_be_disabled(client):
    key = _key(client)
    client.patch("/api/settings", json={"values": {"api_gateway_enabled": False}})
    assert client.get("/v1/models", headers=_h(key)).status_code == 503


def test_gateway_works_from_any_origin_with_key(client):
    # Bearer keys are not ambient credentials, so the CSRF origin guard does not apply to /v1.
    key = _key(client)
    test_provider.queue_responses("ok")
    r = client.post("/v1/chat/completions", headers={**_h(key), "origin": "http://localhost:5173"},
                    json={"model": "scripted-test-model", "messages": [{"role": "user", "content": "x"}]})
    assert r.status_code == 200
    # ...but key management stays protected
    assert client.post("/api/api-keys", json={"name": "x"},
                       headers={"origin": "https://evil.example.com"}).status_code == 403


def test_gateway_proxies_to_ollama(env, monkeypatch):
    monkeypatch.setenv("HUB_OLLAMA_URL", "http://127.0.0.1:11434")
    provider_http.transport_override = fake_ollama_transport(reply="Bonjour")
    with running_app() as client:
        wait_until(lambda: any(m["name"] == "llama3.2:latest" for m in client.get("/api/models").json()))
        key = _key(client)
        r = client.post("/v1/chat/completions", headers=_h(key), json={
            "model": "llama3.2:latest", "messages": [{"role": "user", "content": "hi"}]})
        assert r.json()["choices"][0]["message"]["content"] == "Bonjour"
        assert r.json()["usage"]["completion_tokens"] == 4
