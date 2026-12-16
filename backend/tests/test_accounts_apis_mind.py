"""Accounts/login, agent APIs with isolated data, the Local Mind, skills and Hermes-style tools."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from hub.providers import test_provider
from tests.conftest import running_app, wait_until

PW = "correct horse battery"


def _h(key: str) -> dict:
    return {"Authorization": f"Bearer {key}"}


def _agent_id(client, name="General Assistant") -> int:
    return next(a["id"] for a in client.get("/api/agents").json() if a["name"] == name)


def _connect(client, agent_name="General Assistant", **kw) -> dict:
    r = client.post(f"/api/api-keys/connect-agent/{_agent_id(client, agent_name)}", json=kw)
    assert r.status_code == 201, r.text
    return r.json()


# =========================================================================== accounts & login
def test_setup_then_login_required(client):
    st = client.get("/api/auth/status").json()
    assert st["setup_required"] and not st["authenticated"]
    assert client.get("/api/agents").status_code == 200  # setup mode: open, as before

    r = client.post("/api/auth/setup", json={"username": "nafiz", "password": "short"})
    assert r.status_code == 422
    r = client.post("/api/auth/setup", json={"username": "nafiz", "password": PW})
    assert r.status_code == 201 and r.json()["user"]["is_admin"]
    assert client.get("/api/agents").status_code == 200  # cookie set by setup
    assert client.post("/api/auth/setup", json={"username": "x2", "password": PW}).status_code == 409

    client.post("/api/auth/logout")
    assert client.get("/api/agents").status_code == 401
    assert client.get("/api/health").status_code == 200  # health stays public
    assert client.get("/api/auth/status").json() == {"setup_required": False, "authenticated": False,
                                                     "user": None}
    assert client.post("/api/auth/login", json={"username": "nafiz", "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "NAFIZ", "password": PW}).status_code == 200
    assert client.get("/api/agents").status_code == 200


def test_login_throttle_and_websocket_guard(client):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    client.post("/api/auth/logout")
    for _ in range(5):
        client.post("/api/auth/login", json={"username": "owner", "password": "nope-nope"})
    r = client.post("/api/auth/login", json={"username": "owner", "password": PW})
    assert r.status_code == 401 and "Too many" in r.json()["detail"]
    from hub.auth.service import throttle
    throttle.reset("owner")
    with pytest.raises(Exception):
        with client.websocket_connect("/ws") as ws:
            ws.receive_json()
    client.post("/api/auth/login", json={"username": "owner", "password": PW})
    from hub.core.events import bus
    with client.websocket_connect("/ws") as ws:  # accepted with a session cookie
        wait_until(lambda: bus._subscribers)  # noqa: SLF001
        bus.publish("test.ping", {"ok": True})
        assert ws.receive_json()["type"] == "test.ping"


def test_password_is_hashed():
    from hub.auth.service import hash_password, verify_password
    h = hash_password(PW)
    assert PW not in h and h.startswith("scrypt$")
    assert verify_password(PW, h) and not verify_password("other", h)


def test_each_account_sees_only_its_own_apis(client):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    assert client.post("/api/auth/users", json={"username": "teammate", "password": PW}).status_code == 201
    owner_api = client.post("/api/api-keys", json={"name": "owner api"}).json()

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "teammate", "password": PW})
    mine = client.post("/api/api-keys", json={"name": "teammate api"}).json()
    names = [k["name"] for k in client.get("/api/api-keys").json()]
    assert names == ["teammate api"]
    assert client.patch(f"/api/api-keys/{owner_api['id']}", json={"enabled": False}).status_code == 404
    assert client.get(f"/api/api-keys/{owner_api['id']}/memory").status_code == 404
    assert client.get("/api/auth/users").status_code == 403  # not an admin

    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "owner", "password": PW})
    assert {k["name"] for k in client.get("/api/api-keys").json()} == {"owner api", "teammate api"}
    assert mine["owner_user_id"] != owner_api["owner_user_id"]


# =========================================================================== agent APIs
def test_connect_agent_creates_working_api(client):
    api = _connect(client)
    assert api["key"].startswith("lah_") and api["agent_name"] == "General Assistant"
    models = client.get("/v1/models", headers=_h(api["key"])).json()["data"]
    assert [m["id"] for m in models] == ["agent:General Assistant"]

    test_provider.queue_responses("hello from the agent")
    r = client.post("/v1/chat/completions", headers=_h(api["key"]),
                    json={"model": "whatever-the-client-sends", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200, r.text
    assert r.json()["choices"][0]["message"]["content"] == "hello from the agent"
    assert test_provider.calls[-1][0].content.startswith("You are General Assistant")

    test_provider.queue_responses("simple reply")
    r = client.post("/v1/respond", headers=_h(api["key"]), json={"input": "ping"})
    assert r.status_code == 200 and r.json()["output"] == "simple reply"

    # second API for the same agent gets a distinct name; one account, many APIs
    api2 = _connect(client)
    assert api2["name"] == "General Assistant API 2" and api2["id"] != api["id"]


def test_sessions_remember_history_per_api(client):
    api = _connect(client)
    test_provider.queue_responses("Nice to meet you, Sam.")
    client.post("/v1/respond", headers=_h(api["key"]), json={"input": "My name is Sam", "session_id": "s1"})
    test_provider.queue_responses("You are Sam.")
    r = client.post("/v1/respond", headers=_h(api["key"]), json={"input": "Who am I?", "session_id": "s1"})
    assert r.json()["session_id"] == "s1"
    sent = [m.content for m in test_provider.calls[-1]]
    assert "My name is Sam" in sent and "Nice to meet you, Sam." in sent

    # a different session of the same API starts fresh
    client.post("/v1/respond", headers=_h(api["key"]), json={"input": "Who am I?", "session_id": "s2"})
    assert "My name is Sam" not in [m.content for m in test_provider.calls[-1]]

    # OpenAI `user` field works as session id too; stored history is visible via /v1/sessions
    client.post("/v1/chat/completions", headers=_h(api["key"]),
                json={"messages": [{"role": "user", "content": "Who am I?"}], "user": "s1"})
    assert "My name is Sam" in [m.content for m in test_provider.calls[-1]]
    sessions = {s["session_id"] for s in client.get("/v1/sessions", headers=_h(api["key"])).json()["data"]}
    assert sessions == {"s1", "s2"}
    assert len(client.get("/v1/sessions/s1", headers=_h(api["key"])).json()["messages"]) == 6


def test_api_data_is_isolated(client):
    a = _connect(client)
    b = _connect(client)
    r = client.post("/v1/memory", headers=_h(a["key"]),
                    json={"content": "Project zebrafish budget is 900 credits", "title": "zebrafish"})
    assert r.status_code == 201
    mem_id = r.json()["id"]

    # API B can't see, search or delete API A's memory
    assert client.get("/v1/memory?q=zebrafish", headers=_h(b["key"])).json()["data"] == []
    assert client.delete(f"/v1/memory/{mem_id}", headers=_h(b["key"])).status_code == 404
    client.post("/v1/respond", headers=_h(b["key"]), json={"input": "zebrafish budget?"})
    assert "zebrafish" not in test_provider.calls[-1][0].content.split("Relevant memories")[-1]

    # API A gets it in its own prompt
    client.post("/v1/respond", headers=_h(a["key"]), json={"input": "zebrafish budget?"})
    assert "900 credits" in test_provider.calls[-1][0].content

    # The hub's own chat/tasks never see API data, and API conversations stay off the chat list
    from hub.database.session import session_scope
    from hub.memory import service as memory
    with session_scope() as db:
        assert memory.search(db, "zebrafish budget") == []
    assert all(c["api_key_id"] is None for c in client.get("/api/conversations").json())
    assert len(client.get(f"/api/api-keys/{a['id']}/conversations").json()) == 1

    # Revoking an API deletes its isolated data
    client.delete(f"/api/api-keys/{a['id']}")
    with session_scope() as db:
        from hub.database.models import MemoryRecord
        assert db.get(MemoryRecord, mem_id) is None


def test_hub_memories_do_not_leak_into_apis(client):
    client.post("/api/memory", json={"kind": "knowledge", "content": "my private bank pin is 4321",
                                     "title": "bank pin"})
    api = _connect(client)
    client.post("/v1/respond", headers=_h(api["key"]), json={"input": "what is my bank pin"})
    assert "4321" not in test_provider.calls[-1][0].content


# =========================================================================== local mind
def test_merge_into_mind_and_use_mind_switch(client):
    a = _connect(client)
    b = _connect(client)
    client.post("/v1/memory", headers=_h(a["key"]), json={"content": "Customer Acme prefers invoices in EUR",
                                                          "title": "Acme invoicing"})
    test_provider.queue_responses("Noted: EUR for Acme.")
    client.post("/v1/respond", headers=_h(a["key"]), json={"input": "Acme wants EUR invoices"})

    r = client.post("/api/mind/merge", json={"api_key_ids": [a["id"]]})
    assert r.status_code == 200, r.text
    assert r.json()["results"][0] == {"source": f"API {a['name']}", "memories_added": 1, "examples_added": 1}
    assert client.post("/api/mind/merge", json={"api_key_ids": [a["id"]]}).json()["results"][0]["memories_added"] == 0
    st = client.get("/api/mind/status").json()
    assert st["knowledge"] == 1 and st["examples"] == 1

    # B can't read the Mind until it opts in
    client.post("/v1/respond", headers=_h(b["key"]), json={"input": "Acme invoices currency"})
    assert "EUR" not in test_provider.calls[-1][0].content
    client.patch(f"/api/api-keys/{b['id']}", json={"use_mind": True})
    client.post("/v1/respond", headers=_h(b["key"]), json={"input": "Acme invoices currency"})
    assert "Customer Acme prefers invoices in EUR" in test_provider.calls[-1][0].content

    # The hub itself sees Mind knowledge (it is shared), but A's raw API record is still A's alone
    knowledge = client.get("/api/mind/knowledge").json()
    assert len(knowledge) == 1 and knowledge[0]["api_key_id"] is None
    assert len(client.get(f"/api/api-keys/{a['id']}/memory").json()) == 1


def test_mind_distill_export_and_finetune_jobs(client, monkeypatch):
    from hub.mind import service as mind

    async def no_mlx():  # never depend on (or download through) a locally installed mlx-lm
        return False

    monkeypatch.setattr(mind, "mlx_available", no_mlx)
    a = _connect(client)
    for q, ans in (("Where is the office?", "The office is in Dhaka."), ("Team size?", "We are 6 people.")):
        test_provider.queue_responses(ans)
        client.post("/v1/respond", headers=_h(a["key"]), json={"input": q})
    client.post("/api/mind/merge", json={"api_key_ids": [a["id"]]})

    test_provider.queue_responses(json.dumps({"facts": [
        {"title": "Office location", "content": "The team's office is in Dhaka.", "importance": 3},
        {"title": "Team size", "content": "The team has 6 people.", "importance": 2}]}))
    job = client.post("/api/mind/jobs/distill", json={"batch_size": 10}).json()
    done = wait_until(lambda: (j := client.get(f"/api/mind/jobs/{job['id']}").json())["status"] != "running" and j)
    assert done["status"] == "completed", done["log"]
    assert done["result"]["facts_added"] == 2
    assert client.get("/api/mind/status").json()["undistilled"] == 0

    job = client.post("/api/mind/jobs/export", json={}).json()
    done = wait_until(lambda: (j := client.get(f"/api/mind/jobs/{job['id']}").json())["status"] != "running" and j)
    assert done["status"] == "completed", done["log"]
    d = Path(done["result"]["dataset_dir"])
    rows = [json.loads(x) for f in ("train.jsonl", "valid.jsonl") for x in (d / f).read_text().splitlines()]
    assert len(rows) == 4 and all(r["messages"][0]["role"] == "user" for r in rows)

    # mlx-lm is not installed in the test environment: the job fails with install instructions
    job = client.post("/api/mind/jobs/finetune", json={"base_model": "mlx-community/tiny-model"}).json()
    done = wait_until(lambda: (j := client.get(f"/api/mind/jobs/{job['id']}").json())["status"] != "running" and j,
                      timeout=60)
    assert done["status"] == "failed" and "pip install mlx-lm" in done["log"]
    assert client.post("/api/mind/jobs/finetune", json={"base_model": "--evil"}).status_code == 422


# =========================================================================== skills
def test_skills_library_and_management(client):
    skills = client.get("/api/skills").json()
    names = {s["name"] for s in skills}
    assert len(skills) >= 40 and "systematic-debugging" in names
    sd = client.get("/api/skills/systematic-debugging").json()
    assert sd["source"] == "bundled" and "root cause" in sd["content"].lower()

    r = client.post("/api/skills", json={"name": "deploy-site", "description": "How to deploy the site",
                                         "content": "1. Build\n2. Upload", "category": "devops"})
    assert r.status_code == 201, r.text
    assert client.post("/api/skills", json={"name": "deploy-site", "description": "x",
                                            "content": "y"}).status_code == 422
    assert client.post("/api/skills", json={"name": "../evil", "description": "x", "content": "y"}).status_code == 422

    # editing a bundled skill copies it to the user folder (copy-on-write)
    r = client.put("/api/skills/systematic-debugging", json={"content": "Just debug.", "description": "mine"})
    assert r.status_code == 200 and r.json()["source"] == "user"
    assert client.delete("/api/skills/humanizer").status_code == 409  # bundled: disable instead
    assert client.patch("/api/skills/humanizer", json={"enabled": False}).json()["enabled"] is False
    assert next(s for s in client.get("/api/skills").json() if s["name"] == "humanizer")["enabled"] is False
    assert client.delete("/api/skills/deploy-site").status_code == 204


# =========================================================================== hermes-style tools
def _ctx(tmp: Path | None = None, agent_id=None, task_id=None):
    from hub.governance.paths import ApprovedDir
    from hub.tools.base import ToolContext
    dirs = [ApprovedDir(tmp.resolve(), "readwrite")] if tmp else []
    return ToolContext(agent_id=agent_id, task_id=task_id, directories=dirs, allowed_commands=set(),
                       limits={"command_output_limit": 20000, "tool_timeout_seconds": 30})


async def _run(name, args, ctx):
    from hub.tools import registry
    p = registry.prepare(name, args, ctx)
    assert p.status == "ok", p.error
    return await registry.execute(p, ctx, decision="test")


async def test_hermes_tools(client, env):
    ctx = _ctx(env["files"], agent_id=_agent_id(client))
    o = await _run("memory", {"action": "add", "target": "user", "content": "User likes short answers"}, ctx)
    assert o.status == "succeeded" and o.verification["passed"]
    o = await _run("memory", {"action": "replace", "target": "user", "old_text": "short",
                              "content": "User likes very short answers"}, ctx)
    assert o.status == "succeeded"
    o = await _run("memory", {"action": "remove", "target": "user", "old_text": "nonexistent"}, ctx)
    assert o.status == "failed" and "exactly one" in o.error

    o = await _run("todo", {"items": [{"id": "1", "content": "read"}, {"id": "2", "content": "write"}]}, ctx)
    o = await _run("todo", {"items": [{"id": "1", "status": "completed"}]}, ctx)
    assert o.result["summary"] == "1/2 completed"

    o = await _run("skills_list", {"query": "debug"}, ctx)
    assert any(s["name"] == "systematic-debugging" for s in o.result["skills"])
    o = await _run("skill_view", {"name": "systematic-debugging"}, ctx)
    assert "Iron Law" in o.result["content"]
    o = await _run("skill_manage", {"action": "create", "name": "falcon-report",
                                    "description": "Summarise Falcon", "content": "Read notes.txt first."}, ctx)
    assert o.status == "succeeded" and o.verification["passed"]

    o = await _run("patch_file", {"path": str(env["files"] / "notes.txt"), "old_string": "March",
                                  "new_string": "April"}, ctx)
    assert o.status == "succeeded" and "April" in (env["files"] / "notes.txt").read_text()

    o = await _run("execute_code", {"code": "print(sum(range(10)))", "workdir": str(env["files"])}, ctx)
    assert o.status == "succeeded" and o.result["stdout"].strip() == "45"
    from hub.tools import registry
    assert registry.prepare("execute_code", {"code": "print(1)", "workdir": str(env["secret"].parent)},
                            ctx).status == "denied"

    o = await _run("web_extract", {"urls": ["http://127.0.0.1:8765/api/health"]}, ctx)
    assert "non-public" in o.result["pages"][0]["error"]
    assert registry.prepare("web_extract", {"urls": ["file:///etc/passwd"]}, ctx).status == "denied"


def test_ddg_parser_and_html_to_text():
    from hub.tools.hermes_tools import html_to_text, parse_ddg
    html = ('<a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fa&rut=x">'
            'Example <b>A</b></a><a class="result__snippet" href="#">Snippet &amp; more</a>')
    assert parse_ddg(html, 5) == [{"title": "Example A", "url": "https://example.com/a",
                                   "snippet": "Snippet & more"}]
    title, text = html_to_text("<html><head><title>T</title></head><body><script>x()</script><p>Hi</p></body>")
    assert title == "T" and text == "Hi"


def test_mind_agent_seeded_once_and_not_auto_selected(env):
    with running_app() as c:
        names = [a["name"] for a in c.get("/api/agents").json()]
        assert "Local Mind" in names
        c.delete(f"/api/agents/{_agent_id(c, 'Local Mind')}")
    with running_app() as c:
        assert "Local Mind" not in [a["name"] for a in c.get("/api/agents").json()]
