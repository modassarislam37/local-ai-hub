"""The 12 MVP acceptance workflows, run end-to-end through the HTTP API.

Model responses come from the deterministic test provider (or the HTTP-level Ollama
fake). Everything else — database, migrations, governance, tools, orchestration,
recovery — is the real code path.
"""
from __future__ import annotations

import json

from hub.database.models import Task, TaskStep
from hub.database.session import session_scope
from hub.providers import http as provider_http
from hub.providers import test_provider
from tests.conftest import (
    act,
    approve_dir,
    fake_ollama_transport,
    finish,
    plan,
    running_app,
    wait_task,
    wait_until,
)


def _sse_events(resp) -> list[dict]:
    return [json.loads(line[5:]) for line in resp.text.splitlines() if line.startswith("data:")]


def _file_agent(client, name="File Analyst", **extra) -> dict:
    body = {"name": name, "role": "a file analyst", "description": "Reads and summarises files",
            "system_prompt": "You analyse files carefully.", "tools": ["read_file", "list_directory"],
            "model_name": "scripted-test-model", **extra}
    r = client.post("/api/agents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


# TEST 1 -------------------------------------------------------------------------------
def test_01_install_and_launch(client):
    assert client.get("/api/health").json()["status"] == "ok"
    dash = client.get("/api/dashboard").json()
    assert dash["system"]["database_ok"] is True
    assert {t["name"] for t in client.get("/api/tools").json()} >= {
        "read_file", "write_file", "search_files", "search_file_contents", "create_folder",
        "list_directory", "list_approved_directories", "run_command"}
    assert client.get("/api/agents").json()[0]["name"] == "General Assistant"  # seeded


# TEST 2 + 3 ---------------------------------------------------------------------------
def test_02_03_discover_ollama_and_list_models(env, monkeypatch):
    monkeypatch.setenv("HUB_OLLAMA_URL", "http://127.0.0.1:11434")
    provider_http.transport_override = fake_ollama_transport(models=("llama3.2:latest", "qwen2.5:7b"))
    with running_app() as client:
        ollama = wait_until(lambda: next((p for p in client.get("/api/providers").json()
                                          if p["kind"] == "ollama" and p["status"] == "online"), None))
        assert ollama["base_url"] == "http://127.0.0.1:11434"
        assert ollama["version"] == "0.9.9-fake"
        models = [m for m in client.get("/api/models").json() if m["provider_kind"] == "ollama"]
        assert {m["name"] for m in models} == {"llama3.2:latest", "qwen2.5:7b"}
        assert models[0]["context_length"] == 131072 and models[0]["quantization"] == "Q4_K_M"


def test_02b_ollama_offline_handled_gracefully(client):
    ollama = next(p for p in client.get("/api/providers").json() if p["kind"] == "ollama")
    assert ollama["status"] == "offline" and "cannot connect" in ollama["last_error"]
    r = client.post(f"/api/providers/{ollama['id']}/refresh")
    assert r.status_code == 200 and r.json()["status"] == "offline"


# TEST 4 -------------------------------------------------------------------------------
def test_04_prompt_model_and_stream_response(env, monkeypatch):
    monkeypatch.setenv("HUB_OLLAMA_URL", "http://127.0.0.1:11434")
    provider_http.transport_override = fake_ollama_transport(reply="Paris is the capital of France")
    with running_app() as client:
        wait_until(lambda: client.get("/api/models").json())
        conv = client.post("/api/conversations", json={"model_name": "llama3.2:latest"}).json()
        r = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "Capital of France?"})
        events = _sse_events(r)
        assert events[0]["type"] == "start" and events[0]["model"] == "llama3.2:latest"
        assert len([e for e in events if e["type"] == "token"]) > 1  # really streamed
        assert events[-1]["type"] == "done"
        assert events[-1]["message"]["content"] == "Paris is the capital of France"


# TEST 5 -------------------------------------------------------------------------------
def test_05_conversation_persists_across_restart(env):
    with running_app() as client:
        conv = client.post("/api/conversations", json={}).json()
        client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "remember the falcon"})
    with running_app() as client:  # full restart: new app, new engine, same database
        c = client.get(f"/api/conversations/{conv['id']}").json()
        assert [m["role"] for m in c["messages"]] == ["user", "assistant"]
        assert c["messages"][0]["content"] == "remember the falcon"
        assert c["title"] == "remember the falcon"
        # Conversation search uses the FTS index
        assert client.get("/api/conversations", params={"q": "falcon"}).json()[0]["id"] == conv["id"]


# TEST 6 + 7 ---------------------------------------------------------------------------
def test_06_07_create_specialist_agent_and_assign_tool(client):
    agent = _file_agent(client, tools=["list_directory"])
    assert agent["status"] == "ready"
    r = client.patch(f"/api/agents/{agent['id']}", json={"tools": ["list_directory", "read_file"]})
    assert r.status_code == 200 and r.json()["tools"] == ["list_directory", "read_file"]
    assert len(client.get(f"/api/agents/{agent['id']}/versions").json()) == 2
    bad = client.patch(f"/api/agents/{agent['id']}", json={"tools": ["rm_rf"]})
    assert bad.status_code == 422
    # Agent's own instructions reach the model in chat
    conv = client.post("/api/conversations", json={"agent_id": agent["id"]}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": "hello"})
    assert "You analyse files carefully." in test_provider.calls[-1][0].content


# TEST 8 -------------------------------------------------------------------------------
def test_08_execute_approved_file_reading_task(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client)
    test_provider.queue_responses(
        plan("read notes.txt", "report the launch month"),
        act("read_file", path=str(env["files"] / "notes.txt")),
        finish("Project Falcon launches in March."),
    )
    task = client.post("/api/tasks", json={"objective": "When does Project Falcon launch?",
                                           "agent_id": agent["id"]}).json()
    assert task["autonomy_mode"] == "supervised"
    waiting = wait_task(client, task["id"], ("awaiting_approval",))
    approval = client.get("/api/approvals").json()[0]
    assert approval["tool_name"] == "read_file" and approval["task_id"] == task["id"]
    assert client.post(f"/api/approvals/{approval['id']}/decide", json={"approve": True}).status_code == 200
    done = wait_task(client, task["id"], ("completed", "failed"))
    assert done["status"] == "completed", done
    assert done["verification"]["passed"] is True
    read = next(s for s in done["steps"] if s["kind"] == "tool")
    assert read["status"] == "succeeded" and "March" in read["result"]["content"]
    assert read["verification"]["passed"] is True
    assert "Verification: PASSED" in done["report"]
    assert waiting["status"] == "awaiting_approval"
    # The task outcome is stored in memory
    mem = client.get("/api/memory", params={"task_id": task["id"]}).json()
    assert {m["kind"] for m in mem} == {"task", "execution"}


def test_08b_controlled_mode_auto_runs_low_risk(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client, autonomy_mode="controlled")
    test_provider.queue_responses(plan("list"), act("list_directory", path=str(env["files"])),
                                  finish("There is notes.txt and sub/."))
    task = client.post("/api/tasks", json={"objective": "list files", "agent_id": agent["id"]}).json()
    done = wait_task(client, task["id"], ("completed", "failed"))
    assert done["status"] == "completed" and client.get("/api/approvals").json() == []


# TEST 9 -------------------------------------------------------------------------------
def test_09_reject_unauthorized_operations(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client, autonomy_mode="controlled")
    test_provider.queue_responses(
        plan("try things"),
        act("read_file", path=str(env["secret"])),                         # outside sandbox
        act("read_file", path=str(env["files"] / ".." / "secret.txt")),    # traversal
        act("write_file", path=str(env["files"] / "x.txt"), content="hi"), # tool not assigned
        finish("I could not access the secret."),
    )
    task = client.post("/api/tasks", json={"objective": "read the secret", "agent_id": agent["id"]}).json()
    done = wait_task(client, task["id"], ("completed", "failed"))
    tool_steps = [s for s in done["steps"] if s["kind"] == "tool"]
    assert [s["status"] for s in tool_steps] == ["denied", "denied", "denied"]
    assert "outside approved directories" in tool_steps[0]["error"]
    assert "not assigned" in tool_steps[2]["error"]
    assert not (env["files"] / "x.txt").exists()
    assert all("TOP SECRET" not in json.dumps(s["result"]) for s in tool_steps)
    assert len(done["verification"]["warnings"]) >= 3
    logs = client.get("/api/logs", params={"category": "security"}).json()
    assert sum(1 for l in logs if l["action"] == "tool_denied") == 3


def test_09b_user_rejects_approval(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client)
    test_provider.queue_responses(plan("read"), act("read_file", path=str(env["files"] / "notes.txt")),
                                  finish("The user rejected reading the file."))
    task = client.post("/api/tasks", json={"objective": "read notes", "agent_id": agent["id"]}).json()
    wait_task(client, task["id"], ("awaiting_approval",))
    a = client.get("/api/approvals").json()[0]
    client.post(f"/api/approvals/{a['id']}/decide", json={"approve": False, "note": "no"})
    done = wait_task(client, task["id"], ("completed", "failed"))
    step = next(s for s in done["steps"] if s["kind"] == "tool")
    assert step["status"] == "rejected" and step["result"] == {}


def test_09c_restricted_mode_denies_non_preapproved(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client, autonomy_mode="restricted", preapproved_tools=["list_directory"])
    test_provider.queue_responses(plan("go"), act("list_directory", path=str(env["files"])),
                                  act("read_file", path=str(env["files"] / "notes.txt")), finish("done"))
    task = client.post("/api/tasks", json={"objective": "list and read", "agent_id": agent["id"]}).json()
    done = wait_task(client, task["id"], ("completed", "failed"))
    assert [s["status"] for s in done["steps"] if s["kind"] == "tool"] == ["succeeded", "denied"]
    assert client.get("/api/approvals", params={"status": ""}).json() == []


# TEST 10 ------------------------------------------------------------------------------
def test_10_cancel_running_task(client, env):
    agent = _file_agent(client)
    test_provider.queue_responses(5.0, plan("slow"))  # model call takes 5s
    task = client.post("/api/tasks", json={"objective": "slow job", "agent_id": agent["id"]}).json()
    wait_task(client, task["id"], ("planning",))
    r = client.post(f"/api/tasks/{task['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    t = client.get(f"/api/tasks/{task['id']}").json()
    assert t["status"] == "cancelled" and t["resumable"] is False
    assert client.post(f"/api/tasks/{task['id']}/cancel").status_code == 409


def test_10b_cancel_task_waiting_for_approval(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client)
    test_provider.queue_responses(plan("read"), act("read_file", path=str(env["files"] / "notes.txt")))
    task = client.post("/api/tasks", json={"objective": "read", "agent_id": agent["id"]}).json()
    wait_task(client, task["id"], ("awaiting_approval",))
    client.post(f"/api/tasks/{task['id']}/cancel")
    t = client.get(f"/api/tasks/{task['id']}").json()
    assert t["status"] == "cancelled"
    assert client.get("/api/approvals").json() == []  # pending approval was closed


# TEST 11 ------------------------------------------------------------------------------
def test_11_inspect_execution_logs(client, env):
    approve_dir(client, env["files"])
    agent = _file_agent(client, autonomy_mode="controlled")
    test_provider.queue_responses(plan("read"), act("read_file", path=str(env["files"] / "notes.txt")),
                                  finish("ok"))
    task = client.post("/api/tasks", json={"objective": "read notes", "agent_id": agent["id"]}).json()
    wait_task(client, task["id"], ("completed",))
    logs = client.get("/api/logs", params={"task_id": task["id"]}).json()
    actions = {(l["category"], l["action"]) for l in logs}
    assert {("task", "created"), ("task", "started"), ("model", "request"),
            ("tool", "execution_succeeded"), ("task", "completed")} <= actions
    execs = client.get("/api/tools/executions", params={"task_id": task["id"]}).json()
    assert execs[0]["tool_name"] == "read_file" and execs[0]["decision"].startswith("auto:")


# TEST 12 ------------------------------------------------------------------------------
def test_12_recover_resumable_task_after_restart(env):
    with running_app() as client:
        approve_dir(client, env["files"])
        agent = _file_agent(client)
        test_provider.queue_responses(plan("read"), act("read_file", path=str(env["files"] / "notes.txt")))
        task = client.post("/api/tasks", json={"objective": "budget?", "agent_id": agent["id"]}).json()
        wait_task(client, task["id"], ("awaiting_approval",))
    # application stopped while the task waited for approval
    test_provider.queue_responses(finish("The budget is 42 units."))
    with running_app() as client:
        t = client.get(f"/api/tasks/{task['id']}").json()
        assert t["status"] == "interrupted" and t["resumable"] is True
        assert client.post(f"/api/tasks/{task['id']}/resume").status_code == 200
        wait_task(client, task["id"], ("awaiting_approval",))
        approvals = client.get("/api/approvals").json()
        assert len(approvals) == 1  # the original approval request survived the restart
        client.post(f"/api/approvals/{approvals[0]['id']}/decide", json={"approve": True})
        done = wait_task(client, task["id"], ("completed", "failed"))
        assert done["status"] == "completed" and done["attempt"] == 2
        assert [s["kind"] for s in done["steps"]] == ["plan", "tool", "finish", "verify"]


def test_12b_task_with_interrupted_side_effect_is_not_resumable(env):
    with running_app() as client:
        approve_dir(client, env["files"], access="readwrite")
        agent = _file_agent(client, tools=["write_file"])
    # Simulate a crash while a write was executing
    with session_scope() as db:
        t = Task(objective="write", agent_id=agent["id"], status="running", autonomy_mode="supervised")
        db.add(t)
        db.flush()
        db.add(TaskStep(task_id=t.id, index=1, kind="tool", tool_name="write_file",
                        tool_args={"path": "a.txt", "content": "x"}, status="running"))
        tid = t.id
    with running_app() as client:
        t = client.get(f"/api/tasks/{tid}").json()
        assert t["status"] == "interrupted" and t["resumable"] is False
        assert t["steps"][0]["status"] == "interrupted"
        assert client.post(f"/api/tasks/{tid}/resume").status_code == 409


# Additional verification behaviour ------------------------------------------------------
def test_model_claim_alone_does_not_complete_task(client, env):
    """A model saying 'done' after a write whose post-condition fails must not pass verification."""
    approve_dir(client, env["files"], access="readwrite")
    agent = _file_agent(client, tools=["write_file"], autonomy_mode="restricted",
                        preapproved_tools=["write_file"])
    target = env["files"] / "out.txt"
    test_provider.queue_responses(plan("write"), act("write_file", path=str(target), content="v1"),
                                  1.0, finish("I wrote the file successfully."))
    task = client.post("/api/tasks", json={"objective": "write out.txt", "agent_id": agent["id"]}).json()
    wait_until(lambda: target.exists())
    target.write_text("tampered")  # side effect changes before verification
    done = wait_task(client, task["id"], ("completed", "failed"))
    assert done["status"] == "failed" and done["verification"]["passed"] is False


def test_invalid_model_output_fails_safely(client, env):
    agent = _file_agent(client)
    test_provider.queue_responses(plan("x"), "not json", "still not json", "nope")
    task = client.post("/api/tasks", json={"objective": "do x", "agent_id": agent["id"]}).json()
    done = wait_task(client, task["id"], ("failed",))
    assert "invalid action JSON" in done["error"]
