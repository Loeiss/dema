"""Pipedream adapter invariants: least privilege, isolation and no credentials."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from integrations.pipedream import (  # noqa: E402
    CONNECT_SCOPE,
    SERVER_SCOPE,
    PipedreamAPIError,
    PipedreamProvider,
    public_status,
)


def _env(**overrides):
    values = {
        "PIPEDREAM_CLIENT_ID": "client-public-id",
        "PIPEDREAM_CLIENT_SECRET": "server-secret-never-returned",
        "PIPEDREAM_PROJECT_ID": "proj_Abc123",
        "PIPEDREAM_ENVIRONMENT": "development",
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
    }
    values.update(overrides)
    return values


class FakeTransport:
    def __init__(self):
        self.calls = []
        self.account_external_id = None

    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else None
        self.calls.append({
            "method": method, "url": url, "headers": dict(headers),
            "payload": payload, "timeout": timeout,
        })
        if url.endswith("/v1/oauth/token"):
            return 200, {"access_token": "server-access-token", "expires_in": 3600}
        if url.endswith("/tokens"):
            self.account_external_id = payload["external_user_id"]
            return 200, {
                "token": "short-connect-token",
                "expires_at": "2030-01-01T00:00:00Z",
                "connect_link_url": (
                    "https://pipedream.com/_static/connect.html"
                    "?token=short-connect-token&connectLink=true"
                ),
            }
        if "/accounts?" in url:
            return 200, {"data": [{
                "id": "apn_accountA",
                "name": "Workspace account",
                "external_id": self.account_external_id,
                "healthy": True,
                "dead": False,
                "app": {"name_slug": "google_sheets", "name": "Google Sheets"},
                "authorized_scopes": ["spreadsheets.readonly"],
                "credentials": {"oauth_access_token": "must-not-leak"},
            }, {
                "id": "apn_foreign",
                "name": "Other tenant",
                "external_id": "another-external-user",
                "app": {"name_slug": "notion", "name": "Notion"},
            }]}
        if "/actions/google_sheets-get-values?" in url:
            return 200, {"data": {
                "key": "google_sheets-get-values",
                "version": "0.4.2",
                "configurable_props": [{"name": "googleSheets", "type": "app"}],
                "annotations": {"readOnlyHint": True, "destructiveHint": False},
            }}
        if url.endswith("/actions/run"):
            return 200, {"ret": [{"company": "Fluxo"}], "exports": {}, "os": []}
        if method == "DELETE" and "/accounts/apn_accountA" in url:
            return 204, {}
        raise AssertionError(f"unexpected fake request: {method} {url}")


def _provider():
    transport = FakeTransport()
    provider = PipedreamProvider.from_env(
        _env(), transport=transport, clock=lambda: 1000.0,
        read_action_allowlist={("google_sheets-get-values", "0.4.2")},
    )
    # Create once so the fake knows the opaque workspace identity used later.
    provider.create_connect_link("workspace-a", "google_sheets")
    return provider, transport


def test_public_status_requires_complete_safe_configuration_without_leaking_ids():
    missing = public_status({})
    assert missing["ready"] is False

    ready = public_status(_env())
    assert ready == {
        "provider": "pipedream",
        "label": "Applications connectées",
        "ready": True,
        "environment": "development",
        "mode": "managed_auth",
        "writes_ready": False,
    }
    assert "server-secret" not in str(ready)
    assert "proj_" not in str(ready)
    assert public_status(_env(PIPEDREAM_ENVIRONMENT="broken"))["ready"] is False
    assert public_status(_env(FLUXO_PUBLIC_BASE_URL="https://app.fluxo.test\\@evil.test"))["ready"] is False
    assert public_status(_env(PIPEDREAM_READ_ACTIONS="not-versioned"))["ready"] is False


def test_connect_token_is_workspace_derived_short_lived_and_least_privilege():
    provider, transport = _provider()
    token_call = next(call for call in transport.calls if call["url"].endswith("/tokens"))
    payload = token_call["payload"]

    assert payload["external_user_id"].startswith("fxw_")
    assert "workspace-a" not in payload["external_user_id"]
    assert payload["expires_in"] == 600
    assert payload["scope"] == CONNECT_SCOPE
    assert payload["allowed_origins"] == ["http://localhost:8800"]
    assert "app=google_sheets" in provider.create_connect_link(
        "workspace-a", "google_sheets"
    )
    assert "*" not in SERVER_SCOPE.split()
    oauth_call = transport.calls[0]
    assert oauth_call["payload"]["scope"] == SERVER_SCOPE
    assert "Authorization" not in oauth_call["headers"]


def test_accounts_are_tenant_scoped_and_credentials_are_never_returned():
    provider, _transport = _provider()

    accounts = provider.list_accounts("workspace-a")

    assert [account["id"] for account in accounts] == ["apn_accountA"]
    assert accounts[0]["app_label"] == "Google Sheets"
    assert "credentials" not in str(accounts).lower()
    assert "must-not-leak" not in str(accounts)
    assert "external_id" not in str(accounts)


def test_delete_requires_owned_account_and_never_falls_back_to_another_tenant():
    provider, transport = _provider()

    with pytest.raises(LookupError):
        provider.delete_account("workspace-a", "apn_foreign")
    assert not any(call["method"] == "DELETE" for call in transport.calls)

    provider.delete_account("workspace-a", "apn_accountA")
    assert sum(call["method"] == "DELETE" for call in transport.calls) == 1


def test_action_uses_owned_account_and_overrides_no_auth_reference_from_inputs():
    provider, transport = _provider()

    result = provider.execute_action(
        "workspace-a", "google_sheets-get-values", "0.4.2",
        "apn_accountA", {"spreadsheetId": "sheet-1"},
    )

    run_call = next(call for call in transport.calls if call["url"].endswith("/actions/run"))
    assert run_call["payload"]["configured_props"]["googleSheets"] == {
        "authProvisionId": "apn_accountA"
    }
    assert result["ret"] == [{"company": "Fluxo"}]

    with pytest.raises(ValueError, match="coffre Fluxo"):
        provider.execute_action(
            "workspace-a", "google_sheets-get-values", "0.4.2", "apn_accountA",
            {"googleSheets": {"authProvisionId": "apn_foreign"}},
        )


def test_action_declared_read_cannot_run_without_a_server_audited_contract():
    transport = FakeTransport()
    provider = PipedreamProvider.from_env(_env(), transport=transport)

    with pytest.raises(PipedreamAPIError, match="unverified_action_effect"):
        provider.execute_action(
            "workspace-a", "google_sheets-get-values", "0.4.2",
            "apn_accountA", {"spreadsheetId": "sheet-1"},
        )

    assert not any(call["url"].endswith("/actions/run") for call in transport.calls)


def test_unpinned_action_and_untrusted_connect_redirect_are_rejected():
    provider, _transport = _provider()
    with pytest.raises(ValueError, match="version exacte"):
        provider.retrieve_action("google_sheets-get-values", "latest")

    class EvilTransport(FakeTransport):
        def __call__(self, method, url, headers, body, timeout):
            if url.endswith("/v1/oauth/token"):
                return super().__call__(method, url, headers, body, timeout)
            return 200, {
                "token": "short", "expires_at": "2030-01-01T00:00:00Z",
                "connect_link_url": "https://pipedream.com.evil.test/steal",
            }

    evil = PipedreamProvider.from_env(_env(), transport=EvilTransport())
    with pytest.raises(PipedreamAPIError, match="invalid_connect_link"):
        evil.create_connect_link("workspace-a", "google_sheets")


def test_connect_link_requires_and_safely_encodes_an_explicit_app():
    provider, _transport = _provider()
    with pytest.raises(ValueError, match="app"):
        provider.create_connect_link("workspace-a", "../google_drive")
    with pytest.raises(ValueError, match="app"):
        provider.create_connect_link("workspace-a", "")


@pytest.mark.parametrize("link", [
    "https://pipedream.com/connect?token=short&connectLink=true",
    "https://connect.pipedream.com/_static/connect.html?token=short&connectLink=true",
    "https://pipedream.com/_static/connect.html?token=short",
    "https://pipedream.com/_static/connect.html?token=short&connectLink=true#fragment",
])
def test_connect_link_rejects_any_non_official_hosted_contract(link):
    class ChangedLinkTransport(FakeTransport):
        def __call__(self, method, url, headers, body, timeout):
            if url.endswith("/v1/oauth/token"):
                return super().__call__(method, url, headers, body, timeout)
            if url.endswith("/tokens"):
                return 200, {
                    "token": "short", "expires_at": "2030-01-01T00:00:00Z",
                    "connect_link_url": link,
                }
            return super().__call__(method, url, headers, body, timeout)

    provider = PipedreamProvider.from_env(
        _env(), transport=ChangedLinkTransport(),
    )
    with pytest.raises(PipedreamAPIError, match="invalid_connect_link"):
        provider.create_connect_link("workspace-a", "google_drive")


def test_execute_rechecks_exact_version_and_live_read_annotations():
    class ChangedDefinitionTransport(FakeTransport):
        def __init__(self, *, version="0.4.2", annotations=None):
            super().__init__()
            self.version = version
            self.annotations = annotations or {
                "readOnlyHint": True, "destructiveHint": False,
            }

        def __call__(self, method, url, headers, body, timeout):
            if "/actions/google_sheets-get-values?" in url:
                return 200, {"data": {
                    "key": "google_sheets-get-values",
                    "version": self.version,
                    "configurable_props": [{"name": "googleSheets", "type": "app"}],
                    "annotations": self.annotations,
                }}
            return super().__call__(method, url, headers, body, timeout)

    changed = ChangedDefinitionTransport(version="0.4.3")
    provider = PipedreamProvider.from_env(
        _env(), transport=changed,
        read_action_allowlist={("google_sheets-get-values", "0.4.2")},
    )
    with pytest.raises(PipedreamAPIError, match="component_contract_mismatch"):
        provider.execute_action(
            "workspace-a", "google_sheets-get-values", "0.4.2",
            None, {"spreadsheetId": "sheet-1"},
        )
    assert not any(call["url"].endswith("/actions/run") for call in changed.calls)

    write_changed = ChangedDefinitionTransport(annotations={
        "readOnlyHint": False, "destructiveHint": True,
    })
    provider = PipedreamProvider.from_env(
        _env(), transport=write_changed,
        read_action_allowlist={("google_sheets-get-values", "0.4.2")},
    )
    with pytest.raises(PipedreamAPIError, match="action_read_contract_changed"):
        provider.execute_action(
            "workspace-a", "google_sheets-get-values", "0.4.2",
            None, {"spreadsheetId": "sheet-1"},
        )
    assert not any(call["url"].endswith("/actions/run") for call in write_changed.calls)


class ProductionTransport(FakeTransport):
    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else None
        if "/actions/google_sheets-upsert-row?" in url:
            self.calls.append({
                "method": method, "url": url, "headers": dict(headers),
                "payload": payload, "timeout": timeout,
            })
            return 200, {"data": {
                "key": "google_sheets-upsert-row",
                "version": "0.1.20",
                "configurable_props": [{
                    "name": "googleSheets", "type": "app", "app": "google_sheets",
                }],
                "annotations": {"readOnlyHint": False, "destructiveHint": True},
            }}
        if url.endswith("/v1/connect/components/props"):
            self.calls.append({
                "method": method, "url": url, "headers": dict(headers),
                "payload": payload, "timeout": timeout,
            })
            return 200, {"dynamicProps": {
                "id": "dyp_contractA",
                "configurableProps": [
                    {"name": "googleSheets", "type": "app"},
                    {"name": "sheetId", "type": "string"},
                ],
            }}
        return super().__call__(method, url, headers, body, timeout)


def _production_provider(*, enabled=True):
    transport = ProductionTransport()
    provider = PipedreamProvider.from_env(
        _env(PIPEDREAM_ENVIRONMENT="production", FLUXO_PUBLIC_BASE_URL="https://app.fluxo.test"),
        transport=transport,
        clock=lambda: 1000.0,
        write_action_allowlist={("google_sheets-upsert-row", "0.1.20")},
        writes_enabled=enabled,
    )
    provider.create_connect_link("workspace-a", "google_sheets")
    return provider, transport


def test_production_write_requires_exact_allowlist_environment_and_account_app():
    provider, transport = _production_provider()
    result = provider.execute_certified_action(
        "workspace-a", "google_sheets-upsert-row", "0.1.20", "apn_accountA",
        {
            "sheetId": "sheet_identifier_123", "worksheetId": 0,
            "insert": ["42"], "column": "A", "value": "42", "updates": {"A": "42"},
        },
        effect="write", execution_mode="production", expected_app="google_sheets",
    )
    assert result["ret"] == [{"company": "Fluxo"}]
    run = next(call for call in transport.calls if call["url"].endswith("/actions/run"))
    assert run["payload"]["configured_props"]["googleSheets"] == {
        "authProvisionId": "apn_accountA",
    }

    disabled, disabled_transport = _production_provider(enabled=False)
    with pytest.raises(PipedreamAPIError, match="writes_not_enabled"):
        disabled.execute_certified_action(
            "workspace-a", "google_sheets-upsert-row", "0.1.20", "apn_accountA",
            {"sheetId": "x"}, effect="write", execution_mode="production",
            expected_app="google_sheets",
        )
    assert not any(call["url"].endswith("/actions/run") for call in disabled_transport.calls)

    with pytest.raises(PipedreamAPIError, match="action_app_contract_changed"):
        provider.execute_certified_action(
            "workspace-a", "google_sheets-upsert-row", "0.1.20", "apn_accountA",
            {"sheetId": "x"}, effect="write", execution_mode="production",
            expected_app="hubspot",
        )


def test_dynamic_props_reload_is_versioned_and_tenant_bound():
    provider, transport = _production_provider()
    result = provider.reload_action_props(
        "workspace-a", "google_sheets-upsert-row", "0.1.20", "apn_accountA",
        {"sheetId": "sheet_identifier_123"}, expected_app="google_sheets",
    )
    assert result == {
        "dynamic_props_id": "dyp_contractA",
        "prop_names": ["googleSheets", "sheetId"],
    }
    call = next(call for call in transport.calls
                if call["url"].endswith("/v1/connect/components/props"))
    assert call["payload"]["version"] == "0.1.20"
    assert call["payload"]["configured_props"]["googleSheets"] == {
        "authProvisionId": "apn_accountA",
    }
    with pytest.raises(ValueError, match="coffre Fluxo"):
        provider.reload_action_props(
            "workspace-a", "google_sheets-upsert-row", "0.1.20", "apn_accountA",
            {"googleSheets": {"authProvisionId": "apn_other"}},
            expected_app="google_sheets",
        )
