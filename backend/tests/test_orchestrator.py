"""Cloud providers, keychain secrets, orchestrator routes and the Anthropic-format gateway."""
from __future__ import annotations

import json

import httpx
import pytest

from hub.core import secrets
from hub.providers import http as provider_http
from hub.providers import test_provider
from hub.providers.anthropic import AnthropicProvider, to_anthropic
from hub.providers.base import ChatMessage, ChatOptions
from hub.providers.presets import is_cloud_url
from tests.conftest import act, approve_dir, fake_ollama_transport, finish, plan, wait_task, wait_until

seen_auth: list[dict] = []


def cloud_transport() -> httpx.MockTransport:
    """Fakes for api.openai.com, api.anthropic.com and a local Ollama, routed by host."""
    ollama = fake_ollama_transport(models=("llama3.2:latest",), reply="local answer")

    def handler(req: httpx.Request) -> httpx.Response:
        host = req.url.host
        if host == "api.openai.com":
            seen_auth.append({"host": host, "auth": req.headers.get("authorization")})
            if req.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}, {"id": "text-embedding-3-small"},
                                                          {"id": "whisper-1"}]})
            body = json.loads(req.content)
            if body.get("stream"):
                sse = f"data: {json.dumps({'choices': [{'delta': {'content': 'cloud answer'}}]})}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, content=sse.encode())
            return httpx.Response(200, json={"choices": [{"message": {"content": "cloud answer"}}],
                                             "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
        if host == "api.anthropic.com":
            seen_auth.append({"host": host, "auth": req.headers.get("x-api-key"),
                              "version": req.headers.get("anthropic-version")})
            if req.url.path == "/v1/models":
                return httpx.Response(200, json={"data": [{"id": "claude-sonnet-4-5", "display_name": "Claude Sonnet 4.5"}]})
            body = json.loads(req.content)
            seen_auth[-1]["body"] = body
            if body.get("stream"):
                evs = [{"type": "message_start"}, {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi "}},
                       {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "from Claude"}},
                       {"type": "message_stop"}]
                return httpx.Response(200, content="".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in evs).encode())
            return httpx.Response(200, json={"content": [{"type": "text", "text": "Hi from Claude"}],
                                             "usage": {"input_tokens": 9, "output_tokens": 3}})
        return ollama.handle_request(req)
    return httpx.MockTransport(handler)


@pytest.fixture
def cloud(client):
    seen_auth.clear()
    provider_http.transport_override = cloud_transport()
    yield client


def _add(client, **kw) -> dict:
    r = client.post("/api/providers", json=kw)
    assert r.status_code == 201, r.text
    return r.json()


def _key(client, **kw) -> str:
    return client.post("/api/api-keys", json={"name": "app", **kw}).json()["key"]


# ------------------------------------------------------------------ unit
@pytest.mark.parametrize("url,kind,cloud", [
    ("https://api.openai.com/v1", "openai_compat", True), ("http://127.0.0.1:1234/v1", "openai_compat", False),
    ("http://localhost:8080", "openai_compat", False), ("http://192.168.1.20:11434", "ollama", False),
    ("https://api.anthropic.com", "anthropic", True), ("http://my-box.local:1234", "openai_compat", False),
])
def test_is_cloud_url(url, kind, cloud):
    assert is_cloud_url(url, kind) is cloud


def test_to_anthropic_format():
    system, msgs = to_anthropic([ChatMessage("system", "be nice"), ChatMessage("assistant", "hey"),
                                 ChatMessage("user", "a"), ChatMessage("user", "b")])
    assert system == "be nice"
    assert msgs == [{"role": "user", "content": "(continue)"}, {"role": "assistant", "content": "hey"},
                    {"role": "user", "content": "a\n\nb"}]


async def test_anthropic_adapter():
    seen_auth.clear()
    provider_http.transport_override = cloud_transport()
    p = AnthropicProvider("https://api.anthropic.com", api_key="sk-ant-test")
    assert (await p.health()).ok
    assert (await p.list_models())[0].name == "claude-sonnet-4-5"
    res = await p.chat("claude-sonnet-4-5", [ChatMessage("system", "S"), ChatMessage("user", "hi")], ChatOptions())
    assert res.content == "Hi from Claude" and res.prompt_tokens == 9
    assert seen_auth[-1]["auth"] == "sk-ant-test" and seen_auth[-1]["version"] == "2023-06-01"
    assert seen_auth[-1]["body"]["system"] == "S" and seen_auth[-1]["body"]["max_tokens"] == 4096
    chunks = [c async for c in p.stream_chat("claude-sonnet-4-5", [ChatMessage("user", "hi")], ChatOptions())]
    assert "".join(chunks) == "Hi from Claude"
    provider_http.transport_override = None


# ------------------------------------------------------------------ cloud providers + keychain
def test_cloud_provider_key_goes_to_keychain_not_db(cloud):
    assert any(p["id"] == "anthropic" for p in cloud.get("/api/providers/presets").json())
    p = _add(cloud, name="OpenAI", kind="openai_compat", base_url="https://api.openai.com/v1", api_key="sk-secret-123")
    assert p["is_cloud"] and p["has_secret"] and p["status"] == "online"
    assert "sk-secret" not in json.dumps(cloud.get("/api/providers").json())
    assert secrets.get_secret(secrets.provider_secret_name(p["id"])) == "sk-secret-123"
    assert seen_auth[-1]["auth"] == "Bearer sk-secret-123"
    names = [m["name"] for m in cloud.get("/api/models").json() if m["provider_id"] == p["id"]]
    assert names == ["gpt-4o-mini"]  # embeddings/audio models filtered out
    from hub.database.models import Provider
    from hub.database.session import session_scope
    with session_scope() as db:
        assert "sk-secret" not in json.dumps({c.name: str(getattr(db.get(Provider, p["id"]), c.name))
                                              for c in Provider.__table__.columns})
    cloud.delete(f"/api/providers/{p['id']}")
    assert secrets.get_secret(secrets.provider_secret_name(p["id"])) is None


def test_claude_provider_and_chat(cloud):
    p = _add(cloud, name="Claude", kind="anthropic", base_url="https://api.anthropic.com", api_key="sk-ant-x")
    assert p["status"] == "online" and p["is_cloud"]
    conv = cloud.post("/api/conversations", json={"model_name": "claude-sonnet-4-5"}).json()
    r = cloud.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hello"})
    assert "Hi from Claude" in r.text


# ------------------------------------------------------------------ orchestrator routes
def test_route_falls_back_to_next_target(cloud):
    _add(cloud, name="Box", kind="ollama", base_url="http://127.0.0.1:11434")
    test_pid = next(p["id"] for p in cloud.get("/api/providers").json() if p["kind"] == "test")
    box = next(p["id"] for p in cloud.get("/api/providers").json() if p["name"] == "Box")
    test_provider.queue_responses("answer from backup")
    r = cloud.post("/api/routes", json={"name": "smart", "targets": [
        {"provider_id": box, "model": "missing-model"}, {"provider_id": test_pid, "model": "scripted-test-model"}]})
    assert r.status_code == 201, r.text
    t = cloud.post(f"/api/routes/{r.json()['id']}/test", json={"prompt": "hi"}).json()
    assert t["ok"] and t["reply"] == "answer from backup"
    assert t["served_by"] == {"provider": "Test Provider", "model": "scripted-test-model", "route": "smart",
                              "fallback_index": 1}
    logs = cloud.get("/api/logs", params={"category": "model"}).json()
    assert any(l["action"] == "request_failed" for l in logs)


def test_route_round_robin_and_gateway(cloud):
    _add(cloud, name="Box", kind="ollama", base_url="http://127.0.0.1:11434")
    wait_until(lambda: any(m["name"] == "llama3.2:latest" for m in cloud.get("/api/models").json()))
    cloud.post("/api/routes", json={"name": "balanced", "strategy": "round_robin", "targets": [
        {"model": "llama3.2:latest"}, {"model": "scripted-test-model"}]})
    key = _key(cloud)
    assert "balanced" in [m["id"] for m in cloud.get("/v1/models", headers={"Authorization": f"Bearer {key}"}).json()["data"]]
    test_provider.queue_responses("test answer", "test answer")
    fps = []
    for _ in range(4):
        r = cloud.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                       json={"model": "balanced", "messages": [{"role": "user", "content": "x"}]}).json()
        fps.append(r["system_fingerprint"])
    assert len(set(fps)) == 2 and fps[0] == fps[2] and fps[1] == fps[3]


def test_route_name_cannot_shadow_real_model(client):
    r = client.post("/api/routes", json={"name": "scripted-test-model", "targets": [{"model": "x"}]})
    assert r.status_code == 422


def test_route_with_no_usable_targets(client):
    rid = client.post("/api/routes", json={"name": "ghost", "targets": [{"model": "nope"}]}).json()["id"]
    t = client.post(f"/api/routes/{rid}/test", json={}).json()
    assert not t["ok"] and "no usable targets" in t["error"]


# ------------------------------------------------------------------ cloud governance
def test_cloud_blocked_in_tasks_by_default(cloud, env):
    _add(cloud, name="OpenAI", kind="openai_compat", base_url="https://api.openai.com/v1", api_key="sk-x")
    approve_dir(cloud, env["files"])
    t = cloud.post("/api/tasks", json={"objective": "read notes", "model_name": "gpt-4o-mini", "agent_id": 1}).json()
    done = wait_task(cloud, t["id"], ("failed", "completed", "interrupted"))
    assert done["status"] == "failed" and "cloud models are blocked" in done["error"]
    # Opt in -> runs on the cloud model
    cloud.patch("/api/settings", json={"values": {"cloud_models_in_tasks": True}})
    t2 = cloud.post("/api/tasks", json={"objective": "say hi", "model_name": "gpt-4o-mini", "agent_id": 1}).json()
    done2 = wait_task(cloud, t2["id"], ("failed", "completed", "interrupted"))
    assert done2["model_name"] == "gpt-4o-mini"


def test_route_skips_cloud_targets_for_tasks(cloud, env):
    _add(cloud, name="OpenAI", kind="openai_compat", base_url="https://api.openai.com/v1", api_key="sk-x")
    cloud.post("/api/routes", json={"name": "best", "targets": [{"model": "gpt-4o-mini"}, {"model": "scripted-test-model"}]})
    approve_dir(cloud, env["files"])
    test_provider.queue_responses(plan("read"), act("list_directory", path=str(env["files"])), finish("done"))
    a = cloud.post("/api/agents", json={"name": "Lister", "tools": ["list_directory"], "autonomy_mode": "controlled"}).json()
    t = cloud.post("/api/tasks", json={"objective": "list files", "model_name": "best", "agent_id": a["id"]}).json()
    done = wait_task(cloud, t["id"], ("failed", "completed"))
    assert done["status"] == "completed" and done["model_name"] == "best"
    assert not any(x["host"] == "api.openai.com" and "body" in x for x in seen_auth)
    logs = cloud.get("/api/logs", params={"task_id": t["id"], "category": "model"}).json()
    assert all("scripted-test-model" in l["message"] for l in logs)


def test_api_key_needs_cloud_opt_in(cloud):
    _add(cloud, name="OpenAI", kind="openai_compat", base_url="https://api.openai.com/v1", api_key="sk-x")
    local_key, cloud_key = _key(cloud), _key(cloud, allow_cloud=True)
    h = lambda k: {"Authorization": f"Bearer {k}"}  # noqa: E731
    assert "gpt-4o-mini" not in [m["id"] for m in cloud.get("/v1/models", headers=h(local_key)).json()["data"]]
    body = {"model": "gpt-4o-mini", "messages": [{"role": "user", "content": "x"}]}
    r = cloud.post("/v1/chat/completions", headers=h(local_key), json=body)
    assert r.status_code == 404 and "Allow cloud" in r.json()["error"]["message"]
    r = cloud.post("/v1/chat/completions", headers=h(cloud_key), json=body)
    assert r.json()["choices"][0]["message"]["content"] == "cloud answer"


# ------------------------------------------------------------------ Anthropic-format gateway
def test_anthropic_messages_endpoint(client):
    key = _key(client)
    h = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    test_provider.queue_responses("plain reply")
    r = client.post("/v1/messages", headers=h, json={
        "model": "scripted-test-model", "max_tokens": 100, "system": "You are terse.",
        "messages": [{"role": "user", "content": [{"type": "text", "text": "hello"}]}]})
    body = r.json()
    assert body["type"] == "message" and body["content"] == [{"type": "text", "text": "plain reply"}]
    assert body["stop_reason"] == "end_turn" and "input_tokens" in body["usage"]
    assert test_provider.calls[-1][0].content == "You are terse."

    test_provider.queue_responses("streamed reply")
    r = client.post("/v1/messages", headers=h, json={"model": "scripted-test-model", "max_tokens": 50,
                                                      "stream": True, "messages": [{"role": "user", "content": "hi"}]})
    events = [json.loads(l[6:]) for l in r.text.splitlines() if l.startswith("data: ")]
    assert [e["type"] for e in events][0] == "message_start" and events[-1]["type"] == "message_stop"
    assert "".join(e["delta"]["text"] for e in events if e["type"] == "content_block_delta") == "streamed reply"

    err = client.post("/v1/messages", headers=h, json={"model": "nope", "max_tokens": 5,
                                                        "messages": [{"role": "user", "content": "x"}]})
    assert err.status_code == 404 and err.json()["type"] == "error"
    assert client.post("/v1/messages", json={"model": "x", "max_tokens": 5, "messages": [
        {"role": "user", "content": "x"}]}).json()["type"] == "error"
