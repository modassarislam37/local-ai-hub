"""Advanced features: smart router, lab review gate, semantic search, compression, API budgets,
ledger seals, scheduled backups and restore."""
from __future__ import annotations

from sqlalchemy import text

from hub.database import ledger, maintenance
from hub.database.engine import get_engine, session_scope
from hub.labs.service import _VERDICT
from hub.orchestration import smart_router
from tests.test_labs import _wait


def _settings(client, **values):
    r = client.patch("/api/settings", json={"values": values})
    assert r.status_code == 200, r.text


def _chat(client, *contents, conv_id=None, model=None):
    if conv_id is None:
        conv_id = client.post("/api/conversations", json={"model_name": model} if model else {}).json()["id"]
    for c in contents:
        assert client.post(f"/api/conversations/{conv_id}/messages", json={"content": c}).status_code == 200
    return conv_id


# --------------------------------------------------------------------------- 1. smart router
def test_classifier():
    assert smart_router.classify("fix this python exception in my function") == "coding"
    assert smart_router.classify("what is my bank password policy") == "private"
    assert smart_router.classify("compare these two plans and explain the trade-offs") == "analysis"
    assert smart_router.classify("write a short poem about rain") == "creative"
    assert smart_router.classify("hi") == "quick"


def test_auto_model_routes_and_records_its_decision(client):
    _chat(client, "debug this function please", model="auto")
    decision = client.get("/api/ledger", params={"event_type": "route.decision"}).json()[0]
    assert decision["payload"]["class"] == "coding" and decision["model"] == "scripted-test-model"
    call = client.get("/api/ledger", params={"event_type": "model.call"}).json()[0]
    assert call["payload"]["route"] == "auto"
    explained = client.get("/api/router/explain", params={"text": "write a poem"}).json()
    assert explained["class"] == "creative" and explained["candidates"]


# --------------------------------------------------------------------------- 2. lab review gate
def test_verdict_parser():
    assert _VERDICT.search("VERDICT: PASS\n- fine").group(1) == "PASS"
    assert _VERDICT.search("**VERDICT: fail**\n- broken").group(1).lower() == "fail"
    assert _VERDICT.search("I think it passes") is None


def test_review_skipped_without_a_second_model(client):
    lab = client.post("/api/labs", json={"template": "starter"}).json()
    m = client.post(f"/api/labs/{lab['id']}/missions", json={"title": "T", "brief": "x", "mode": "quick"}).json()
    done = _wait(client, m["id"])
    assert done["status"] == "completed" and done["stats"]["review"]["verdict"] == "skipped"


def test_configured_reviewer_writes_a_verify_artifact(client):
    _settings(client, lab_review_model="scripted-test-model")
    lab = client.post("/api/labs", json={"template": "starter"}).json()
    m = client.post(f"/api/labs/{lab['id']}/missions", json={"title": "T", "brief": "x", "mode": "quick"}).json()
    done = _wait(client, m["id"])
    verify = [a for a in done["artifacts"] if a["phase"] == "verify"]
    assert len(verify) == 1 and verify[0]["author"].startswith("Independent reviewer")
    assert done["stats"]["review"]["verdict"] == "unclear"  # the echo provider gives no VERDICT line
    assert client.get("/api/ledger", params={"event_type": "lab.review"}).json()[0]["decision"] == "investigate"


def test_review_mode_is_validated(client):
    assert client.patch("/api/settings", json={"values": {"lab_review_mode": "sometimes"}}).status_code == 422


# --------------------------------------------------------------------------- 3. semantic search
def test_semantic_index_and_hybrid_search(client):
    _settings(client, embedding_model="scripted-test-model")
    for c in ("The falcon project budget is 42 units", "Lunch is at noon on Fridays"):
        assert client.post("/api/memory", json={"kind": "knowledge", "content": c}).status_code == 201
    assert client.post("/api/semantic/reindex").json()["indexed"] == 2
    st = client.get("/api/semantic/status").json()
    assert st["indexed"] == st["memories"] == 2
    from hub.memory import semantic
    with session_scope() as db:
        sims = semantic.similar_memory_ids(db, "falcon budget")
        from hub.memory.service import search
        hits = search(db, "falcon budget")
    assert sims and hits and "falcon" in hits[0].record.content.lower()
    assert client.post("/api/semantic/reindex").json()["indexed"] == 0  # unchanged text is not re-embedded


# --------------------------------------------------------------------------- 4. compression
def test_compress_into_a_linked_continuation(client):
    cid = _chat(client, "one", "two", "three", "four", "five")  # 10 messages
    out = client.post(f"/api/conversations/{cid}/compress", json={"keep_last": 4}).json()
    assert out["summarised"] == 6 and out["kept"] == 4
    new = client.get(f"/api/conversations/{out['conversation_id']}").json()
    assert new["parent_conversation_id"] == cid and len(new["messages"]) == 5
    assert new["messages"][0]["content"].startswith("Summary of the earlier conversation")
    assert client.get(f"/api/conversations/{cid}").json()["message_count"] == 10  # original untouched
    assert client.post(f"/api/conversations/{out['conversation_id']}/compress",
                       json={"keep_last": 4}).status_code == 422  # too short to compress


# --------------------------------------------------------------------------- 5. API budgets
def test_daily_token_budget_and_usage(client):
    r = client.post("/api/api-keys", json={"name": "budgeted", "daily_token_limit": 5})
    key, kid = r.json()["key"], r.json()["id"]
    h = {"Authorization": f"Bearer {key}"}
    assert client.post("/v1/respond", headers=h, json={"input": "hello there friend"}).status_code == 200
    second = client.post("/v1/respond", headers=h, json={"input": "again"})
    assert second.status_code == 429 and "budget" in second.json()["error"]["message"]
    u = client.get(f"/api/api-keys/{kid}/usage").json()
    assert u["tokens_today"] >= 5 and u["days"][0]["requests"] == 1
    client.patch(f"/api/api-keys/{kid}", json={"daily_token_limit": 1_000_000})
    assert client.post("/v1/respond", headers=h, json={"input": "again"}).status_code == 200


# --------------------------------------------------------------------------- 6. ledger seals
def test_seals_detect_a_rewritten_history(client):
    _chat(client, "a", "b")
    sealed = client.post("/api/ledger/seal").json()
    assert sealed["ok"] and sealed["seals"] == 1
    with get_engine().begin() as conn:  # attacker deletes a receipt and re-chains the rest
        conn.execute(text("DROP TRIGGER ledger_no_delete"))
        conn.execute(text("DELETE FROM ledger_receipts WHERE id = (SELECT MIN(id) FROM ledger_receipts)"))
    report = client.get("/api/ledger/seals").json()
    assert report["ok"] is False and "missing" in report["problem"]


# --------------------------------------------------------------------------- 7. backups and restore
def test_backup_restore_round_trip(client):
    first = _chat(client, "keep me")
    name = client.post("/api/data/backups").json()["name"]
    second = _chat(client, "after the backup")
    assert client.post("/api/data/restore", json={"name": name}).status_code == 422  # needs confirm
    assert client.post("/api/data/restore", json={"name": "../../etc/passwd", "confirm": True}).status_code == 404
    out = client.post("/api/data/restore", json={"name": name, "confirm": True}).json()
    assert out["restored"] == name and out["safety_backup"]
    assert client.get(f"/api/conversations/{first}").status_code == 200
    assert client.get(f"/api/conversations/{second}").status_code == 404
    names = [b["name"] for b in client.get("/api/data/backups").json()]
    assert out["safety_backup"] in names  # the pre-restore state can itself be restored
    assert client.get("/api/ledger/seals").json()["ok"] is True  # fresh seal after restore


def test_auto_backup_schedule(client):
    assert maintenance.auto_backup_due() is True
    maintenance.backup("auto")
    assert maintenance.auto_backup_due() is False
    _settings(client, backup_interval_hours=0)
    assert maintenance.auto_backup_due() is False
