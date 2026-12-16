"""claude_code / codex tools, using fake CLIs (the real ones need a signed-in subscription)."""
from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest

from hub.governance.paths import ApprovedDir
from hub.tools import cli_agents, registry
from hub.tools.base import ToolContext

FAKE_CLAUDE = r"""#!/usr/bin/env python3
import json, os, sys
prompt = sys.stdin.read()
json.dump({"argv": sys.argv[1:], "prompt": prompt, "cwd": os.getcwd(),
           "has_api_key": "ANTHROPIC_API_KEY" in os.environ}, open(os.environ["HOME"] + "/claude_call.json", "w"))
print(json.dumps({"type": "result", "is_error": False, "result": "done: " + prompt, "num_turns": 2}))
"""

FAKE_CODEX = r"""#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
prompt = sys.stdin.read()
json.dump({"argv": a, "prompt": prompt, "has_api_key": "OPENAI_API_KEY" in os.environ},
          open(os.environ["HOME"] + "/codex_call.json", "w"))
open(a[a.index("--output-last-message") + 1], "w").write("codex says: " + prompt)
print("progress log")
"""


@pytest.fixture
def fake_cli(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("claude", FAKE_CLAUDE), ("codex", FAKE_CODEX)):
        impl = bin_dir / f"{name}.py"
        impl.write_text(body)
        p = bin_dir / name  # shell wrapper: the venv path contains a space, which shebangs can't hold
        p.write_text(f'#!/bin/sh\nexec "{os.sys.executable}" "{impl}" "$@"\n')
        p.chmod(p.stat().st_mode | stat.S_IEXEC)
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(cli_agents, "SEARCH_PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak")
    ctx = ToolContext(agent_id=None, task_id=None, directories=[ApprovedDir(work.resolve(), "readwrite")],
                      allowed_commands=set(), limits={"command_output_limit": 20000, "tool_timeout_seconds": 30})
    return {"home": home, "work": work, "ctx": ctx, "tmp": tmp_path}


async def _exec(name, args, ctx):
    p = registry.prepare(name, args, ctx)
    assert p.status == "ok", p.error
    return await registry.execute(p, ctx, decision="test")


async def test_claude_code_read_only_by_default(env, fake_cli):
    from hub.database.session import init_engine, run_migrations
    init_engine(); run_migrations()
    o = await _exec("claude_code", {"prompt": "--dangerous looking prompt", "workdir": str(fake_cli["work"])},
                    fake_cli["ctx"])
    assert o.status == "succeeded" and o.verification["passed"], o.error
    assert o.result["result"] == "done: --dangerous looking prompt"
    call = json.loads((fake_cli["home"] / "claude_call.json").read_text())
    assert call["prompt"] == "--dangerous looking prompt"  # via stdin, never parsed as a flag
    assert call["argv"][call["argv"].index("--permission-mode") + 1] == "plan"
    assert "bypassPermissions" not in call["argv"] and "--bare" not in call["argv"]
    assert not call["has_api_key"]  # subscription is used, not API billing
    assert Path(call["cwd"]).resolve() == fake_cli["work"].resolve()

    await _exec("claude_code", {"prompt": "edit", "workdir": str(fake_cli["work"]), "allow_edits": True,
                                "model": "sonnet"}, fake_cli["ctx"])
    argv = json.loads((fake_cli["home"] / "claude_call.json").read_text())["argv"]
    assert argv[argv.index("--permission-mode") + 1] == "acceptEdits" and "sonnet" in argv


async def test_codex_sandbox_and_last_message(env, fake_cli):
    from hub.database.session import init_engine, run_migrations
    init_engine(); run_migrations()
    o = await _exec("codex", {"prompt": "explain", "workdir": str(fake_cli["work"])}, fake_cli["ctx"])
    assert o.status == "succeeded" and o.result["result"] == "codex says: explain"
    call = json.loads((fake_cli["home"] / "codex_call.json").read_text())
    assert call["argv"][call["argv"].index("--sandbox") + 1] == "read-only"
    assert call["argv"][-1] == "-" and not call["has_api_key"]
    await _exec("codex", {"prompt": "fix", "workdir": str(fake_cli["work"]), "allow_edits": True}, fake_cli["ctx"])
    argv = json.loads((fake_cli["home"] / "codex_call.json").read_text())["argv"]
    assert argv[argv.index("--sandbox") + 1] == "workspace-write"


def test_cli_tools_are_governed(fake_cli, monkeypatch):
    ctx = fake_cli["ctx"]
    outside = fake_cli["tmp"]
    assert registry.prepare("claude_code", {"prompt": "x", "workdir": str(outside)}, ctx).status == "denied"
    assert registry.prepare("claude_code", {"prompt": "x", "workdir": str(fake_cli["work"]),
                                            "model": "--evil"}, ctx).status == "invalid"
    monkeypatch.setattr(cli_agents, "SEARCH_PATH", str(outside / "nowhere"))
    p = registry.prepare("codex", {"prompt": "x", "workdir": str(fake_cli["work"])}, ctx)
    assert p.status == "invalid" and "not installed" in p.error
    assert registry.TOOLS["claude_code"].risk_level == "high"
