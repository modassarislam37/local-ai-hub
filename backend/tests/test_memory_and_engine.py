from __future__ import annotations

import pytest

from hub.memory.service import fts_query
from hub.orchestration.engine import parse_json_object
from hub.providers import test_provider


def test_memory_crud_and_search(client):
    agent_id = client.get("/api/agents").json()[0]["id"]
    a = client.post("/api/memory", json={"kind": "knowledge", "title": "Falcon",
                                         "content": "Project Falcon budget is 42 units", "importance": 3}).json()
    client.post("/api/memory", json={"kind": "agent", "content": "Agent-private note about falcons",
                                     "agent_id": agent_id})
    client.post("/api/memory", json={"kind": "knowledge", "content": "Unrelated gardening tips"})
    hits = client.get("/api/memory", params={"q": "falcon budget"}).json()
    assert hits[0]["id"] == a["id"] and all("gardening" not in h["content"] for h in hits)
    assert client.get("/api/memory/stats").json() == {"knowledge": 2, "agent": 1}
    assert client.delete(f"/api/memory/{a['id']}").status_code == 204
    assert all(h["id"] != a["id"] for h in client.get("/api/memory", params={"q": "falcon"}).json())


def test_memory_injected_into_chat_context(client):
    client.post("/api/memory", json={"kind": "preference", "content": "Always answer in British English"})
    client.post("/api/memory", json={"kind": "knowledge", "content": "The wifi password hint is 'blue heron'"})
    conv = client.post("/api/conversations", json={}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "what is the wifi hint?"})
    system = test_provider.calls[-1][0].content
    assert "British English" in system and "blue heron" in system


def test_agent_memory_is_scoped(client):
    a1 = client.post("/api/agents", json={"name": "A1"}).json()
    a2 = client.post("/api/agents", json={"name": "A2"}).json()
    client.post("/api/memory", json={"kind": "agent", "content": "zebra secret for a1", "agent_id": a1["id"]})
    conv = client.post("/api/conversations", json={"agent_id": a2["id"]}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "zebra"})
    assert "zebra secret" not in test_provider.calls[-1][0].content


def test_remember_message(client):
    conv = client.post("/api/conversations", json={}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "my cat is named Pixel"})
    msg = client.get(f"/api/conversations/{conv['id']}").json()["messages"][0]
    r = client.post(f"/api/conversations/{conv['id']}/messages/{msg['id']}/remember")
    assert r.status_code == 201
    assert client.get("/api/memory", params={"q": "Pixel"}).json()[0]["kind"] == "conversation"


@pytest.mark.parametrize("text", ['{"a": 1}', '```json\n{"a": 1}\n```', 'Sure! {"a": 1} hope that helps',
                                  'x {bad} {"a": 1}'])
def test_parse_json_object(text):
    assert parse_json_object(text) == {"a": 1}


def test_parse_json_object_rejects_garbage():
    with pytest.raises(ValueError):
        parse_json_object("no json here")


def test_fts_query_is_injection_safe():
    assert fts_query('NEAR(x y) OR "a" * -b') == '"near"'  # operators become inert quoted terms
    q = fts_query('title:hack" OR 1=1 --')
    assert all(part.startswith('"') and part.endswith('"') for part in q.split(" OR "))
    assert fts_query("the a an") is None


def test_settings_validation(client):
    assert client.patch("/api/settings", json={"values": {"autonomy_mode": "yolo"}}).status_code == 422
    assert client.patch("/api/settings", json={"values": {"nope": 1}}).status_code == 422
    r = client.patch("/api/settings", json={"values": {"autonomy_mode": "controlled"}})
    assert r.json()["values"]["autonomy_mode"] == "controlled"
    t = client.post("/api/tasks", json={"objective": "check mode"}).json()
    assert t["autonomy_mode"] == "controlled"
