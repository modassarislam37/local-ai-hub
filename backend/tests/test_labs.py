"""Labs: roster import, recruit / fire / rehire, and the mission protocol."""
from __future__ import annotations

import time

from hub.providers import test_provider


def _wait(client, mid):
    for _ in range(200):
        m = client.get(f"/api/labs/missions/{mid}").json()
        if m["status"] not in ("queued", "running"):
            return m
        time.sleep(0.05)
    raise AssertionError("mission did not finish")


def test_mighty_lab_recruit_fire_rehire(client):
    lab = client.post("/api/labs", json={"template": "mighty"}).json()
    assert lab["active"] == 49 and lab["departments"] == 12
    members = {m["title"]: m for m in lab["members"]}
    arch = members["Chief Architect"]
    assert arch["role"] == "lead" and members["Privacy Hacker"]["role"] == "red_team"
    lid = lab["id"]
    r = client.post(f"/api/labs/{lid}/members/{arch['id']}/fire", json={"reason": "testing"}).json()
    assert r["status"] == "fired" and r["agent_enabled"] is False and r["fire_reason"] == "testing"
    assert client.get(f"/api/labs/{lid}").json()["active"] == 48
    assert client.post(f"/api/labs/{lid}/members/{arch['id']}/rehire").json()["agent_enabled"] is True
    tester = members["Functional Tester"]
    r = client.post(f"/api/labs/{lid}/members/{tester['id']}/fire", json={"delete_agent": True}).json()
    assert r["agent_id"] is None
    r = client.post(f"/api/labs/{lid}/members/{tester['id']}/rehire").json()
    assert r["agent_id"] and r["status"] == "active"
    new = client.post(f"/api/labs/{lid}/members", json={"title": "Growth Hacker", "department": "Marketing",
                                                        "charter": "growth experiments"}).json()
    assert new["number"] == 50 and new["agent_name"].startswith("Growth Hacker")


def test_mission_protocol(client):
    lab = client.post("/api/labs", json={"template": "starter"}).json()
    m = client.post(f"/api/labs/{lab['id']}/missions", json={"title": "Plan", "brief": "Plan a todo app",
                                                             "mode": "full"}).json()
    done = _wait(client, m["id"])
    assert done["status"] == "completed", done
    phases = [a["phase"] for a in done["artifacts"]]
    assert phases.count("independent") == 5 and phases.count("review") == 5 and phases.count("redteam") == 1
    assert phases[0] == "mandate" and phases[-1] == "final" and done["final_report"]
    by_id = {a["id"]: a for a in done["artifacts"]}
    for r in (a for a in done["artifacts"] if a["phase"] == "review"):
        assert r["author"] != by_id[r["reviews_id"]]["author"]  # never self-review
    # Independent-phase prompts end with this line; later prompts (draft, final) quote echoed artefacts that
    # contain the independent instructions, so matching on "contains" would wrongly include them.
    indep = [c for c in test_provider.calls
             if c[-1].content.endswith("You cannot see colleagues' work. Start with a one-line headline. Max 220 words.")]
    assert len(indep) == 5
    assert all("ARTEFACT BOARD" not in c[-1].content for c in indep)  # isolated context
