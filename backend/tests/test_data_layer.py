"""Data layer v0.3: receipt ledger, dispatch state machine, usage/lineage, doctor and backups."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import text

from hub.core.timeutil import utcnow
from hub.database import dispatch as dispatches
from hub.database import ledger, maintenance
from hub.database.engine import get_engine, session_scope
from tests.test_labs import _wait


def _chat(client, content="hello"):
    conv = client.post("/api/conversations", json={}).json()
    r = client.post(f"/api/conversations/{conv['id']}/messages", json={"content": content})
    assert r.status_code == 200
    return conv["id"]


# --------------------------------------------------------------------------- ledger
def test_compute_verdict_is_deterministic():
    assert ledger.compute_verdict("ok") == ("accept", "ok")
    assert ledger.compute_verdict("ok", fallback_index=1)[0] == "investigate"
    assert ledger.compute_verdict("ok", output_empty=True) == ("investigate", "empty output")
    assert ledger.compute_verdict("failed")[0] == "reject"


def test_every_model_call_leaves_a_receipt_and_the_chain_verifies(client):
    _chat(client)
    receipts = client.get("/api/ledger", params={"event_type": "model.call"}).json()
    assert receipts and receipts[0]["status"] == "ok" and receipts[0]["decision"] == "accept"
    assert "content" not in receipts[0]["payload"]  # metadata only, never the text
    assert client.get("/api/ledger/verify").json()["ok"] is True
    stats = client.get("/api/ledger/stats").json()
    assert stats[0]["calls"] >= 1 and stats[0]["success_rate"] == 1.0


def test_ledger_is_append_only_and_tampering_is_detected(client):
    _chat(client, "one")
    _chat(client, "two")
    with get_engine().begin() as conn, pytest.raises(Exception, match="append-only"):
        conn.execute(text("UPDATE ledger_receipts SET model = 'forged'"))
    with get_engine().begin() as conn, pytest.raises(Exception, match="append-only"):
        conn.execute(text("DELETE FROM ledger_receipts"))
    # someone with raw file access drops the guard and edits a row: verify() still catches it
    with get_engine().begin() as conn:
        conn.execute(text("DROP TRIGGER ledger_no_update"))
        first = conn.execute(text("SELECT MIN(id) FROM ledger_receipts")).scalar_one()
        conn.execute(text("UPDATE ledger_receipts SET model = 'forged' WHERE id = :i"), {"i": first})
    report = client.get("/api/ledger/verify").json()
    assert report["ok"] is False and report["first_bad_id"] == first


def test_receipt_inside_a_rolled_back_transaction_is_not_written(client):
    with get_engine().connect() as conn:
        before = conn.execute(text("SELECT COUNT(*) FROM ledger_receipts")).scalar_one()
    with pytest.raises(RuntimeError), session_scope() as db:
        ledger.append("test.event", status="info", db=db)
        raise RuntimeError("abort")
    with session_scope() as db:
        ledger.append("test.event", status="info", db=db)
    with get_engine().connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM ledger_receipts")).scalar_one() == before + 1


# --------------------------------------------------------------------------- dispatches
def test_dispatch_state_machine_and_reconciler(client):
    with session_scope() as db:
        d = dispatches.create(db, "job", title="t", lease_seconds=1)
        with pytest.raises(dispatches.IllegalTransition):
            dispatches.transition(db, d, "completed")  # queued -> completed is not allowed
        dispatches.transition(db, d, "running")
        d.lease_expires_at = utcnow() - timedelta(seconds=5)
        did = d.dispatch_id
    with session_scope() as db:
        assert dispatches.reconcile(db) == {"stalled": 1}
    dispatches.heartbeat(did)  # it was only slow: back to running, attempt 2
    with session_scope() as db:
        d = dispatches.get(db, did)
        assert d.state == "running" and d.attempt == 2
    dispatches.finish(did, "completed")
    detail = client.get(f"/api/dispatches/{did}").json()
    assert detail["state"] == "completed"
    assert [r["event_type"] for r in detail["receipts"]] == [
        "dispatch.queued", "dispatch.running", "dispatch.stalled", "dispatch.running", "dispatch.completed"]


def test_lab_mission_runs_as_a_dispatch_with_tagged_receipts(client):
    lab = client.post("/api/labs", json={"template": "starter"}).json()
    m = client.post(f"/api/labs/{lab['id']}/missions", json={"title": "Plan", "brief": "x", "mode": "quick"}).json()
    assert _wait(client, m["id"])["status"] == "completed"
    d = next(d for d in client.get("/api/dispatches", params={"kind": "lab_mission"}).json()
             if d["subject_id"] == m["id"])
    assert d["state"] == "completed" and d["heartbeat_at"]
    receipts = client.get(f"/api/dispatches/{d['dispatch_id']}").json()["receipts"]
    assert any(r["event_type"] == "model.call" for r in receipts)  # model calls carry the dispatch id


# --------------------------------------------------------------------------- usage / lineage
def test_usage_totals_fork_and_lineage(client):
    cid = _chat(client, "first question")
    client.post(f"/api/conversations/{cid}/messages", json={"content": "second question"})
    u = client.get(f"/api/conversations/{cid}/usage").json()
    assert u["message_count"] == 4 and u["by_model"][0]["calls"] == 2 and u["by_model"][0]["estimated"]
    assert u["input_tokens"] > 0 and u["output_tokens"] > 0

    msgs = client.get(f"/api/conversations/{cid}").json()["messages"]
    fork = client.post(f"/api/conversations/{cid}/fork", json={"upto_message_id": msgs[1]["id"]}).json()
    assert fork["parent_conversation_id"] == cid and len(fork["messages"]) == 2
    assert client.get(f"/api/conversations/{fork['id']}/lineage").json()["ancestors"][0]["id"] == cid
    assert client.get(f"/api/conversations/{cid}/lineage").json()["children"][0]["id"] == fork["id"]
    assert client.post(f"/api/conversations/{cid}/fork", json={"upto_message_id": 999999}).status_code == 422
    assert client.patch(f"/api/conversations/{cid}/flags", json={"pinned": True}).json()["pinned"] is True


# --------------------------------------------------------------------------- doctor / backups
def test_doctor_backup_and_fix(client, env):
    _chat(client)
    report = client.get("/api/data/doctor").json()
    by = {c["check"]: c for c in report["checks"]}
    for name in ("schema", "integrity", "foreign_keys", "search_index:messages", "ledger_chain"):
        assert by[name]["status"] == "ok", by[name]
    b = client.post("/api/data/backups").json()
    assert (env["data"] / "backups" / b["name"]).stat().st_size > 0
    assert client.get("/api/data/backups").json()[0]["name"] == b["name"]
    fixed = client.post("/api/data/fix").json()
    assert fixed["search_index"]["message_fts"] >= 2


def test_backup_keeps_only_the_newest(client):
    for i in range(4):
        maintenance.backup(f"t{i}", keep=2)
    assert len(maintenance.list_backups()) == 2
