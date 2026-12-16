"""Autopilot: feedback signal, weak-spot analysis, training kick-off, trials, routing and schedule."""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime

import pytest
from sqlalchemy import select

from hub.autopilot import service as autopilot
from hub.database.engine import session_scope
from hub.database.models import AutopilotAssignment, ModelRecord, Provider, TrainingExample
from hub.orchestration import smart_router
from hub.training import service as training

CODING = "fix this python bug in my function"


def _rate(client, rating: int, prompt: str = CODING, conv=None) -> dict:
    conv = conv or client.post("/api/conversations", json={}).json()
    client.post(f"/api/conversations/{conv['id']}/messages", json={"content": prompt})
    msg = client.get(f"/api/conversations/{conv['id']}").json()["messages"][-1]
    r = client.post(f"/api/conversations/{conv['id']}/messages/{msg['id']}/feedback", json={"rating": rating})
    assert r.status_code == 200, r.text
    return msg


def _settings(client, **values):
    assert client.patch("/api/settings", json={"values": values}).status_code == 200


def _add_model(name: str) -> int:
    with session_scope() as db:
        p = db.scalar(select(Provider).where(Provider.kind == "test"))
        db.add(ModelRecord(provider_id=p.id, name=name, available=True, details={}))
        return p.id


def test_feedback_records_task_type_and_serving_model(client):
    msg = _rate(client, -1)
    assert msg["meta"]["class"] == "coding" and msg["meta"]["model"] == "scripted-test-model"
    with session_scope() as db:
        a = {x["task_class"]: x for x in autopilot.analyze(db)}
    assert a["coding"]["down"] == 1 and a["coding"]["state"] == "needs ratings"
    conv = client.get("/api/conversations").json()[0]
    client.post(f"/api/conversations/{conv['id']}/messages/{msg['id']}/feedback", json={"rating": 0})
    with session_scope() as db:
        assert {x["task_class"]: x for x in autopilot.analyze(db)}["coding"]["ratings"] == 0
    user_msg = client.get(f"/api/conversations/{conv['id']}").json()["messages"][0]
    assert client.post(f"/api/conversations/{conv['id']}/messages/{user_msg['id']}/feedback",
                       json={"rating": 1}).status_code == 404


def test_weak_task_type_starts_local_training_from_your_feedback(client, monkeypatch):
    conv = client.post("/api/conversations", json={}).json()
    for i in range(4):
        _rate(client, -1, f"fix this python bug number {i}", conv)
    _rate(client, 1, "write a python function to reverse a list", conv)
    _rate(client, 1, "what is a quick fact about owls?", conv)  # another task type: not used
    with session_scope() as db:
        a = {x["task_class"]: x for x in autopilot.analyze(db)}
    assert a["coding"]["state"] == "weak" and a["quick"]["state"] == "needs ratings"

    monkeypatch.setattr(autopilot, "choose_trainee", lambda db: (None, "scripted-test-model"))
    monkeypatch.setattr(autopilot, "choose_staff", lambda db, t: (
        [{"type": "model", "model": "scripted-test-model"}], {"type": "model", "model": "scripted-test-model"}))
    prompts: dict[str, list[str]] = {}
    trained = {"done": False}

    async def fake(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        prompts.setdefault(purpose, []).append(user)
        if purpose == "training:curriculum":
            return json.dumps({"skills": ["debugging"]})
        if purpose == "training:exam":
            return json.dumps({"items": [{"prompt": "debug x", "answer": "y"}]})
        if purpose == "training:lessons":
            return json.dumps({"examples": [{"prompt": f"bug {i} {time.time_ns()}", "response": "fix"} for i in range(4)]})
        if purpose == "training:review":
            if "REFERENCE ANSWER:" in user:  # the default review: one lesson, graded against the judge's answer
                return json.dumps({"score": 9, "note": "ok"})
            return json.dumps({"grades": [{"example": i + 1, "score": 9} for i in range(user.count("### Example"))]})
        if purpose == "training:exam_grade":
            return json.dumps({"score": 9 if trained["done"] else 5})
        return "answer"

    async def fake_train(run_id, base, out_name, rnd, work, info, c):  # noqa: ANN001
        trained["done"] = True
        return "autopilot-coding:r1"

    monkeypatch.setattr(training, "_complete", fake)
    monkeypatch.setattr(training, "_train_lora", fake_train)
    monkeypatch.setattr(training.ollama_import, "check_architecture", _ok)
    monkeypatch.setattr(training, "suggest_base_model", lambda name: "mlx-community/Qwen3-8B-4bit")
    _add_model("autopilot-coding:r1")

    r = client.post("/api/autopilot/run").json()
    assert r["action"] == "training" and r["task_class"] == "coding" and r["focus_prompts"] == 4
    assert r["liked_lessons_added"] == 1
    end = time.time() + 10
    while time.time() < end:
        p = client.get(f"/api/training/programs/{r['program_id']}").json()
        if p["status"] != "training":
            break
        time.sleep(0.05)
    assert p["name"] == "Autopilot · coding" and p["current_model"] == "autopilot-coding:r1", client.get(f"/api/training/runs/{p['rounds'][0]['id']}").json()["log"]
    assert "fix this python bug number 3" in prompts["training:lessons"][0]  # your 👎 questions
    with session_scope() as db:
        liked = db.scalar(select(TrainingExample).where(TrainingExample.teacher == "you (👍 in chat)"))
        assert liked.verdict == "accepted" and "reverse a list" in liked.prompt

    started = autopilot.check_trials()
    assert started == [{"trial_started": "autopilot-coding:r1", "task_class": "coding"}]
    assert client.post("/api/autopilot/run").json()["reason"].startswith("no weak task type")  # on trial now


async def _ok(base):  # noqa: ANN001
    return True, "ok"


def _as_model(msg: dict, model: str) -> None:
    """Pretend this rated reply came from ``model``."""
    from hub.database.models import ChatFeedback

    with session_scope() as db:
        db.scalar(select(ChatFeedback).where(ChatFeedback.message_id == msg["id"])).model = model


def _trial(model: str, share: float = 0.2, status: str = "canary") -> int:
    with session_scope() as db:
        a = AutopilotAssignment(task_class="coding", model=model, status=status, share=share)
        db.add(a)
        db.flush()
        return a.id


def test_trial_is_promoted_when_rated_well_and_rolled_back_when_not(client):
    _settings(client, autopilot_min_ratings=3)
    _add_model("cand-good")
    good = _trial("cand-good")

    conv = client.post("/api/conversations", json={}).json()
    msgs = [_rate(client, -1, f"python bug {i}", conv) for i in range(3)]  # incumbent: rated badly
    for i in range(len(msgs)):  # the candidate's replies: rated well
        _as_model(_rate(client, 1, f"python error {i}", conv), "cand-good")
    out = autopilot.check_trials()
    assert {"trial": "cand-good", "task_class": "coding", "decision": "promote"} in out
    with session_scope() as db:
        assert db.get(AutopilotAssignment, good).status == "promoted"
        _, ranked = smart_router.rank(db, CODING)
    assert ranked[0].model == "cand-good" and "Autopilot's model for coding" in ranked[0].why

    _add_model("cand-bad")
    bad = _trial("cand-bad")
    for i in range(3):
        _as_model(_rate(client, -1, f"python crash {i}", conv), "cand-bad")
    for i in range(3):
        _rate(client, 1, f"python ok {i}", conv)
    autopilot.check_trials()
    with session_scope() as db:
        assert db.get(AutopilotAssignment, bad).status == "rolled_back"
        assert db.get(AutopilotAssignment, good).status == "promoted"  # untouched


def test_trial_model_gets_its_share_of_auto_requests(client):
    _add_model("cand")
    _trial("cand", share=1.0)
    with session_scope() as db:
        _, ranked = smart_router.decide(db, CODING)
        assert ranked[0].model == "cand" and "Autopilot trial" in ranked[0].why
        _, ranked = smart_router.decide(db, "write a poem about rain")  # other task type: unaffected
        assert ranked[0].model != "cand" or "trial" not in ranked[0].why


def test_ratings_move_models_up_and_down(client):
    _add_model("other-model")
    conv = client.post("/api/conversations", json={}).json()
    for i in range(5):
        _rate(client, -1, f"python bug {i}", conv)
    with session_scope() as db:
        _, ranked = smart_router.rank(db, CODING)
    scores = {c.model: c for c in ranked}
    assert scores["scripted-test-model"].score < scores["other-model"].score
    assert "rated 0👍 5👎 for coding" in scores["scripted-test-model"].why


def test_manual_promote_and_rollback(client):
    _add_model("cand")
    tid = _trial("cand")
    r = client.post(f"/api/autopilot/assignments/{tid}", json={"decision": "promote"})
    assert r.status_code == 200 and r.json()["status"] == "promoted"
    assert client.post(f"/api/autopilot/assignments/{tid}", json={"decision": "rollback"}).json()["status"] == "rolled_back"
    assert client.post(f"/api/autopilot/assignments/{tid}", json={"decision": "rollback"}).status_code == 409
    o = client.get("/api/autopilot").json()
    assert o["assignments"][0]["status"] == "rolled_back" and o["settings"]["autopilot_enabled"] is False
    assert any(a["event_type"] == "autopilot.trial" for a in o["activity"])


def test_schedule_runs_once_a_day_after_the_hour(client):
    from hub.core.settings_store import get_setting

    assert autopilot.due(datetime(2026, 1, 1, 12)) is False  # off by default
    _settings(client, autopilot_enabled=True, autopilot_hour=3)
    assert autopilot.due(datetime(2026, 1, 1, 2)) is False
    assert autopilot.due(datetime(2026, 1, 1, 4)) is True
    _settings(client, autopilot_last_cycle="2026-01-01")
    assert autopilot.due(datetime(2026, 1, 1, 23)) is False and autopilot.due(datetime(2026, 1, 2, 4)) is True
    assert get_setting("autopilot_enabled") is True
    assert client.patch("/api/settings", json={"values": {"autopilot_hour": 24}}).status_code in (400, 422)


def test_training_rounds_can_be_started_from_a_worker_thread(client, monkeypatch):
    async def fake(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        if purpose == "training:exam":
            return json.dumps({"items": [{"prompt": "q", "answer": "a"}]})
        if purpose == "training:lessons":
            return json.dumps({"examples": []})
        if purpose == "training:exam_grade":
            return json.dumps({"score": 5})
        return "{}"

    monkeypatch.setattr(training, "_complete", fake)
    p = client.post("/api/training/programs", json={
        "name": "T", "goal": "g", "skills": ["s"], "trainee_model": "scripted-test-model", "method": "dataset",
        "teachers": [{"type": "model", "model": "scripted-test-model"}], "config": {"max_rounds": 1}}).json()
    out: dict = {}
    t = threading.Thread(target=lambda: out.update(run=training.start_round(p["id"])))
    t.start()
    t.join(5)
    assert out.get("run")
    end = time.time() + 10
    while time.time() < end:
        q = client.get(f"/api/training/programs/{p['id']}").json()
        if q["rounds"][0]["status"] != "running":
            break
        time.sleep(0.05)
    assert q["rounds"][0]["status"] == "completed"


@pytest.fixture(autouse=True)
def _no_random_trials(monkeypatch):
    real = autopilot.pick_canary

    def deterministic(task_class, routing):  # noqa: ANN001
        c = routing.get("canary")
        return c["model"] if c and c["share"] >= 1.0 else None if c else real(task_class, routing)

    monkeypatch.setattr(autopilot, "pick_canary", deterministic)
