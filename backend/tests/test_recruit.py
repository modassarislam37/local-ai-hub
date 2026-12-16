"""Recruitment room: personalities compile into prompts; interview, hire and retrain."""
from __future__ import annotations

from hub.providers import test_provider
from hub.recruit.service import Persona, compile_prompt, temperature_for

SUNNY = {"name": "Sunny", "avatar": "🌞", "role": "Customer support specialist", "tagline": "Here to help.",
         "traits": {"warmth": 95, "humor": 10, "formality": 50, "creativity": 100, "bogus": 99},
         "tone_words": ["friendly"], "language": "Spanish", "expertise": ["Refunds"],
         "do": ["Confirm the fix"], "dont": ["Invent prices"], "greeting": "¡Hola!",
         "examples": [{"user": "Where is my order?", "agent": "Let me check that for you right away!"}]}


def test_compile_prompt():
    p = Persona.model_validate(SUNNY)
    s = compile_prompt(p)
    assert s.startswith("You are Sunny, Customer support specialist. Here to help.")
    assert "Very warm, caring" in s and "Completely serious" in s
    assert "formal" not in s.split("## Personality")[1].split("##")[0].lower()  # 50 = neutral, not mentioned
    assert "Always reply in Spanish." in s and "- Invent prices" in s.split("## Never")[1]
    assert "Sunny: Let me check that for you right away!" in s
    assert "bogus" not in s and "never claim to be human" in s
    assert temperature_for(p) == 1.0 and temperature_for(Persona(name="x")) == 0.55


def test_templates_and_preview(client):
    t = client.get("/api/recruit/templates").json()
    assert {x["id"] for x in t["templates"]} >= {"support", "coder", "blank"} and len(t["traits"]) == 8
    for tpl in t["templates"]:
        assert client.post("/api/recruit/preview", json=tpl["persona"]).status_code == 200


def test_interview_hire_and_retrain(client):
    test_provider.queue_responses("¡Hola! Soy Sunny.")
    r = client.post("/api/recruit/interview", json={"persona": SUNNY, "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 200 and r.json()["reply"] == "¡Hola! Soy Sunny."
    system = test_provider.calls[-1][0]
    assert system.role == "system" and "You are Sunny" in system.content
    assert client.get("/api/agents").json()[-1]["name"] != "Sunny"  # interviews save nothing

    r = client.post("/api/recruit/hire", json={"persona": SUNNY, "create_api": True})
    assert r.status_code == 201, r.text
    agent, key = r.json()["agent"], r.json()["key"]
    assert agent["persona"]["avatar"] == "🌞" and agent["temperature"] == 1.0 and agent["tools"] == []
    assert client.post("/api/recruit/hire", json={"persona": SUNNY}).status_code == 409

    test_provider.queue_responses("Claro.")
    out = client.post("/v1/respond", headers={"Authorization": f"Bearer {key}"}, json={"input": "refund?"})
    assert out.json()["output"] == "Claro."
    assert "You are Sunny" in test_provider.calls[-1][0].content  # the API answers in character

    changed = {**SUNNY, "name": "Sunny", "language": "French"}
    r = client.put(f"/api/recruit/agents/{agent['id']}", json={"persona": changed})
    assert r.status_code == 200 and "Always reply in French." in r.json()["agent"]["system_prompt"]
    test_provider.queue_responses("Bien sûr.")
    client.post("/v1/respond", headers={"Authorization": f"Bearer {key}"}, json={"input": "again"})
    assert "Always reply in French." in test_provider.calls[-1][0].content  # same API, new personality

    bad = client.post("/api/recruit/hire", json={"persona": {**SUNNY, "name": "Ghost"}, "model_name": "nope-model"})
    assert bad.status_code == 422
