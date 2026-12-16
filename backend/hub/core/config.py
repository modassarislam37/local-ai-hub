"""Application configuration.

Values come from environment variables prefixed with ``HUB_`` (or a ``.env``
file). Runtime-tunable behaviour (autonomy mode, approved directories, ...)
lives in the database instead, so it can be changed from the UI.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def _default_data_dir() -> Path:
    return Path.home() / ".local-ai-hub"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="HUB_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8765
    data_dir: Path = Field(default_factory=_default_data_dir)
    database_url: str | None = None  # defaults to sqlite in data_dir

    # Provider discovery
    ollama_url: str | None = None  # falls back to $OLLAMA_HOST, then 127.0.0.1:11434
    discovery_enabled: bool = True
    discovery_probe_openai_compat: bool = True  # LM Studio (1234), llama.cpp (8080)
    health_interval_seconds: int = 30
    provider_timeout_seconds: float = 120.0
    provider_connect_timeout_seconds: float = 3.0

    # Where provider API keys are stored: "keyring" (OS keychain) or "memory" (tests only).
    secrets_backend: str = "keyring"

    # Exposes a deterministic scripted provider. Only for tests/demos.
    enable_test_provider: bool = False

    # Background workers (disabled in some tests)
    background_tasks: bool = True

    # CORS / origin checks: extra browser origins allowed to call the API. The app's own
    # origin (host:port) and the Next.js dev server (port 3000) are always allowed.
    extra_origins: list[str] = []
    # Extra host names the hub answers to, e.g. its Tailscale name ("my-mac.tailnet-1234.ts.net"),
    # set by scripts/remote-access.sh. The server itself still listens on 127.0.0.1 only.
    extra_hosts: list[str] = []

    # Directory with the exported frontend (served at /). Optional.
    frontend_dist: Path | None = None

    @property
    def allowed_origins(self) -> list[str]:
        hosts = {"127.0.0.1", "localhost", self.host}
        ports = {self.port, 3000}
        remote = {f"https://{h}" for h in self.extra_hosts}
        return sorted({f"http://{h}:{p}" for h in hosts for p in ports} | set(self.extra_origins) | remote)

    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{self.data_dir / 'hub.db'}"


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()
