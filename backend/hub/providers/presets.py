"""One-click presets for cloud AI providers. All are OpenAI-compatible except Anthropic."""
from __future__ import annotations

import ipaddress
from urllib.parse import urlparse

PRESETS = [
    {"id": "anthropic", "name": "Anthropic (Claude)", "kind": "anthropic",
     "base_url": "https://api.anthropic.com", "key_url": "https://console.anthropic.com/settings/keys"},
    {"id": "openai", "name": "OpenAI (GPT)", "kind": "openai_compat",
     "base_url": "https://api.openai.com/v1", "key_url": "https://platform.openai.com/api-keys"},
    {"id": "gemini", "name": "Google Gemini", "kind": "openai_compat",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "key_url": "https://aistudio.google.com/apikey"},
    {"id": "qwen", "name": "Qwen (Alibaba DashScope)", "kind": "openai_compat",
     "base_url": "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
     "key_url": "https://modelstudio.console.alibabacloud.com/"},
    {"id": "deepseek", "name": "DeepSeek", "kind": "openai_compat",
     "base_url": "https://api.deepseek.com/v1", "key_url": "https://platform.deepseek.com/api_keys"},
    {"id": "openrouter", "name": "OpenRouter", "kind": "openai_compat",
     "base_url": "https://openrouter.ai/api/v1", "key_url": "https://openrouter.ai/keys"},
    {"id": "groq", "name": "Groq", "kind": "openai_compat",
     "base_url": "https://api.groq.com/openai/v1", "key_url": "https://console.groq.com/keys"},
    {"id": "mistral", "name": "Mistral", "kind": "openai_compat",
     "base_url": "https://api.mistral.ai/v1", "key_url": "https://console.mistral.ai/api-keys"},
    {"id": "xai", "name": "xAI (Grok)", "kind": "openai_compat",
     "base_url": "https://api.x.ai/v1", "key_url": "https://console.x.ai/"},
]


def is_cloud_url(url: str, kind: str) -> bool:
    """Anything not on this machine or a private network counts as cloud."""
    if kind in ("anthropic", "cli_agent", "claude_subscription", "codex_subscription"):
        return True
    if kind == "test":
        return False
    host = (urlparse(url).hostname or "").lower()
    if host in ("localhost", "") or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return not (ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return True
