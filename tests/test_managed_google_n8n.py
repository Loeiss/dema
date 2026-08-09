"""Server-managed Google OAuth must become native n8n credentials safely."""
from __future__ import annotations

import importlib.util
import pathlib


ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_managed_google", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_managed_n8n_is_explicit_not_an_implicit_benchmark_target():
    srv = _server()
    assert srv.managed_n8n_config({"N8N_API_KEY": "benchmark-key"}) is None
    cfg = srv.managed_n8n_config({
        "FLUXO_MANAGED_N8N_ENABLED": "1",
        "FLUXO_MANAGED_N8N_URL": "https://n8n.fluxo.test/home/workflows",
        "N8N_API_KEY": "server-key",
    })
    assert cfg == {"url": "https://n8n.fluxo.test", "key": "server-key", "managed": True}


def test_google_pilot_sync_creates_native_credentials_without_leaking_tokens(tmp_path, monkeypatch):
    srv = _server()
    secret = "must-never-appear-in-public-output"
    monkeypatch.setattr(srv, "google_local_pilot_n8n_credential_data", lambda **_: {
        "clientId": "client-id", "clientSecret": secret,
        "customScopes": True, "enabledScopes": "scope-a scope-b",
        "oauthTokenData": {"access_token": secret, "refresh_token": secret},
    })
    calls = []

    def fake_api(_url, _key, method, path, body=None):
        calls.append((method, path, body))
        return 201, {"id": f"id-{len(calls)}"}

    monkeypatch.setattr(srv, "n8n_api", fake_api)
    cfg = {"url": "https://n8n.fluxo.test", "key": "n8n-server-key", "managed": True}
    result = srv.sync_google_pilot_to_managed_n8n(cfg, tmp_path)

    assert result["ok"] is True
    assert [item[2]["type"] for item in calls] == [
        "gmailOAuth2", "googleSheetsOAuth2Api", "googleDriveOAuth2Api",
        "googleCalendarOAuth2Api",
    ]
    assert secret not in str(result)
    saved = (tmp_path / "managed_google_n8n_credentials.json").read_text(encoding="utf-8")
    assert secret not in saved
    assert "googleSheetsOAuth2Api" in saved


def test_google_pilot_sync_reuses_its_own_n8n_credential_ids(tmp_path, monkeypatch):
    srv = _server()
    monkeypatch.setattr(srv, "google_local_pilot_n8n_credential_data", lambda **_: {
        "clientId": "id", "clientSecret": "secret", "oauthTokenData": {
            "access_token": "token", "refresh_token": "refresh",
        },
    })
    state = {"v": 1, "credentials": {
        credential_type: {"id": f"old-{i}", "name": label}
        for i, (credential_type, label) in enumerate(srv._MANAGED_GOOGLE_CREDENTIALS)
    }}
    srv._save_managed_google_state(state, tmp_path)
    methods = []
    monkeypatch.setattr(srv, "n8n_api", lambda _u, _k, method, path, body=None:
                        (methods.append((method, path)) or (200, {"id": path.rsplit("/", 1)[-1]})))

    result = srv.sync_google_pilot_to_managed_n8n(
        {"url": "https://n8n.fluxo.test", "key": "key", "managed": True}, tmp_path
    )

    assert result["ok"] is True
    assert all(method == "PUT" for method, _ in methods)
    assert {path.rsplit("/", 1)[-1] for _, path in methods} == {
        "old-0", "old-1", "old-2", "old-3",
    }


def test_workspace_google_sync_and_attachment_cannot_cross_credentials(tmp_path, monkeypatch):
    """A posted workflow cannot choose another workspace's Google credential."""
    srv = _server()
    secret = "workspace-token-must-not-leak"
    monkeypatch.setattr(srv, "google_workspace_n8n_credential_data", lambda *_args, **_kwargs: {
        "clientId": "client", "clientSecret": secret,
        "oauthTokenData": {"access_token": secret, "refresh_token": secret},
    })
    calls = []

    def fake_api(_url, _key, method, path, body=None):
        calls.append((method, path, body))
        return 201, {"id": f"workspace-id-{len(calls)}"}

    monkeypatch.setattr(srv, "n8n_api", fake_api)
    workspace = "workspace-private-id"
    result = srv.sync_google_workspace_to_managed_n8n(
        workspace, {"url": "https://n8n.fluxo.test", "key": "server", "managed": True}, tmp_path
    )
    assert result["ok"] is True
    assert secret not in str(result)
    assert workspace not in " ".join(call[2]["name"] for call in calls)
    state = (tmp_path / "managed_google_n8n_credentials.json").read_text(encoding="utf-8")
    assert secret not in state and workspace not in state

    monkeypatch.setitem(srv._SCHEMAS, "n8n-nodes-base.gmail", {"credentials": ["gmailOAuth2"]})
    workflow = {"nodes": [{"name": "Gmail", "type": "n8n-nodes-base.gmail",
                            "credentials": {"gmailOAuth2": {"id": "other-workspace", "name": "bad"}}}]}
    actions = srv.attach_managed_workspace_google_credentials(workflow, workspace, tmp_path)

    assert actions
    assert workflow["nodes"][0]["credentials"]["gmailOAuth2"]["id"] == "workspace-id-1"


def test_managed_workflow_ownership_is_workspace_scoped(tmp_path):
    srv = _server()
    srv.record_managed_workspace_workflow("workspace-a", "workflow-1", tmp_path)
    assert srv.managed_workspace_owns_workflow("workspace-a", "workflow-1", tmp_path)
    assert not srv.managed_workspace_owns_workflow("workspace-b", "workflow-1", tmp_path)
