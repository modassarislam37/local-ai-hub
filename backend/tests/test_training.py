"""AI Training Center: curriculum, exam, lessons, judging, dataset, training, auto-rounds, graduation."""
from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from hub.training import service as training

STATE = {"trained": False, "slow": 0.0}


async def fake_complete(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
    """Scripted teacher / judge / trainee, keyed on the call's purpose."""
    if STATE["slow"]:
        await asyncio.sleep(STATE["slow"])
    if purpose == "training:curriculum":
        return json.dumps({"skills": ["greetings", "math"]})
    if purpose == "training:exam":
        skill = user.split("SKILL: ")[1].split("\n")[0]
        return json.dumps({"items": [{"prompt": f"exam {skill} {i}", "answer": f"ref {i}"} for i in range(2)]})
    if purpose == "training:lessons":
        skill = user.split("SKILL: ")[1].split("\n")[0]
        n = int(user.split("Write ")[1].split(" ")[0])
        items = [{"prompt": f"lesson {skill} {i} {time.time_ns()}", "response": "answer"} for i in range(n)]
        items.append({"prompt": f"exam {skill} 0", "response": "leak"})  # must be dropped: exam question
        return json.dumps({"examples": items})
    if purpose == "training:review":
        n = user.count("### Example")
        return json.dumps({"grades": [{"example": i + 1, "score": 9 if i % 4 else 3, "note": "ok"} for i in range(n)]})
    if purpose == "training:exam_answer":
        return "my answer"
    if purpose == "training:exam_grade":
        return json.dumps({"score": 9 if STATE["trained"] else 5, "note": "graded"})
    raise AssertionError(purpose)


async def fake_train(run_id, base, out_name, rnd, work, info, c):  # noqa: ANN001
    assert (work / "data" / "train.jsonl").exists()
    STATE["trained"] = True
    return "scripted-test-model"


@pytest.fixture(autouse=True)
def scripted(monkeypatch):
    STATE.update(trained=False, slow=0.0)
    monkeypatch.setattr(training, "_complete", fake_complete)


def _program(client, **kw):
    body = {"name": "Helper", "goal": "a friendly helper", "trainee_model": "scripted-test-model",
            "method": "dataset", "teachers": [{"type": "model", "model": "scripted-test-model"}],
            # review_batch 5: these tests' scripted judge scores by position within a batch
            "config": {"examples_per_skill": 4, "exam_per_skill": 2, "max_rounds": 1, "review_batch": 5}, **kw}
    r = client.post("/api/training/programs", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _wait(client, pid, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        p = client.get(f"/api/training/programs/{pid}").json()
        if p["status"] != "training" and p["rounds"] and all(r["status"] != "running" for r in p["rounds"]):
            return p
        time.sleep(0.05)
    raise AssertionError("training did not finish")


def test_create_validates_and_suggests_base_weights(client):
    p = _program(client, name="Q", trainee_model="qwen2.5:7b")
    assert p["base_model"] == "mlx-community/Qwen2.5-7B-Instruct-4bit" and p["output_name"] == "Q"
    assert client.post("/api/training/programs", json={"name": "Q", "trainee_model": "x"}).status_code == 409
    bad = client.post("/api/training/programs", json={"name": "Z", "trainee_model": "x",
                                                       "teachers": [{"type": "agent", "agent_id": 999}]})
    assert bad.status_code == 404
    assert "qwen3:8b" in client.get("/api/training/presets").json()["base_models"]


def test_dataset_round_end_to_end(client, env):
    p = _program(client)
    assert client.post(f"/api/training/programs/{p['id']}/start").status_code == 202
    done = _wait(client, p["id"])
    run = done["rounds"][0]
    assert run["status"] == "completed", client.get(f"/api/training/runs/{run['id']}").json()["log"]
    assert done["skills"] == ["greetings", "math"]  # the lead teacher wrote the curriculum
    assert done["exam_questions"] == 4
    assert run["scores_before"] == {"greetings": 5.0, "math": 5.0} and run["avg_after"] == 5.0  # not retrained
    assert done["lessons"]["accepted"] == 5 and done["lessons"]["rejected"] == 3  # judge bar is 7
    train = client.get(f"/api/training/programs/{p['id']}/examples").json()
    assert not any(e["prompt"].startswith("exam ") for e in train)  # exam questions never leak into lessons
    data = Path(run["stats"]["dataset_dir"])
    rows = [json.loads(line) for line in (data / "train.jsonl").read_text().splitlines()]
    assert rows and rows[0]["messages"][-1]["role"] == "assistant"
    assert run["stats"]["train"] + run["stats"]["valid"] == 5
    assert done["status"] == "idle"
    dispatch = client.get(f"/api/dispatches/{run['dispatch_id']}").json()
    assert dispatch["state"] == "completed"
    assert any(r["event_type"] == "training.round" for r in client.get("/api/ledger").json())


def test_lora_rounds_continue_until_graduation(client, monkeypatch):
    monkeypatch.setattr(training, "_train_lora", fake_train)
    p = _program(client, method="lora", base_model="some/base", skills=["greetings"],
                 config={"examples_per_skill": 4, "exam_per_skill": 2, "max_rounds": 3, "target_score": 8, "review_batch": 5})
    client.post(f"/api/training/programs/{p['id']}/start")
    done = _wait(client, p["id"])
    assert done["status"] == "graduated" and done["best_score"] == 9.0
    assert done["current_model"] == "scripted-test-model"
    r = done["rounds"][0]
    assert r["avg_before"] == 5.0 and r["avg_after"] == 9.0 and len(done["rounds"]) == 1


def test_auto_continue_runs_more_rounds_focused_on_weak_skills(client):
    p = _program(client, skills=["greetings", "math"],
                 config={"examples_per_skill": 2, "exam_per_skill": 1, "max_rounds": 2, "auto_continue": True, "review_batch": 5})
    client.post(f"/api/training/programs/{p['id']}/start")
    end = time.time() + 10
    while time.time() < end:
        done = _wait(client, p["id"])
        if len(done["rounds"]) == 2 and done["rounds"][1]["status"] != "running":
            break
        time.sleep(0.05)
    assert [r["round"] for r in done["rounds"]] == [1, 2]
    assert done["rounds"][1]["focus"] == ["greetings", "math"]  # both below target
    assert done["rounds"][1]["scores_before"] == done["rounds"][0]["scores_after"]  # no repeat baseline
    assert done["status"] == "idle"  # max_rounds reached without graduating


def test_lora_without_mlx_fails_with_instructions(client, monkeypatch):
    from hub.mind import service as mind

    async def no_mlx():
        return False

    monkeypatch.setattr(mind, "mlx_available", no_mlx)
    p = _program(client, method="lora", base_model="some/base", skills=["greetings"])
    client.post(f"/api/training/programs/{p['id']}/start")
    done = _wait(client, p["id"])
    assert done["status"] == "failed" and "pip install mlx-lm" in done["rounds"][0]["error"]


def test_one_round_at_a_time_and_stop(client):
    STATE["slow"] = 0.2
    a = _program(client, name="A", skills=["greetings"])
    b = _program(client, name="B", skills=["greetings"])
    run_id = client.post(f"/api/training/programs/{a['id']}/start").json()["run_id"]
    assert client.post(f"/api/training/programs/{b['id']}/start").status_code == 409
    assert client.post(f"/api/training/runs/{run_id}/stop").json()["stopped"] is True
    done = _wait(client, a["id"])
    assert done["rounds"][0]["status"] == "cancelled" and done["status"] == "idle"
    assert done["config"]["auto_continue"] is False


def test_you_can_overrule_the_judge(client):
    p = _program(client, skills=["greetings"])
    client.post(f"/api/training/programs/{p['id']}/start")
    _wait(client, p["id"])
    rejected = client.get(f"/api/training/programs/{p['id']}/examples", params={"verdict": "rejected"}).json()[0]
    out = client.patch(f"/api/training/examples/{rejected['id']}", json={"verdict": "accepted"}).json()
    assert out["verdict"] == "accepted" and "overruled" in out["judge_note"]


def test_lessons_the_judge_skips_are_regraded_one_by_one(client, monkeypatch):
    async def lazy_judge(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        if purpose == "training:review":  # like small local judges: grades only the first of a batch
            return json.dumps({"grades": [{"example": 1, "score": 8, "note": "fine"}]})
        return await fake_complete(member, system, user, purpose=purpose)

    monkeypatch.setattr(training, "_complete", lazy_judge)
    p = _program(client, skills=["greetings"])
    client.post(f"/api/training/programs/{p['id']}/start")
    done = _wait(client, p["id"])
    assert done["lessons"] == {"accepted": 4, "rejected": 0, "pending": 0}


def test_too_few_lessons_skips_training_instead_of_failing(client, monkeypatch):
    async def harsh_judge(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        if purpose == "training:review":
            n = user.count("### Example")
            return json.dumps({"grades": [{"example": i + 1, "score": 1} for i in range(n)]})
        return await fake_complete(member, system, user, purpose=purpose)

    monkeypatch.setattr(training, "_complete", harsh_judge)
    p = _program(client, skills=["greetings"])
    client.post(f"/api/training/programs/{p['id']}/start")
    run = _wait(client, p["id"])["rounds"][0]
    assert run["status"] == "completed" and "accepted lessons" in run["stats"]["skipped_training"]


_REAL_CHECK = training.ollama_import.check_architecture


@pytest.fixture(autouse=True)
def _offline_architecture_check(monkeypatch):
    async def ok(base):  # noqa: ANN001
        return True, "importable (test)"

    monkeypatch.setattr(training.ollama_import, "check_architecture", ok)


def test_lora_round_refuses_a_base_ollama_cannot_import(client, monkeypatch):
    async def no(base):  # noqa: ANN001
        return False, "Ollama cannot import fine-tuned Qwen2 / Qwen2.5 models"

    monkeypatch.setattr(training.ollama_import, "check_architecture", no)
    called = []
    monkeypatch.setattr(training, "_train_lora", lambda *a, **k: called.append(1))
    p = _program(client, method="lora", base_model="mlx-community/Qwen2.5-7B-Instruct-4bit", skills=["greetings"])
    client.post(f"/api/training/programs/{p['id']}/start")
    run = _wait(client, p["id"])["rounds"][0]
    assert run["status"] == "failed" and "Qwen2.5" in run["error"] and not called
    assert run["stats"].get("lessons_written") is None  # failed before any teacher was asked


def test_architecture_check_reads_local_config(tmp_path):
    import asyncio

    from hub.training import ollama_import as oi

    (tmp_path / "q2").mkdir(); (tmp_path / "q3").mkdir()
    (tmp_path / "q2" / "config.json").write_text(json.dumps({"architectures": ["Qwen2ForCausalLM"]}))
    (tmp_path / "q3" / "config.json").write_text(json.dumps({"architectures": ["Qwen3ForCausalLM"]}))
    assert asyncio.run(_REAL_CHECK(str(tmp_path / "q2")))[0] is False
    assert asyncio.run(_REAL_CHECK(str(tmp_path / "q3")))[0] is True
    assert asyncio.run(_REAL_CHECK(str(tmp_path / "missing")))[0] is None
    assert oi.ollama_tag("Support Bot!", 2) == "support-bot:r2"
    assert oi.strip_ansi("\x1b[1;32m2.216\x1b[0m") == "2.216"


def test_presets_flag_importable_families(client):
    flags = client.get("/api/training/presets").json()["ollama_importable"]
    assert flags["qwen3:8b"] is True and flags["qwen2.5:7b"] is False


def test_a_fine_tune_that_scores_lower_is_not_kept(client, monkeypatch):
    async def worse_after_training(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        if purpose == "training:exam_grade":
            return json.dumps({"score": 3 if STATE["trained"] else 6, "note": "graded"})
        return await fake_complete(member, system, user, purpose=purpose)

    monkeypatch.setattr(training, "_complete", worse_after_training)
    monkeypatch.setattr(training, "_train_lora", fake_train)
    p = _program(client, method="lora", base_model="some/base", skills=["greetings"],
                 config={"examples_per_skill": 4, "exam_per_skill": 1, "max_rounds": 2, "auto_continue": True, "review_batch": 5})
    client.post(f"/api/training/programs/{p['id']}/start")
    end = time.time() + 10
    while time.time() < end:
        done = _wait(client, p["id"])
        if len(done["rounds"]) == 2 and done["rounds"][1]["status"] != "running":
            break
        time.sleep(0.05)
    r1, r2 = done["rounds"]
    assert r1["avg_after"] == 3.0 and r1["stats"]["promoted"] is False
    assert done["current_model"] is None and done["best_score"] == 6.0  # still the original trainee
    assert r2["scores_before"] == r1["scores_before"]  # round 2 starts from the model that was kept


def test_review_prompt_has_a_slot_per_lesson_and_asks_for_a_check():
    rows = [("math", f"q{i}", f"a{i}") for i in range(3)]
    p = training.review_prompt("teach maths", rows)
    assert p.count('"example": ') == 3 and '"example": 3' in p and "exactly 3 grades" in p
    assert '"check"' in p and "work out the correct answer yourself" in p
    one = training.review_prompt("teach maths", rows[:1])
    assert one.count('"example": ') == 1 and "exactly 1 grade," in one


def test_a_lesson_the_judge_checked_as_wrong_is_never_kept():
    out = {"grades": [{"example": 1, "check": "42", "correct": False, "score": 9},
                      {"example": 2, "check": "7", "correct": "false", "score": 8},
                      {"example": 3, "check": "5", "correct": True, "score": 9}]}
    g = training.parse_review(out, 3)
    assert g[0][0] == 3.0 and g[1][0] == 3.0 and g[2][0] == 9.0


def test_by_default_the_judge_solves_each_lesson_then_grades_it_against_its_own_answer(client, monkeypatch):
    calls = []

    async def solving_judge(member, system, user, *, purpose, json_mode=False, temperature=0.4):  # noqa: ANN001
        if purpose == "training:review_solve":
            calls.append(("solve", user))
            assert "answer" not in user  # the judge answers blind: the lesson's response is not shown
            return "the right answer"
        if purpose == "training:review":
            calls.append(("grade", user))
            assert "REFERENCE ANSWER:\nthe right answer" in user
            return json.dumps({"score": 2 if " 0 " in user else 9, "note": "compared"})
        return await fake_complete(member, system, user, purpose=purpose)

    monkeypatch.setattr(training, "_complete", solving_judge)
    p = _program(client, skills=["greetings"], config={"examples_per_skill": 4, "exam_per_skill": 2, "max_rounds": 1})
    client.post(f"/api/training/programs/{p['id']}/start")
    done = _wait(client, p["id"])
    solves = [c for c in calls if c[0] == "solve"]
    grades = [c for c in calls if c[0] == "grade"]
    assert solves and len(solves) == len(grades)
    assert done["lessons"]["accepted"] + done["lessons"]["rejected"] == len(grades)
    assert done["lessons"]["rejected"] >= 1  # the lesson graded 2 against the reference is not kept
