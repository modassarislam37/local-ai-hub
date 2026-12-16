"""Personal subscription APIs through the official CLIs (faked here: tests never use a real subscription)."""
from __future__ import annotations

import json
import os
import stat

import pytest

from hub.providers import subscription
from hub.tools import cli_agents

PW = "correct horse battery"

FAKE_CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
home = os.environ["HOME"]
if a[:2] == ["auth", "status"]:
    print(json.dumps({"loggedIn": not os.path.exists(home + "/logged_out"), "authMethod": "claude.ai"})); sys.exit(0)
prompt = sys.stdin.read()
system = open(a[a.index("--system-prompt-file") + 1]).read() if "--system-prompt-file" in a else ""
calls = home + "/claude_calls.jsonl"
open(calls, "a").write(json.dumps({"argv": a, "prompt": prompt, "system": system, "cwd": os.getcwd(),
                                   "has_api_key": "ANTHROPIC_API_KEY" in os.environ}) + "\n")
if os.path.exists(home + "/at_limit"):
    print(json.dumps({"type": "result", "is_error": True, "result": "Claude AI usage limit reached|1760000000"})); sys.exit(1)
print(json.dumps({"type": "result", "is_error": False, "result": "claude: " + prompt.splitlines()[-1],
                  "usage": {"input_tokens": 5, "output_tokens": 3}}))
"""


@pytest.fixture
def fake_claude(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    impl = bin_dir / "claude.py"
    impl.write_text(FAKE_CLAUDE)
    p = bin_dir / "claude"
    p.write_text(f'#!/bin/sh\nexec "{os.sys.executable}" "{impl}" "$@"\n')
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(cli_agents, "SEARCH_PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    subscription._recent.clear()
    from hub.gateway import keys
    keys.limiter = keys.RateLimiter()  # per-minute counters are per key id, which repeats across tests
    return home


def _calls(home):
    f = home / "claude_calls.jsonl"
    return [json.loads(line) for line in f.read_text().splitlines()] if f.exists() else []


def _ask(client, key, text, session="s1"):
    return client.post("/v1/respond", headers={"Authorization": f"Bearer {key}"},
                       json={"input": text, "session_id": session})


def test_connect_requires_account_and_signed_in_cli(client, fake_claude):
    assert client.post("/api/subscriptions/claude/connect").status_code == 403  # no account yet
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    (fake_claude / "logged_out").touch()
    r = client.post("/api/subscriptions/claude/connect")
    assert r.status_code == 409 and "not signed in" in r.json()["detail"]
    st = {s["cli"]: s for s in client.get("/api/subscriptions").json()}
    assert st["claude"]["installed"] and not st["claude"]["connected"] and not st["codex"]["installed"]
    assert client.post("/api/subscriptions/codex/connect").status_code == 409  # codex not installed


def test_personal_api_round_trip(client, fake_claude):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    r = client.post("/api/subscriptions/claude/connect")
    assert r.status_code == 201, r.text
    body = r.json()
    key = body["key"]
    assert body["api"]["agent_name"] == "Claude (subscription)" and body["mine"] and body["status"] == "online"
    assert "claude-subscription-opus" in body["models"]

    out = _ask(client, key, "What is 2+2?")
    assert out.status_code == 200, out.text
    assert out.json()["output"] == "claude: What is 2+2?"
    call = _calls(fake_claude)[-1]
    assert not call["has_api_key"]  # the subscription is used, never an API key
    assert call["argv"][call["argv"].index("--tools") + 1] == ""  # chat only: no tools
    assert "--strict-mcp-config" in call["argv"] and "--no-session-persistence" in call["argv"]
    assert call["cwd"].endswith("subscription-sandbox/claude")
    assert "personal Local AI Hub API" in call["system"]

    # second turn of the same session: the earlier exchange is sent along as a transcript
    _ask(client, key, "And times 3?")
    p = _calls(fake_claude)[-1]["prompt"]
    assert "User: What is 2+2?" in p and "Assistant: claude: What is 2+2?" in p and p.rstrip().endswith("only the reply.")

    # the subscription is never picked automatically for other callers
    other = client.post("/api/api-keys", json={"name": "plain", "allow_cloud": True}).json()["key"]
    models = client.get("/v1/models", headers={"Authorization": f"Bearer {other}"}).json()["data"]
    assert any(m["id"] == "claude-subscription" for m in models)  # same owner: visible
    st = client.get("/api/subscriptions").json()[0]
    assert st["mine"] and len(st["apis"]) == 1


def test_other_accounts_cannot_use_it(client, fake_claude):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    client.post("/api/auth/users", json={"username": "mate", "password": PW})
    client.post("/api/subscriptions/claude/connect")
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "mate", "password": PW})
    assert client.post("/api/subscriptions/claude/connect").status_code == 409  # owned by someone else
    agents = {a["name"]: a["id"] for a in client.get("/api/agents").json()}
    k = client.post(f"/api/api-keys/connect-agent/{agents['Claude (subscription)']}",
                    json={"allow_cloud": True}).json()["key"]
    r = _ask(client, k, "hi")
    assert r.status_code == 403 and "personal subscription" in r.text
    direct = client.post("/api/api-keys", json={"name": "m", "allow_cloud": True}).json()["key"]
    models = client.get("/v1/models", headers={"Authorization": f"Bearer {direct}"}).json()["data"]
    assert not any(m["id"].startswith("claude-subscription") for m in models)
    r = client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {direct}"},
                    json={"model": "claude-subscription", "messages": [{"role": "user", "content": "hi"}]})
    assert r.status_code == 403
    assert all("Reply with exactly the word OK" in c["prompt"] for c in _calls(fake_claude))  # only the owner's test
    assert client.delete("/api/subscriptions/claude").status_code == 403


def test_limit_reached_falls_back_to_local_model(client, fake_claude):
    from hub.providers import test_provider
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    r = client.post("/api/subscriptions/claude/connect", json={"fallback_model": "scripted-test-model"})
    assert r.status_code == 201, r.text
    key = r.json()["key"]
    (fake_claude / "at_limit").touch()
    test_provider.queue_responses("local answer")
    out = _ask(client, key, "hello")
    assert out.status_code == 200 and out.json()["output"] == "local answer"
    logs = json.dumps(client.get("/api/logs?category=model").json())
    assert "usage limit was reached" in logs


def test_hourly_cap(client, fake_claude):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    client.patch("/api/settings", json={"values": {"subscription_max_per_hour": 3}})
    key = client.post("/api/subscriptions/claude/connect").json()["key"]  # its test message is request 1
    assert _ask(client, key, "a").status_code == 200
    assert _ask(client, key, "b").status_code == 200
    r = _ask(client, key, "c")
    assert r.status_code >= 400 and "per hour" in r.text


def test_command_center_connects_subscription(client, fake_claude):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    plan = client.post("/api/commands/plan", json={"text": "/connect-claude"}).json()
    a = plan["actions"][0]
    r = client.post("/api/commands/run", json={"command": a["command"], "args": a["args"]}).json()
    assert r["ok"] and r["key"].startswith("lah_") and "Personal use only" in r["message"]


FAKE_GENERIC = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
name = os.path.basename(sys.argv[0]).removesuffix(".py")
stdin = "" if sys.stdin.isatty() else sys.stdin.read()
open(os.environ["HOME"] + f"/{name}_calls.jsonl", "a").write(json.dumps({"argv": a, "stdin": stdin}) + "\n")
msg = (stdin or next((x.split("=", 1)[1] for x in a if x.startswith("--prompt=")), "")).strip().splitlines()[-1]
if name == "gemini":
    print("Approval mode notice line")
    print(json.dumps({"response": "gemini: " + msg, "stats": {}}))
elif name == "qwen":
    print(json.dumps([{"type": "system"}, {"type": "result", "is_error": False, "result": "qwen: " + msg}]))
elif name == "copilot":
    print("copilot: " + msg)
else:
    print(json.dumps({"data": {"text": name + ": " + msg}}))
"""


@pytest.fixture
def fake_agents(tmp_path, monkeypatch, fake_claude):
    bin_dir = tmp_path / "bin"
    for name in ("gemini", "qwen", "copilot", "myagent"):
        impl = bin_dir / f"{name}.py"
        impl.write_text(FAKE_GENERIC)
        p = bin_dir / name
        p.write_text(f'#!/bin/sh\nexec "{os.sys.executable}" "{impl}" "$@"\n')
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    return fake_claude


def _gen_calls(home, name):
    return [json.loads(line) for line in (home / f"{name}_calls.jsonl").read_text().splitlines()]


@pytest.mark.parametrize("agent,model", [("gemini", "gemini-cli"), ("qwen", "qwen-code"), ("copilot", "copilot-cli")])
def test_builtin_agents(client, fake_agents, agent, model):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    st = {s["id"]: s for s in client.get("/api/subscriptions").json()}
    assert st[agent]["installed"] and model in st[agent]["models"]
    r = client.post(f"/api/subscriptions/{agent}/connect")
    assert r.status_code == 201, r.text
    out = _ask(client, r.json()["key"], "ping")
    assert out.status_code == 200, out.text
    assert out.json()["output"].endswith("ping")
    call = _gen_calls(fake_agents, agent)[-1]
    if agent in ("gemini", "qwen"):
        assert call["argv"][call["argv"].index("--approval-mode") + 1] == "plan" and "ping" in call["stdin"]
        assert ("--skip-trust" in call["argv"]) == (agent == "gemini")
    else:
        assert not any(a.startswith("--allow") or a == "--yolo" for a in call["argv"])


def test_custom_agent(client, fake_agents):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    cfg = {"id": "myagent", "label": "My Agent", "binary": "myagent", "args": ["run", "--json"],
           "output": "json", "json_field": "data.text"}
    assert client.post("/api/subscriptions/custom", json=cfg).status_code == 201
    assert client.patch("/api/settings", json={"values": {"custom_cli_agents": []}}).status_code == 422
    r = client.post("/api/subscriptions/myagent/connect")
    assert r.status_code == 201, r.text
    assert _ask(client, r.json()["key"], "hello there").json()["output"] == "myagent: hello there"
    assert _gen_calls(fake_agents, "myagent")[-1]["argv"] == ["run", "--json"]
    assert client.delete("/api/subscriptions/custom/myagent").status_code == 409  # still connected
    client.delete("/api/subscriptions/myagent")
    assert client.delete("/api/subscriptions/custom/myagent").status_code == 204


def test_failed_test_message_blocks_connect(client, fake_agents):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    cfg = {"id": "broken", "label": "Broken", "binary": "myagent", "output": "json", "json_field": "nope"}
    client.post("/api/subscriptions/custom", json=cfg)
    r = client.post("/api/subscriptions/broken/connect")
    assert r.status_code == 409 and "did not answer" in r.json()["detail"]
    assert not client.get("/api/api-keys").json()


FAKE_NPM = r"""#!/usr/bin/env python3
import os, sys, json
open(os.environ["HOME"] + "/npm_calls.jsonl", "a").write(json.dumps(sys.argv[1:]) + "\n")
print("added 1 package in 2s")
"""

FAKE_LOGIN = r"""#!/usr/bin/env python3
print("Open https://auth.openai.com/oauth/authorize?x=1 and enter code ABCD-1234")
"""

FAKE_GEMINI_LOGIN = r"""#!/usr/bin/env python3
import json, os, sys
home = os.environ["HOME"]
settings = json.load(open(home + "/.gemini/settings.json"))
assert settings["security"]["auth"]["selectedType"] == "oauth-personal", settings
answer = sys.stdin.readline().strip()
print("Opening authentication page in your browser. Do you want to continue? [Y/n]: ", flush=True)
if answer != "y":
    sys.exit(1)
print("Otherwise navigate to:\n\nhttps://accounts.google.com/o/oauth2/v2/auth?client_id=x\n\nWaiting for authentication...")
print("OK")
"""


def _wait_job(client, job_id):
    import time
    for _ in range(100):
        j = client.get(f"/api/subscriptions/jobs/{job_id}").json()
        if j["status"] != "running":
            return j
        time.sleep(0.05)
    raise AssertionError("job did not finish")


def _install_fake(bin_dir, name, body):
    impl = bin_dir / f"{name}.py"
    impl.write_text(body)
    p = bin_dir / name
    p.write_text(f'#!/bin/sh\nexec "{os.sys.executable}" "{impl}" "$@"\n')
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


def test_install_and_sign_in_from_dashboard(client, fake_claude, tmp_path):
    bin_dir = tmp_path / "bin"
    _install_fake(bin_dir, "npm", FAKE_NPM)
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    st = {s["id"]: s for s in client.get("/api/subscriptions").json()}
    assert st["gemini"]["can_install"] and not st["gemini"]["can_login"] and not st["qwen"]["can_login"]
    assert "aistudio" in st["gemini"]["login_help"] and st["qwen"]["login_help"]

    j = client.post("/api/subscriptions/gemini/install").json()
    j = _wait_job(client, j["id"])
    assert j["status"] == "succeeded" and "added 1 package" in j["log"]
    assert json.loads((fake_claude / "npm_calls.jsonl").read_text().splitlines()[-1]) == \
        ["install", "-g", "@google/gemini-cli"]

    _install_fake(bin_dir, "codex", FAKE_LOGIN)
    j = _wait_job(client, client.post("/api/subscriptions/codex/login").json()["id"])
    assert j["status"] == "succeeded", j
    assert j["urls"] == ["https://auth.openai.com/oauth/authorize?x=1"] and j["codes"] == ["ABCD-1234"]
    _install_fake(bin_dir, "gemini", FAKE_LOGIN)
    r = client.post("/api/subscriptions/gemini/login")
    assert r.status_code == 409 and "aistudio" in r.json()["detail"]
    assert client.post("/api/subscriptions/qwen/login").status_code == 409


def test_gemini_personal_account_message():
    from hub.providers.base import ProviderError
    from hub.providers.subscription import _gemini_parse
    with pytest.raises(ProviderError, match="free Gemini API key"):
        _gemini_parse(1, "", "This client is no longer supported for Gemini Code Assist for individuals.", None)


def test_gemini_login_respects_other_auth_choice(fake_claude):
    from hub.providers import agent_setup
    (fake_claude / ".gemini").mkdir()
    (fake_claude / ".gemini/settings.json").write_text('{"security": {"auth": {"selectedType": "gemini-api-key"}}, "theme": "x"}')
    assert agent_setup._gemini_google_login() is None
    data = json.loads((fake_claude / ".gemini/settings.json").read_text())
    assert data["security"]["auth"]["selectedType"] == "gemini-api-key" and data["theme"] == "x"


def test_setup_is_admin_only(client, fake_claude):
    client.post("/api/auth/setup", json={"username": "owner", "password": PW})
    client.post("/api/auth/users", json={"username": "mate", "password": PW})
    client.post("/api/auth/logout")
    client.post("/api/auth/login", json={"username": "mate", "password": PW})
    assert client.post("/api/subscriptions/gemini/install").status_code == 403
    assert client.post("/api/subscriptions/claude/login").status_code == 403
