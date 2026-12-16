"""Maps provider rows to adapter instances. Add new runtimes by registering an adapter class."""
from __future__ import annotations

import os

from hub.core.config import get_settings
from hub.database.models import Provider
from hub.core.secrets import get_secret, provider_secret_name
from hub.providers.anthropic import AnthropicProvider
from hub.providers.base import ModelProvider
from hub.providers.ollama import OllamaProvider
from hub.providers.openai_compat import OpenAICompatProvider
from hub.providers.subscription import CliAgentProvider
from hub.providers.test_provider import TestProvider

ADAPTERS: dict[str, type[ModelProvider]] = {
    "ollama": OllamaProvider,
    "anthropic": AnthropicProvider,
    "openai_compat": OpenAICompatProvider,
    "test": TestProvider,
    "cli_agent": CliAgentProvider,
    # older names for the same thing
    "claude_subscription": CliAgentProvider,
    "codex_subscription": CliAgentProvider,
}


def build_adapter(p: Provider) -> ModelProvider:
    cls = ADAPTERS.get(p.kind)
    if cls is None:
        raise ValueError(f"unsupported provider kind: {p.kind}")
    if p.kind == "test" and not get_settings().enable_test_provider:
        raise ValueError("test provider is disabled (set HUB_ENABLE_TEST_PROVIDER=1)")
    s = get_settings()
    api_key = None
    if p.has_secret and p.id is not None:
        api_key = get_secret(provider_secret_name(p.id))
    if not api_key and p.api_key_env:
        api_key = os.environ.get(p.api_key_env)
    return cls(p.base_url, api_key=api_key, timeout=s.provider_timeout_seconds,
               connect_timeout=s.provider_connect_timeout_seconds)
