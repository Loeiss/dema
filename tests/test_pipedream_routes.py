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
    def __init__(self, link=(
        "https://pipedream.com/_static/connect.html"
        "?token=short-lived&connectLink=true&app=google_drive"
    )):
        self.link = link
        self.workspaces = []
        self.deleted = []

    def create_connect_link(self, workspace_id, app):
        self.workspaces.append((workspace_id, app))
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

    def resolve_account(self, workspace_id, app, requested_ref=None):
        self.workspaces.append((workspace_id, app, requested_ref))
        return {"id": requested_ref or f"apn_owned_{app}", "app": app, "healthy": True}


class FakeAutomationStore:
    def __init__(self):
        self.calls = []
        self.config = {
            "status_property": "hs_call_status", "status_value": "Appelé",
            "sheet_id": "sheet_identifier_123", "worksheet_id": 0,
            "recipient": "pilot@example.test", "key_column": "A",
            "hubspot_account_ref": None, "google_sheets_account_ref": None,
            "gmail_account_ref": None, "max_pages": 3,
        }

    def create(self, workspace_id, name, config, activate=False):
        self.calls.append(("create", workspace_id, name, config, activate))
        return {"id": "automation-a", "name": name, "state": "draft"}

    def list(self, workspace_id):
        self.calls.append(("list", workspace_id))
        return [{"id": "automation-a", "name": "Suivi", "state": "draft"}]

    def private_config(self, workspace_id, automation_id):
        self.calls.append(("private", workspace_id, automation_id))
        return dict(self.config)

    def set_state(self, workspace_id, automation_id, state):
        self.calls.append(("state", workspace_id, automation_id, state))
        return {"id": automation_id, "name": "Suivi", "state": state}

    def list_runs(self, workspace_id, automation_id):
        self.calls.append(("runs", workspace_id, automation_id))
        return []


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
        status, headers, result = _post(base, "/api/integrations/pipedream/status")
        assert status == 200
        assert headers["Cache-Control"] == "no-store"
        assert result["pilot_apps"] == [
            "google_drive", "google_sheets", "gmail", "hubspot", "notion", "slack",
        ]

        status, headers, result = _post(base, "/api/integrations/pipedream/connect", {
            "workspace_id": "workspace-b", "external_user_id": "attacker-choice",
            "app": "google_drive",
        })
        assert status == 200
        assert result["connect_link_url"].startswith("https://pipedream.com/")
        assert headers["Cache-Control"] == "no-store"
        assert fake.workspaces == [("workspace-a", "google_drive")]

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
        "https://pipedream.com.evil.test/_static/connect.html"
        "?token=short&connectLink=true&app=google_drive"
    ))
    httpd, base = _serve(srv)
    try:
        status, _headers, _result = _post(
            base, "/api/integrations/pipedream/status", cookie=""
        )
        assert status == 401

        status, _headers, result = _post(
            base, "/api/integrations/pipedream/connect", {"app": "google_drive"}
        )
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
        status, headers, result = _post(
            base, "/api/integrations/pipedream/connect", {"app": "google_drive"}
        )
        assert status == 429
        assert headers["Cache-Control"] == "no-store"
        assert "connect_link_url" not in result
        assert fake.workspaces == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_connect_route_requires_a_valid_explicit_app(monkeypatch):
    srv = _server()
    fake = FakeProvider()
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: fake)
    httpd, base = _serve(srv)
    try:
        for payload in (
            {}, {"app": "../notion"}, {"app": "Google Drive"}, {"app": "airtable"},
        ):
            status, headers, result = _post(
                base, "/api/integrations/pipedream/connect", payload
            )
            assert status == 400
            assert headers["Cache-Control"] == "no-store"
            assert "connect_link_url" not in result
        assert fake.workspaces == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_managed_automation_routes_are_session_scoped_and_activation_is_gated(monkeypatch):
    srv = _server()
    store = FakeAutomationStore()
    provider = FakeProvider()
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_automation_store", lambda: store)
    monkeypatch.setattr(srv, "_pipedream_provider", lambda: provider)
    monkeypatch.setattr(srv, "pipedream_public_status", lambda: {
        "ready": True, "environment": "development", "mode": "managed_auth",
        "writes_ready": False,
    })
    monkeypatch.setattr(srv, "_managed_pipedream_runtime_ready", lambda: False)
    httpd, base = _serve(srv)
    try:
        config = dict(store.config)
        status, headers, result = _post(base, "/api/automations/pipedream/create", {
            "workspace_id": "workspace-attacker", "name": "Suivi appels", "config": config,
        })
        assert status == 200 and result["automation"]["state"] == "draft"
        assert headers["Cache-Control"] == "no-store"
        assert store.calls[0][1] == "workspace-a"

        status, _headers, result = _post(base, "/api/automations/pipedream/list", {
            "workspace_id": "workspace-attacker",
        })
        assert status == 200 and len(result["automations"]) == 1
        assert store.calls[-1] == ("list", "workspace-a")

        status, _headers, result = _post(base, "/api/automations/pipedream/state", {
            "automation_id": "automation-a", "state": "active",
        })
        assert status == 409
        assert "production" in result["error"]
        assert not any(call[0] == "state" for call in store.calls)

        monkeypatch.setattr(srv, "pipedream_public_status", lambda: {
            "ready": True, "environment": "production", "mode": "managed_auth",
            "writes_ready": True,
        })
        monkeypatch.setattr(srv, "_managed_pipedream_runtime_ready", lambda: True)
        status, _headers, result = _post(base, "/api/automations/pipedream/state", {
            "automation_id": "automation-a", "state": "active",
        })
        assert status == 200 and result["automation"]["state"] == "active"
        assert ("state", "workspace-a", "automation-a", "active") in store.calls
        resolved = [entry for entry in provider.workspaces if isinstance(entry, tuple)
                    and len(entry) == 3]
        assert {entry[1] for entry in resolved} == {"hubspot", "google_sheets", "gmail"}
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_managed_automation_create_rejects_unknown_config_fields(monkeypatch):
    srv = _server()
    store = FakeAutomationStore()
    monkeypatch.setattr(srv, "current_session", lambda _token: {"workspace_id": "workspace-a"})
    monkeypatch.setattr(srv, "_automation_store", lambda: store)
    httpd, base = _serve(srv)
    try:
        config = dict(store.config)
        config["provider_token"] = "attacker-value"
        status, headers, result = _post(
            base, "/api/automations/pipedream/create", {"config": config},
        )
        assert status == 400
        assert headers["Cache-Control"] == "no-store"
        assert result == {"ok": False, "error": "configuration d’automatisation invalide"}
        assert store.calls == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_managed_runtime_readiness_requires_all_exact_contracts(monkeypatch):
    srv = _server()
    monkeypatch.setattr(srv, "pipedream_public_status", lambda: {"writes_ready": True})
    monkeypatch.setenv("FLUXO_AUTOMATION_ENCRYPTION_KEY", "configured-server-side")
    monkeypatch.setenv("PIPEDREAM_READ_ACTIONS", "hubspot-search-crm@1.1.11")
    monkeypatch.setenv(
        "PIPEDREAM_WRITE_ACTIONS",
        "google_sheets-upsert-row@0.1.20,gmail-send-email@0.3.2",
    )
    assert srv._managed_pipedream_runtime_ready() is True
    monkeypatch.setenv("PIPEDREAM_WRITE_ACTIONS", "google_sheets-upsert-row@0.1.20")
    assert srv._managed_pipedream_runtime_ready() is False
