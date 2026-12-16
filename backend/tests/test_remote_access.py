"""Remote access over Tailscale: the hub accepts its tailnet host name only when configured."""
from __future__ import annotations

from tests.conftest import running_app

TS = "my-mac.tail1234.ts.net"


def test_unknown_host_rejected_by_default(client):
    assert client.get("/api/health", headers={"host": TS}).status_code == 400
    assert client.get("/api/remote-access").json() == {"enabled": False, "urls": [], "api_base_urls": []}


def test_tailscale_host_and_origin_allowed_when_configured(env, monkeypatch):
    monkeypatch.setenv("HUB_EXTRA_HOSTS", f'["{TS}"]')
    with running_app() as c:
        assert c.get("/api/health", headers={"host": TS}).status_code == 200
        assert c.get("/api/health", headers={"host": "evil.example.com"}).status_code == 400
        # the UI opened at https://<tailscale name> may change state; other sites may not
        ok = c.post("/api/auth/setup", headers={"host": TS, "origin": f"https://{TS}"},
                    json={"username": "owner", "password": "correct horse battery"})
        assert ok.status_code == 201
        bad = c.post("/api/auth/logout", headers={"origin": "https://evil.example.com"})
        assert bad.status_code == 403
        assert c.get("/api/remote-access").json()["api_base_urls"] == [f"https://{TS}/v1"]
