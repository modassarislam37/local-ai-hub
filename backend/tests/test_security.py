from __future__ import annotations

import asyncio
import os
from pathlib import Path

import pytest

from hub.database.models import Agent, ToolDefinition
from hub.governance import policy
from hub.governance.paths import ApprovedDir, PermissionDenied, resolve_path, validate_approved_dir
from hub.tools.base import ToolContext
from hub.tools.command import RunCommand
from hub.tools.registry import prepare


@pytest.fixture
def sandbox(tmp_path: Path):
    root = tmp_path / "root"
    root.mkdir()
    (root / "a.txt").write_text("a")
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    os.symlink(outside, root / "link.txt")
    os.symlink(tmp_path, root / "dirlink")
    dirs = [ApprovedDir(Path(os.path.realpath(root)), "read")]
    return root, outside, dirs


def test_paths_inside_allowed(sandbox):
    root, _, dirs = sandbox
    assert resolve_path(str(root / "a.txt"), dirs).name == "a.txt"
    assert resolve_path("a.txt", dirs).name == "a.txt"  # relative to first approved dir


@pytest.mark.parametrize("bad", ["../outside.txt", "/etc/passwd", "~/.ssh/id_rsa", "link.txt",
                                 "dirlink/outside.txt", "a.txt\x00.png", "", "   "])
def test_paths_escape_blocked(sandbox, bad):
    _, _, dirs = sandbox
    with pytest.raises(PermissionDenied):
        resolve_path(bad, dirs)


def test_write_needs_readwrite(sandbox):
    root, _, dirs = sandbox
    with pytest.raises(PermissionDenied, match="read-only"):
        resolve_path(str(root / "new.txt"), dirs, write=True)


def test_no_dirs_means_no_access(sandbox):
    with pytest.raises(PermissionDenied):
        resolve_path("/tmp", [])


@pytest.mark.parametrize("bad", ["/", "/etc", "/usr", str(Path.home()), "relative/path",
                                 "/definitely/not/here"])
def test_cannot_approve_dangerous_dirs(bad):
    with pytest.raises(ValueError):
        validate_approved_dir(bad)


def _ctx(dirs, cmds=("ls", "echo", "head")):
    return ToolContext(agent_id=None, task_id=None, directories=dirs, allowed_commands=set(cmds),
                       limits={"tool_timeout_seconds": 5, "command_output_limit": 1000})


@pytest.mark.parametrize("argv,reason", [
    (["rm", "-rf", "/"], "not allowlisted"),
    (["/bin/ls"], "not allowlisted"),
    (["bash", "-c", "ls"], "not allowlisted"),
    (["head", "/etc/passwd"], "outside approved"),
    (["head", "../outside.txt"], "outside approved"),
    (["ls", "--color=/etc"], "outside approved"),
])
def test_command_restrictions(sandbox, argv, reason):
    _, _, dirs = sandbox
    p = prepare("run_command", {"argv": argv}, _ctx(dirs))
    assert p.status == "denied" and reason in p.error


def test_command_runs_without_shell(sandbox):
    root, _, dirs = sandbox
    tool = RunCommand()
    args = tool.Args(argv=["echo", "hi; rm -rf / $(whoami)"])
    out = asyncio.run(tool.run(args, _ctx(dirs)))
    assert out["exit_code"] == 0 and out["stdout"].strip() == "hi; rm -rf / $(whoami)"
    assert out["cwd"] == str(dirs[0].path)


def test_unknown_and_extra_args_rejected(sandbox):
    _, _, dirs = sandbox
    assert prepare("nope", {}, _ctx(dirs)).status == "invalid"
    p = prepare("read_file", {"path": "a.txt", "evil": True}, _ctx(dirs))
    assert p.status == "invalid" and "evil" in p.error
    assert prepare("read_file", "a.txt", _ctx(dirs)).status == "invalid"  # type: ignore[arg-type]


def _tool(name="read_file", risk="low", enabled=True):
    return ToolDefinition(name=name, description="", risk_level=risk, enabled=enabled)


@pytest.mark.parametrize("mode,risk,pre,expected", [
    ("supervised", "low", [], policy.APPROVAL),
    ("supervised", "low", ["read_file"], policy.APPROVAL),
    ("controlled", "low", [], policy.ALLOW),
    ("controlled", "medium", [], policy.APPROVAL),
    ("controlled", "medium", ["read_file"], policy.ALLOW),
    ("controlled", "high", ["read_file"], policy.APPROVAL),
    ("restricted", "low", [], policy.DENY),
    ("restricted", "high", ["read_file"], policy.ALLOW),
])
def test_policy_matrix(mode, risk, pre, expected):
    agent = Agent(name="a", tools=["read_file"], preapproved_tools=pre)
    assert policy.decide(None, agent, _tool(risk=risk), mode).outcome == expected  # type: ignore[arg-type]


def test_policy_denies_unassigned_or_disabled_tools():
    agent = Agent(name="a", tools=["list_directory"], preapproved_tools=[])
    assert policy.decide(None, agent, _tool(), "controlled").outcome == policy.DENY  # type: ignore[arg-type]
    agent.tools = ["read_file"]
    assert policy.decide(None, agent, _tool(enabled=False), "controlled").outcome == policy.DENY  # type: ignore[arg-type]
    assert policy.decide(None, agent, None, "controlled").outcome == policy.DENY  # type: ignore[arg-type]


def test_api_security_headers(client):
    assert client.get("/api/health", headers={"host": "evil.example.com"}).status_code == 400
    r = client.post("/api/memory", json={"content": "x"}, headers={"origin": "https://evil.example.com"})
    assert r.status_code == 403
    assert client.post("/api/memory", json={"content": "x", "bogus": 1}).status_code == 422
    assert client.post("/api/permissions/commands", json={"command": "rm; ls"}).status_code == 422


def test_own_origin_allowed_on_custom_port(env, monkeypatch):
    from tests.conftest import running_app
    monkeypatch.setenv("HUB_PORT", "8798")
    with running_app() as client:
        ok = client.post("/api/memory", json={"content": "x"}, headers={"origin": "http://127.0.0.1:8798"})
        assert ok.status_code == 201
        with client.websocket_connect("/ws", headers={"origin": "http://127.0.0.1:8798"}) as ws:
            client.post("/api/memory", json={"content": "y"})
            assert ws.receive_json()["type"] in ("memory.created", "log.created")
        bad = client.post("/api/memory", json={"content": "x"}, headers={"origin": "http://127.0.0.1:9999"})
        assert bad.status_code == 403
