"""Dashboard command center: slash parsing, plain-English planning, execution through the real routes."""
from __future__ import annotations

import json

from hub.commands.service import parse_slash
from hub.providers import test_provider

PW = "correct horse battery"


def _plan(client, text):
    r = client.post("/api/commands/plan", json={"text": text})
    assert r.status_code == 200, r.text
    return r.json()


def _run(client, command, **args):
    r = client.post("/api/commands/run", json={"command": command, "args": args})
    assert r.status_code == 200, r.text
    return r.json()


def test_slash_parsing():
    p = parse_slash("/connect General Assistant")[0]
    assert (p.command, p.args, p.mutating) == ("api.connect_agent", {"agent": "General Assistant"}, True)
    assert parse_slash("/revoke shop bot")[0].dangerous
    assert parse_slash("/merge a, b")[0].args == {"apis": ["a", "b"]}
    assert parse_slash("/task Local Mind: summarise my notes")[0].args == {"agent": "Local Mind",
                                                                          "objective": "summarise my notes"}
    assert parse_slash("/agent Local Mind model qwen3:8b")[0].args == {"agent": "Local Mind", "model": "qwen3:8b"}
    assert parse_slash("/mind-on shop")[0].args == {"api": "shop", "use_mind": True}
    assert parse_slash("/nope")[0].error and parse_slash("hello") is None
    p = parse_slash("/connect-cloud anthropic")[0]
    assert p.secret_fields == ("api_key",) and "api_key" not in p.args and p.error is None


def test_full_api_lifecycle_from_commands(client):
    assert "api.connect_agent" in {c["command"] for c in _run(client, "help")["data"]}
    r = _run(client, "agent.create", name="Shop Bot", role="a friendly shop assistant",
             instructions="Answer questions about the shop.", create_api=True)
    assert r["ok"] and r["key"].startswith("lah_") and r["api"]["agent"] == "Shop Bot"
    key = r["key"]
    test_provider.queue_responses("We open at 9.")
    v = client.post("/v1/respond", headers={"Authorization": f"Bearer {key}"}, json={"input": "When do you open?"})
    assert v.json()["output"] == "We open at 9."

    r = _run(client, "api.connect_agent", agent="shop")  # fuzzy name match
    assert r["ok"] and r["api"]["name"] == "Shop Bot API 2"
    apis = _run(client, "apis.list")["data"]
    assert {a["name"] for a in apis} == {"Shop Bot API", "Shop Bot API 2"}

    assert "several" in _run(client, "api.disable", api="Shop Bot")["message"]  # ambiguous: refused
    assert _run(client, "api.disable", api="Shop Bot API 2")["ok"]
    assert _run(client, "api.update", api="Shop Bot API", use_mind=True)["api"]["use_mind"] is True
    assert "sessions" in _run(client, "api.data", api="Shop Bot API")["data"]
    assert _run(client, "mind.merge", apis=["all"])["ok"]
    assert _run(client, "api.revoke", api="Shop Bot API")["ok"]
    assert client.post("/v1/respond", headers={"Authorization": f"Bearer {key}"},
                       json={"input": "hi"}).status_code == 401
    assert _run(client, "agent.update", agent="Shop Bot", enabled=False)["ok"]
    # made-up model names are refused instead of producing a broken agent
    r = _run(client, "agent.create", name="Ghost", model="text-davinci-003")
    assert not r["ok"] and "no model matches" in r["message"]
    assert "Ghost" not in [a["name"] for a in client.get("/api/agents").json()]
    assert _run(client, "agent.update", agent="Shop Bot", model="scripted-test-model")["ok"]
    bad = client.post("/api/commands/run", json={"command": "api.update", "args": {"api": "x", "bogus": 1}})
    assert bad.status_code == 422
    assert any(l["action"] == "command" for l in client.get("/api/logs?category=system").json())


def test_plain_english_plan_uses_local_model(client):
    test_provider.queue_responses(json.dumps({"reply": "Creating an API for General Assistant.",
                                              "actions": [{"command": "api.connect_agent",
                                                           "args": {"agent": "General Assistant"}},
                                                          {"command": "made.up", "args": {}}]}))
    p = _plan(client, "give my general assistant an api please")
    assert p["reply"].startswith("Creating")
    assert p["actions"][0]["command"] == "api.connect_agent" and p["actions"][0]["error"] is None
    assert p["actions"][1]["error"] == "unknown command"
    system = test_provider.calls[-1][0].content
    assert "api.connect_agent" in system and "General Assistant" in system
    # the plan only proposes; nothing was created yet
    assert client.get("/api/api-keys").json() == []


def test_commands_respect_accounts_and_hide_secrets(client):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    client.post("/api/auth/users", json={"username": "mate", "password": PW})
    _run(client, "api.connect_agent", agent="General Assistant")
    client.post("/api/auth/logout")
    assert client.post("/api/commands/run", json={"command": "apis.list", "args": {}}).status_code == 401
    client.post("/api/auth/login", json={"username": "mate", "password": PW})
    r = _run(client, "api.disable", api="General Assistant API")
    assert not r["ok"] and "no API matches" in r["message"]  # owner's API is invisible to mate

    import httpx
    from hub.providers import http as provider_http
    seen = []
    provider_http.transport_override = httpx.MockTransport(
        lambda req: seen.append(req.headers.get("x-api-key")) or httpx.Response(200, json={"data": []}))
    r = _run(client, "provider.connect_cloud", preset="anthropic", api_key="sk-ant-secret-value")
    assert r["ok"], r
    assert "sk-ant-secret-value" in seen  # key reached the provider (mocked), and the keychain stub
    logs = json.dumps(client.get("/api/logs?category=system").json())
    assert "sk-ant-secret-value" not in logs
