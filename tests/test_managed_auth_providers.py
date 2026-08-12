"""Managed OAuth providers: isolation, safe redirects and secret-free output."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from integrations.composio import (  # noqa: E402
    ComposioAPIError,
    ComposioProvider,
    public_status as composio_status,
)
from integrations.managed_auth import public_account, safe_connect_link  # noqa: E402
from integrations.oomol import (  # noqa: E402
    OOMOLAPIError,
    OOMOLProvider,
    public_status as oomol_status,
)


def _composio_env(**overrides):
    values = {
        "COMPOSIO_API_KEY": "composio-server-secret",
        "COMPOSIO_ENVIRONMENT": "development",
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
    }
    values.update(overrides)
    return values


class ComposioTransport:
    def __init__(self):
        self.calls = []
        self.user_id = ""

    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else None
        self.calls.append((method, url, dict(headers), payload, timeout))
        if method == "GET" and "/toolkits?" in url:
            return 200, {"items": [
                {"slug": "github", "name": "GitHub", "auth_schemes": ["oauth2"]},
                {"slug": "custom_app", "name": "Custom App", "auth_schemes": ["api_key"]},
                {"slug": "bad slug", "name": "Bad", "auth_schemes": ["oauth2"]},
            ]}
        if method == "GET" and "/toolkits/" in url:
            return 200, {"slug": url.rsplit("/", 1)[-1]}
        if method == "GET" and "/auth_configs?" in url:
            return 200, {"items": []}
        if method == "POST" and url.endswith("/auth_configs"):
            return 201, {"auth_config": {
                "id": "ac_managed", "is_composio_managed": True,
            }}
        if method == "POST" and url.endswith("/connected_accounts/link"):
            self.user_id = payload["user_id"]
            return 201, {
                "redirect_url": "https://connect.composio.dev/link/ln_short_lived",
                "link_token": "never-return-this",
            }
        if method == "GET" and "/connected_accounts?" in url:
            return 200, {"items": [{
                "id": "ca_owned", "user_id": self.user_id, "alias": "Travail",
                "status": "ACTIVE", "toolkit": {"slug": "gmail"},
                "state": {"val": {"access_token": "never-leak"}},
            }, {
                "id": "ca_foreign", "user_id": "another-user", "status": "ACTIVE",
                "toolkit": {"slug": "notion"},
            }]}
        if method == "DELETE" and "/connected_accounts/ca_owned?" in url:
            return 200, {"success": True}
        raise AssertionError(f"unexpected Composio call {method} {url}")


def test_composio_managed_link_accounts_and_delete_are_workspace_scoped():
    transport = ComposioTransport()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)

    link = provider.create_connect_link("workspace-a", "gmail")
    assert link == "https://connect.composio.dev/link/ln_short_lived"
    link_call = next(call for call in transport.calls if call[1].endswith("/connected_accounts/link"))
    assert link_call[3]["user_id"].startswith("fxc_")
    assert "workspace-a" not in link_call[3]["user_id"]
    assert link_call[3]["auth_config_id"] == "ac_managed"
    assert link_call[3]["callback_url"].startswith("http://localhost:8800/profil.html")

    accounts = provider.list_accounts("workspace-a")
    assert accounts == [{
        "id": "ca_owned", "name": "Travail", "app": "gmail",
        "healthy": True, "dead": False, "disconnect_supported": True,
    }]
    assert "never-leak" not in str(accounts)
    with pytest.raises(LookupError):
        provider.delete_account("workspace-a", "ca_foreign")
    provider.delete_account("workspace-a", "ca_owned")
    assert any(call[0] == "DELETE" and "revoke_on_delete=true" in call[1] for call in transport.calls)


def test_composio_long_tail_apps_are_discoverable_but_only_exact_toolkit_connects():
    transport = ComposioTransport()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)
    assert provider.list_apps("git") == [
        {"app": "github", "native_app": "github", "label": "GitHub"},
        {"app": "custom_app", "native_app": "custom_app", "label": "Custom App"},
    ]
    provider.create_connect_link("workspace-a", "github")
    assert any("/toolkits/github" in call[1] for call in transport.calls)


def test_composio_status_and_connect_link_never_expose_or_accept_secrets_hosts():
    status = composio_status(_composio_env())
    assert status["ready"] is True and status["disconnect"] is True
    assert "composio-server-secret" not in str(status)
    assert composio_status({})["ready"] is False
    assert safe_connect_link("composio", "gmail", "https://connect.composio.dev/link/ln_ok")
    assert not safe_connect_link("composio", "gmail", "https://connect.composio.dev.evil.test/link/x")

    class Evil(ComposioTransport):
        def __call__(self, method, url, headers, body, timeout):
            if method == "POST" and url.endswith("/connected_accounts/link"):
                return 201, {"redirect_url": "https://connect.composio.dev.evil.test/link/x"}
            return super().__call__(method, url, headers, body, timeout)

    provider = ComposioProvider.from_env(_composio_env(), transport=Evil())
    with pytest.raises(ComposioAPIError, match="invalid_connect_link"):
        provider.create_connect_link("workspace-a", "gmail")


def test_composio_candidate_inspection_rechecks_exact_live_read_schema():
    class InspectTransport:
        def __call__(self, method, url, headers, body, timeout):
            assert method == "GET" and "toolkit_versions=20260812_00" in url
            return 200, {
                "slug": "AIRTABLE_LIST_RECORDS", "version": "20260812_00",
                "toolkit": {"slug": "airtable"},
                "input_parameters": {
                    "type": "object", "properties": {
                        "baseId": {"type": "string"},
                        "tableIdOrName": {"type": "string"},
                    }, "required": ["baseId", "tableIdOrName"],
                },
                "output_parameters": {
                    "type": "object", "properties": {
                        "records": {"type": "array"},
                    }, "required": ["records"],
                },
                "scopes": ["data.records:read"],
            }

    provider = ComposioProvider.from_env(
        _composio_env(), transport=InspectTransport(),
    )
    metadata = provider.inspect_candidate_read(
        "airtable", "AIRTABLE_LIST_RECORDS", "20260812_00",
    )
    assert metadata["strict_read"] is True
    assert metadata["effect"] == "read"
    assert len(metadata["schema_hash"]) == 64


def test_composio_candidate_inspection_rejects_broad_scope():
    class InspectTransport:
        def __call__(self, method, url, headers, body, timeout):
            return 200, {
                "slug": "AIRTABLE_LIST_RECORDS", "version": "20260812_00",
                "toolkit": {"slug": "airtable"},
                "input_parameters": {"type": "object", "properties": {}},
                "output_parameters": {"type": "object", "properties": {}},
                "scopes": ["data.records:write"],
            }

    provider = ComposioProvider.from_env(
        _composio_env(), transport=InspectTransport(),
    )
    with pytest.raises(ComposioAPIError, match="candidate_contract_changed"):
        provider.inspect_candidate_read(
            "airtable", "AIRTABLE_LIST_RECORDS", "20260812_00",
        )


def _oomol_env(tmp_path, **overrides):
    values = {
        "OOMOL_PROJECT_API_KEY": "oo_proj_server_secret",
        "OOMOL_ENVIRONMENT": "development",
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
        "FLUXO_OOMOL_CONNECTION_DB": str(tmp_path / "oomol.sqlite3"),
    }
    values.update(overrides)
    return values


class OOMOLTransport:
    def __init__(self):
        self.calls = []
        self.user_id = ""

    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else None
        self.calls.append((method, url, dict(headers), payload, timeout))
        if method == "POST" and url.endswith("/saas/connected-accounts/link"):
            self.user_id = payload["userId"]
            return 200, {"data": {
                "id": "cr_owned", "status": "initiated",
                "externalUserId": self.user_id, "service": payload["service"],
                "authorizationUrl": "https://accounts.google.com/o/oauth2/v2/auth?client_id=managed",
            }}
        if method == "GET" and url.endswith("/saas/connection-requests/cr_owned"):
            return 200, {"data": {
                "id": "cr_owned", "status": "connected",
                "externalUserId": self.user_id, "service": "gmail",
                "connectedAccountId": "ca_owned",
            }}
        raise AssertionError(f"unexpected OOMOL call {method} {url}")


def test_oomol_managed_link_persists_only_refs_and_reuses_connected_account(tmp_path):
    transport = OOMOLTransport()
    provider = OOMOLProvider.from_env(_oomol_env(tmp_path), transport=transport)

    link = provider.create_connect_link("workspace-a", "gmail")
    assert link.startswith("https://accounts.google.com/")
    assert transport.user_id.startswith("fxo_") and "workspace-a" not in transport.user_id
    assert provider.list_accounts("workspace-a") == [{
        "id": "ca_owned", "name": "Compte autorisé", "app": "gmail",
        "healthy": True, "dead": False, "disconnect_supported": False,
    }]
    database = pathlib.Path(_oomol_env(tmp_path)["FLUXO_OOMOL_CONNECTION_DB"])
    assert database.stat().st_mode & 0o777 == 0o600
    raw = database.read_bytes()
    assert b"oo_proj_server_secret" not in raw
    with pytest.raises(NotImplementedError, match="non publiée"):
        provider.delete_account("workspace-a", "ca_owned")


def test_oomol_status_and_redirect_allowlist_fail_closed(tmp_path):
    status = oomol_status(_oomol_env(tmp_path))
    assert status["ready"] is True and status["disconnect"] is False
    assert "oo_proj" not in str(status)
    assert oomol_status({})["ready"] is False
    assert safe_connect_link("oomol", "gmail", "https://accounts.google.com/o/oauth2/auth")
    assert not safe_connect_link("oomol", "gmail", "https://accounts.google.com.evil.test/auth")

    class Evil(OOMOLTransport):
        def __call__(self, method, url, headers, body, timeout):
            result = super().__call__(method, url, headers, body, timeout)
            result[1]["data"]["authorizationUrl"] = "https://evil.test/oauth"
            return result

    provider = OOMOLProvider.from_env(_oomol_env(tmp_path), transport=Evil())
    with pytest.raises(OOMOLAPIError, match="invalid_connect_link"):
        provider.create_connect_link("workspace-a", "gmail")


def test_final_public_account_boundary_normalizes_known_and_safe_long_tail_slugs():
    assert public_account("composio", {
        "id": "ca_1", "app": "googledrive", "name": "Drive",
        "healthy": True, "dead": False, "disconnect_supported": True,
        "state": {"token": "secret"},
    }) == {
        "id": "ca_1", "provider": "composio", "name": "Drive",
        "app": "google_drive", "app_label": "Google Drive", "healthy": True,
        "dead": False, "disconnect_supported": True,
    }
    assert public_account("composio", {"id": "ca_2", "app": "github"})["app_label"] == "Github"
    assert public_account("composio", {"id": "ca_3", "app": "bad slug"}) is None
