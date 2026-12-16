"""Integration test against a REAL Ollama runtime. Skipped unless one is reachable.

Run: ollama serve & ollama pull llama3.2:1b && pytest tests/test_real_ollama.py -v
"""
from __future__ import annotations

import os

import httpx
import pytest

from hub.providers.base import ChatMessage, ChatOptions
from hub.providers.ollama import OllamaProvider

URL = os.environ.get("REAL_OLLAMA_URL", "http://127.0.0.1:11434")


def _models() -> list[str]:
    try:
        return [m["name"] for m in httpx.get(f"{URL}/api/tags", timeout=2).json().get("models", [])]
    except Exception:  # noqa: BLE001
        return []


MODELS = _models()
pytestmark = pytest.mark.skipif(not MODELS, reason=f"no real Ollama with models at {URL}")


async def test_real_ollama_generation():
    p = OllamaProvider(URL)
    assert (await p.health()).ok
    model = os.environ.get("REAL_OLLAMA_MODEL", MODELS[0])
    res = await p.chat(model, [ChatMessage("user", "Reply with exactly the word: pong")],
                       ChatOptions(temperature=0, max_tokens=20, think=False))
    assert res.content.strip()
    chunks = [c async for c in p.stream_chat(model, [ChatMessage("user", "Count 1 to 3")],
                                             ChatOptions(temperature=0, max_tokens=30, think=False))]
    assert len(chunks) >= 1
