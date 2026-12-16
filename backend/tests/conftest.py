"""Test fixtures.

Automated tests use the deterministic test provider and an HTTP-level mock of the
Ollama API. They do NOT prove integration with a real Ollama runtime; see
tests/test_real_ollama.py which runs only when a real Ollama is reachable.
"""
from __future__ import annotations

import json
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from hub.core.config import reset_settings_cache
from hub.providers import http as provider_http
from hub.providers import test_provider


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    data = tmp_path / "data"
    files = tmp_path / "files"
    files.mkdir()
    (files / "notes.txt").write_text("Project Falcon launches in March.\nBudget: 42 units.\n")
    (files / "sub").mkdir()
    (files / "sub" / "todo.md").write_text("- write report\n- review Falcon budget\n")
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    monkeypatch.setenv("HUB_DATA_DIR", str(data))
    monkeypatch.setenv("HUB_ENABLE_TEST_PROVIDER", "1")
    monkeypatch.setenv("HUB_SECRETS_BACKEND", "memory")  # never touch the real keychain in tests
    monkeypatch.setenv("HUB_DISCOVERY_PROBE_OPENAI_COMPAT", "0")
    monkeypatch.setenv("HUB_OLLAMA_URL", "http://127.0.0.1:59999")  # nothing listens here
    monkeypatch.delenv("OLLAMA_HOST", raising=False)
    reset_settings_cache()
    test_provider.reset()
    yield {"data": data, "files": files, "secret": secret, "tmp": tmp_path}
    test_provider.reset()
    provider_http.transport_override = None
    reset_settings_cache()


@contextmanager
def running_app() -> Iterator[TestClient]:
    """Start the full application (lifespan incl. migrations, discovery, recovery)."""
    from hub.main import create_app

    reset_settings_cache()
    with TestClient(create_app()) as client:
        wait_until(lambda: any(p["status"] == "online" for p in client.get("/api/providers").json()))
        yield client


@pytest.fixture
def client(env) -> Iterator[TestClient]:
    with running_app() as c:
        yield c


def wait_until(cond, timeout: float = 10.0, interval: float = 0.05):
    deadline = time.time() + timeout
    while time.time() < deadline:
        v = cond()
        if v:
            return v
        time.sleep(interval)
    raise AssertionError("condition not met in time")


def wait_task(client: TestClient, task_id: int, statuses: tuple[str, ...], timeout: float = 10.0) -> dict:
    def check():
        t = client.get(f"/api/tasks/{task_id}").json()
        return t if t["status"] in statuses else None
    try:
        return wait_until(check, timeout)
    except AssertionError:
        raise AssertionError(f"task stuck: {client.get(f'/api/tasks/{task_id}').json()}") from None


def approve_dir(client: TestClient, path: Path, access: str = "read") -> None:
    r = client.post("/api/permissions/directories", json={"path": str(path), "access": access})
    assert r.status_code == 201, r.text


def act(tool: str, **args) -> str:
    return json.dumps({"thought": f"use {tool}", "action": "tool", "tool": tool, "args": args})


def finish(answer: str) -> str:
    return json.dumps({"thought": "done", "action": "finish", "answer": answer})


def plan(*steps: str) -> str:
    return json.dumps({"steps": list(steps)})


def fake_ollama_transport(models=("llama3.2:latest",), reply="Hello from fake Ollama") -> httpx.MockTransport:
    """HTTP-level fake of the Ollama REST API used to test the real Ollama adapter code."""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.9.9-fake"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": m, "model": m, "size": 2_000_000_000, "digest": "abc",
                 "details": {"family": "llama", "parameter_size": "3.2B", "quantization_level": "Q4_K_M",
                             "format": "gguf"}} for m in models]})
        if path == "/api/show":
            return httpx.Response(200, json={"model_info": {"llama.context_length": 131072},
                                             "capabilities": ["completion"]})
        if path == "/api/chat":
            body = json.loads(request.content)
            if body["model"] not in models:
                return httpx.Response(404, json={"error": f"model '{body['model']}' not found"})
            if body.get("stream"):
                lines = [json.dumps({"message": {"content": w}, "done": False}) for w in reply.split(" ")]
                lines = [json.dumps({"message": {"content": (" " if i else "") + w}, "done": False})
                         for i, w in enumerate(reply.split(" "))]
                lines.append(json.dumps({"message": {"content": ""}, "done": True}))
                return httpx.Response(200, content=("\n".join(lines) + "\n").encode())
            return httpx.Response(200, json={"message": {"role": "assistant", "content": reply},
                                             "done": True, "prompt_eval_count": 5, "eval_count": 4})
        return httpx.Response(404)
    return httpx.MockTransport(handler)
