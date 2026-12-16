"""Provider API keys live in the OS keychain (macOS Keychain, Windows Credential Locker,
Secret Service on Linux) via `keyring`. The database only records that a key exists."""
from __future__ import annotations

from hub.core.config import get_settings

SERVICE = "local-ai-hub"
_memory: dict[str, str] = {}


def _memory_backend() -> bool:
    return get_settings().secrets_backend == "memory"


def set_secret(name: str, value: str) -> None:
    if _memory_backend():
        _memory[name] = value
        return
    import keyring
    keyring.set_password(SERVICE, name, value)


def get_secret(name: str) -> str | None:
    if _memory_backend():
        return _memory.get(name)
    import keyring
    return keyring.get_password(SERVICE, name)


def delete_secret(name: str) -> None:
    if _memory_backend():
        _memory.pop(name, None)
        return
    import keyring
    from keyring.errors import PasswordDeleteError
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


def provider_secret_name(provider_id: int) -> str:
    return f"provider:{provider_id}"
