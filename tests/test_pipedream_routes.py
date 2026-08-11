"""HTTP boundary tests for the optional Pipedream Connect provider."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen


ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location("srv_pipedream_http", ROOT / "site" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _post(base, path, payload=None, cookie="fluxo_session=session-a"):
    request = Request(
        f"{base}{path}", data=json.dumps(payload or {}).encode(), method="POST",
        headers={"Content-Type": "application/json", "Cookie": cookie},
    )
    try:
        with urlopen(request, timeout=5) as response:  # nosec B310: loopback test server
            return response.status, dict(response.headers), json.loads(response.read())
    except HTTPError as response:
        return response.code, dict(response.headers), json.loads(response.read())


class FakeProvider:
    def __init__(self, link="https://pipedream.com/connect?token=short-lived"):
        self.link = link
        self.workspaces = []
        self.deleted = []

    def create_connect_link(self, workspace_id):
        self.workspaces.append(workspace_id)
        return self.link

    def list_accounts(self, workspace_id):
        self.workspaces.append(workspace_id)
        return [{
            "id": "apn_owned", "name": "Compte A", "app": "notion",
            "app_label": "Notion", "healthy": True, "dead": False,
            "credentials": {"access_token": "never-return"},
            "external_id": "never-return-either",
        }]

    def delete_account(self, workspace_id, account_id):
        self.deleted.append((workspace_id, account_id))


def _serve(srv):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


def test_routes_use_session_workspace_ignore_posted_identity_and_strip_secrets(monkeypatch):
    srv = _server()
    session = {"workspace_id": "workspace-a", "user_id": "user-a"}
    fake = FakeProvider()
    monkeypatch.setattr(srv, "current_session", lambda token: session if token == "session-a" else None)
    monkeypatch.setattr(srv, "pipedream_public_status", lambda: {
        "ready": True, "environment": "development", "mode": "managed_auth",
    })
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: fake)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/pipedream/connect", {
            "workspace_id": "workspace-b", "external_user_id": "attacker-choice",
        })
        assert status == 200
        assert result["connect_link_url"].startswith("https://pipedream.com/")
        assert headers["Cache-Control"] == "no-store"
        assert fake.workspaces == ["workspace-a"]

        status, _headers, result = _post(base, "/api/integrations/pipedream/accounts")
        assert status == 200
        assert result["accounts"] == [{
            "id": "apn_owned", "name": "Compte A", "app": "notion",
            "app_label": "Notion", "healthy": True, "dead": False,
        }]
        assert "never-return" not in str(result)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_disconnect_checks_workspace_ownership_before_provider_delete(monkeypatch):
    srv = _server()
    fake = FakeProvider()
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: fake)
    httpd, base = _serve(srv)
    try:
        status, _headers, _result = _post(
            base, "/api/integrations/pipedream/disconnect", {"account_id": "apn_other"}
        )
        assert status == 404
        assert fake.deleted == []

        status, _headers, result = _post(
            base, "/api/integrations/pipedream/disconnect", {"account_id": "apn_owned"}
        )
        assert status == 200 and result == {"ok": True}
        assert fake.deleted == [("workspace-a", "apn_owned")]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_routes_require_fluxo_session_and_reject_untrusted_connect_host(monkeypatch):
    srv = _server()
    monkeypatch.setattr(srv, "current_session", lambda token: (
        {"workspace_id": "workspace-a"} if token == "session-a" else None
    ))
    monkeypatch.setattr(srv, "pipedream_public_status", lambda: {
        "ready": True, "environment": "development", "mode": "managed_auth",
    })
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: FakeProvider(
        "https://pipedream.com.evil.test/connect"
    ))
    httpd, base = _serve(srv)
    try:
        status, _headers, _result = _post(
            base, "/api/integrations/pipedream/status", cookie=""
        )
        assert status == 401

        status, _headers, result = _post(base, "/api/integrations/pipedream/connect")
        assert status == 502
        assert "connect_link_url" not in result
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_connect_route_has_a_workspace_quota_before_upstream_call(monkeypatch):
    srv = _server()
    fake = FakeProvider()
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_integration_rate_check", lambda *_args: False)
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: fake)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/pipedream/connect")
        assert status == 429
        assert headers["Cache-Control"] == "no-store"
        assert "connect_link_url" not in result
        assert fake.workspaces == []
    finally:
        httpd.shutdown()
        httpd.server_close()
