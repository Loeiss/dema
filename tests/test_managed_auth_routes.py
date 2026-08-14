"""Unified managed-auth HTTP routes never trust browser tenant/provider state."""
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
    spec = importlib.util.spec_from_file_location("srv_managed_auth_http", ROOT / "site" / "server.py")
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


def _serve(srv):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}"


class FakeProvider:
    def __init__(self, provider):
        self.provider = provider
        self.calls = []

    def create_connect_link(self, workspace_id, app):
        self.calls.append(("connect", workspace_id, app))
        if self.provider == "composio":
            return "https://connect.composio.dev/link/ln_safe"
        if self.provider == "oomol":
            return "https://accounts.google.com/o/oauth2/v2/auth?client_id=safe"
        return "https://pipedream.com/_static/connect.html?token=short&connectLink=true&app=gmail"

    def list_apps(self, search="", *, limit=50):
        self.calls.append(("apps", search, limit))
        return [{"app": "github", "native_app": "github", "label": "GitHub"}]

    def list_managed_oauth_apps(self, *, cursor="", limit=60):
        self.calls.append(("oauth_catalog", cursor, limit))
        return {"apps": [
            {"app": "slack", "native_app": "slack", "label": "Slack", "auth_mode": "oauth"},
            {"app": "telegram", "native_app": "telegram", "label": "Telegram", "auth_mode": "token"},
        ], "next_cursor": "next_1"}

    def create_api_key_account(self, workspace_id, app, secret):
        self.calls.append(("connect_secret", workspace_id, app, secret))

    def list_accounts(self, workspace_id):
        self.calls.append(("list", workspace_id))
        native = "googledrive" if self.provider in {"composio", "oomol"} else "google_drive"
        return [{
            "id": "ca_owned", "name": "Compte A", "app": native,
            "healthy": True, "dead": False,
            "disconnect_supported": self.provider != "oomol",
            "credentials": {"token": "never-return"},
        }]

    def delete_account(self, workspace_id, account_id):
        self.calls.append(("delete", workspace_id, account_id))


def _statuses():
    return [{
        "provider": provider, "label": provider.title(), "ready": True,
        "environment": "development", "mode": "managed_auth", "connect": True,
        "accounts": True, "disconnect": provider != "oomol",
        "execution_certified": False,
    } for provider in ("composio", "oomol", "pipedream")]


def test_unified_routes_require_explicit_provider_and_use_session_workspace(monkeypatch):
    srv = _server()
    providers = {name: FakeProvider(name) for name in ("composio", "oomol", "pipedream")}
    monkeypatch.setattr(srv, "current_session", lambda token: {"workspace_id": "workspace-a"} if token == "session-a" else None)
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda name: providers[name])
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/status")
        assert status == 200 and result["default_provider"] == "composio"
        assert all(item["execution_certified"] is False for item in result["providers"])
        assert headers["Cache-Control"] == "no-store"

        status, _headers, result = _post(base, "/api/integrations/apps", {
            "provider": "composio", "search": "git",
        })
        assert status == 200 and result["apps"][0]["app"] == "github"
        assert providers["composio"].calls == [("apps", "git", 100)]

        status, _headers, result = _post(base, "/api/integrations/connect", {
            "provider": "composio", "app": "gmail", "workspace_id": "workspace-attacker",
        })
        assert status == 200 and result["provider"] == "composio"
        assert providers["composio"].calls[-1] == ("connect", "workspace-a", "gmail")
        assert providers["oomol"].calls == []

        status, _headers, result = _post(base, "/api/integrations/accounts", {"provider": "composio"})
        assert status == 200
        assert result["accounts"][0]["app"] == "google_drive"
        assert result["accounts"][0]["provider"] == "composio"
        assert "never-return" not in str(result)

        status, _headers, result = _post(base, "/api/integrations/connect", {"app": "gmail"})
        assert status == 400 and "connect_link_url" not in result
        status, _headers, _result = _post(base, "/api/integrations/status", cookie="")
        assert status == 401
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_composio_catalog_adds_exact_featured_apps_missing_from_ranked_page(monkeypatch):
    srv = _server()

    class FeaturedProvider(FakeProvider):
        def list_apps(self, search="", *, limit=50):
            self.calls.append(("apps", search, limit))
            return [{
                "app": "asana", "native_app": "asana",
                "label": "Asana", "auth_mode": "oauth",
            }]

        def get_app(self, app):
            self.calls.append(("exact", app))
            return {
                "app": app, "native_app": app,
                "label": app.title(), "auth_mode": "oauth",
            }

    provider = FeaturedProvider("composio")
    monkeypatch.setattr(
        srv, "current_session",
        lambda token: {"workspace_id": "workspace-a"} if token == "session-a" else None,
    )
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda name: provider)
    httpd, base = _serve(srv)
    try:
        status, _headers, result = _post(
            base, "/api/integrations/apps", {"provider": "composio"},
        )
        assert status == 200
        apps = {row["app"] for row in result["apps"]}
        assert apps.issuperset({
            "stripe", "trello", "asana", "dropbox", "quickbooks", "salesforce",
        })
        assert ("apps", "", 100) in provider.calls
        assert ("exact", "trello") in provider.calls
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_guided_connection_queue_is_session_scoped_and_never_exposes_accounts(monkeypatch):
    srv = _server()
    provider = FakeProvider("composio")
    monkeypatch.setattr(
        srv, "current_session",
        lambda token: {"workspace_id": "workspace-a"} if token == "session-a" else None,
    )
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda _name: provider)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/recommended", {
            "workspace_id": "workspace-attacker",
        })
        assert status == 200
        assert headers["Cache-Control"] == "no-store"
        gmail = next(row for row in result["apps"] if row["app"] == "gmail")
        assert gmail == {
            "provider": "composio", "app": "gmail", "label": "Gmail",
            "purpose": "Lire, classer ou préparer des emails.",
            "connected": False, "ambiguous": False,
        }
        drive = next(row for row in result["apps"] if row["app"] == "google_drive")
        assert drive["connected"] is True
        assert "ca_owned" not in str(result)
        assert "never-return" not in str(result)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_oauth_catalog_is_session_scoped_and_filters_non_oauth_rows(monkeypatch):
    srv = _server()
    provider = FakeProvider("composio")
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda _name: provider)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/oauth-catalog", {
            "cursor": "page_a", "workspace_id": "workspace-attacker",
        })
        assert status == 200 and headers["Cache-Control"] == "no-store"
        assert result["catalog_scope"] == "managed_oauth_only"
        assert result["next_cursor"] == "next_1"
        assert result["apps"] == [{
            "app": "slack", "native_app": "slack", "label": "Slack",
            "auth_mode": "oauth", "connected": False, "ambiguous": False,
        }]
        assert ("oauth_catalog", "page_a", 60) in provider.calls
        assert ("list", "workspace-a") in provider.calls
        assert "workspace-attacker" not in str(provider.calls)
        assert "ca_owned" not in str(result)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_connect_refuses_second_healthy_account_before_creating_a_link(monkeypatch):
    srv = _server()

    class AlreadyConnected(FakeProvider):
        def list_accounts(self, workspace_id):
            self.calls.append(("list", workspace_id))
            return [{
                "id": "ca_owned", "name": "Compte A", "app": "gmail",
                "healthy": True, "dead": False, "disconnect_supported": True,
            }]

    provider = AlreadyConnected("composio")
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda _name: provider)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/connect", {
            "provider": "composio", "app": "gmail",
        })
        assert status == 409 and headers["Cache-Control"] == "no-store"
        assert "déjà connectée" in result["error"]
        assert not any(call[0] == "connect" for call in provider.calls)
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_guided_oauth_session_allows_a_realistic_batch_of_official_links() -> None:
    """A person connecting a software stack must not hit the legacy 20/hour cap."""
    srv = _server()

    workspace_limit, window, global_limit = srv._INTEGRATION_LIMITS["connect"]

    assert workspace_limit >= 100
    assert window == 3600
    assert global_limit >= workspace_limit


def test_disconnect_is_owned_and_oomol_fails_closed_without_public_revoke(monkeypatch):
    srv = _server()
    providers = {name: FakeProvider(name) for name in ("composio", "oomol", "pipedream")}
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda name: providers[name])
    httpd, base = _serve(srv)
    try:
        status, _headers, result = _post(base, "/api/integrations/disconnect", {
            "provider": "oomol", "account_id": "ca_owned",
        })
        assert status == 501 and result["ok"] is False
        assert providers["oomol"].calls == []

        status, _headers, result = _post(base, "/api/integrations/disconnect", {
            "provider": "composio", "account_id": "ca_other",
        })
        assert status == 404 and result["ok"] is False
        assert not any(call[0] == "delete" for call in providers["composio"].calls)

        status, _headers, result = _post(base, "/api/integrations/disconnect", {
            "provider": "composio", "account_id": "ca_owned",
        })
        assert status == 200 and result == {"ok": True, "provider": "composio"}
        assert ("delete", "workspace-a", "ca_owned") in providers["composio"].calls
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_http_boundary_rejects_provider_redirect_subdomain_attack(monkeypatch):
    srv = _server()
    evil = FakeProvider("composio")
    evil.create_connect_link = lambda *_args: "https://connect.composio.dev.evil.test/link/x"
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda _name: evil)
    httpd, base = _serve(srv)
    try:
        status, _headers, result = _post(base, "/api/integrations/connect", {
            "provider": "composio", "app": "gmail",
        })
        assert status == 502 and "connect_link_url" not in result
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_composio_owned_oauth_setup_is_reported_explicitly(monkeypatch):
    srv = _server()
    provider = FakeProvider("composio")

    def setup_required(*_args):
        raise srv.ComposioAPIError("auth_setup_required", 422)

    provider.create_connect_link = setup_required
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda _name: provider)
    httpd, base = _serve(srv)
    try:
        status, headers, result = _post(base, "/api/integrations/connect", {
            "provider": "composio", "app": "private_crm",
        })
        assert status == 422
        assert "OAuth Fluxo dédiée" in result["error"]
        assert "momentanément indisponible" not in result["error"]
        assert headers["Cache-Control"] == "no-store"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_telegram_secret_route_is_tenant_scoped_and_never_echoes_token(monkeypatch):
    srv = _server()
    providers = {name: FakeProvider(name) for name in ("composio", "oomol", "pipedream")}
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_managed_auth_statuses", _statuses)
    monkeypatch.setattr(srv, "_managed_auth_provider", lambda name: providers[name])
    httpd, base = _serve(srv)
    token = "123456789:" + "A" * 35
    try:
        status, headers, result = _post(base, "/api/integrations/connect-secret", {
            "provider": "composio", "app": "telegram", "secret": token,
            "workspace_id": "workspace-attacker",
        })
        assert status == 200 and result == {
            "ok": True, "provider": "composio", "app": "telegram",
        }
        assert headers["Cache-Control"] == "no-store"
        assert providers["composio"].calls[-1] == (
            "connect_secret", "workspace-a", "telegram", token,
        )
        assert token not in str(result)

        status, _headers, result = _post(base, "/api/integrations/connect-secret", {
            "provider": "composio", "app": "gmail", "secret": token,
        })
        assert status == 400 and "secret" not in str(result).lower()
    finally:
        httpd.shutdown()
        httpd.server_close()
