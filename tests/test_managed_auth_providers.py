"""Managed OAuth providers: isolation, safe redirects and secret-free output."""
from __future__ import annotations

import json
import pathlib
import sys
from urllib.parse import parse_qs, urlsplit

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
from eval.automation_ir import Effect  # noqa: E402
from eval.managed_action_catalog import (ManagedActionCatalog,  # noqa: E402
                                         ManagedActionContract)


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
                {"slug": "github", "name": "GitHub", "auth_schemes": ["oauth2"],
                 "composio_managed_auth_schemes": ["OAUTH2"]},
                {"slug": "custom_app", "name": "Custom App", "auth_schemes": ["api_key"]},
                {"slug": "bad slug", "name": "Bad", "auth_schemes": ["oauth2"]},
            ]}
        if method == "GET" and "/toolkits/" in url:
            return 200, {
                "slug": url.rsplit("/", 1)[-1],
                "composio_managed_auth_schemes": ["OAUTH2"],
                "auth_config_details": [],
            }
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


def test_composio_lists_all_bounded_connected_account_pages_without_cross_tenant_rows():
    class PaginatedAccounts:
        def __init__(self):
            self.user_id = ""
            self.cursors = []

        def __call__(self, method, url, headers, body, timeout):
            query = parse_qs(urlsplit(url).query)
            if method == "GET" and "/auth_configs?" in url:
                return 200, {"items": []}
            if method == "POST" and url.endswith("/auth_configs"):
                return 201, {"auth_config": {"id": "ac_managed", "is_composio_managed": True}}
            if method == "GET" and url.endswith("/toolkits/gmail"):
                return 200, {"slug": "gmail", "composio_managed_auth_schemes": ["OAUTH2"]}
            if method == "POST" and url.endswith("/connected_accounts/link"):
                self.user_id = json.loads(body)["user_id"]
                return 201, {"redirect_url": "https://connect.composio.dev/link/ln_page_test"}
            if method == "GET" and "/connected_accounts?" in url:
                cursor = query.get("cursor", [""])[0]
                self.cursors.append(cursor)
                if not cursor:
                    return 200, {"items": [
                        {"id": "ca_one", "user_id": self.user_id, "status": "ACTIVE", "toolkit": {"slug": "gmail"}},
                        {"id": "ca_foreign", "user_id": "not-ours", "status": "ACTIVE", "toolkit": {"slug": "slack"}},
                    ], "next_cursor": "page_2"}
                if cursor == "page_2":
                    return 200, {"items": [
                        {"id": "ca_two", "user_id": self.user_id, "status": "ACTIVE", "toolkit": {"slug": "slack"}},
                        {"id": "ca_old", "user_id": self.user_id, "status": "EXPIRED", "toolkit": {"slug": "notion"}},
                    ], "next_cursor": None}
            raise AssertionError(f"unexpected call {method} {url}")

    transport = PaginatedAccounts()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)
    provider.create_connect_link("workspace-a", "gmail")

    accounts = provider.list_accounts("workspace-a")

    assert transport.cursors == ["", "page_2"]
    assert accounts == [
        {"id": "ca_one", "name": "Compte autorisé", "app": "gmail", "healthy": True, "dead": False, "disconnect_supported": True},
        {"id": "ca_two", "name": "Compte autorisé", "app": "slack", "healthy": True, "dead": False, "disconnect_supported": True},
        {"id": "ca_old", "name": "Compte autorisé", "app": "notion", "healthy": False, "dead": True, "disconnect_supported": True},
    ]


def test_composio_long_tail_apps_are_discoverable_but_only_exact_toolkit_connects():
    transport = ComposioTransport()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)
    assert provider.list_apps("git") == [
        {"app": "github", "native_app": "github", "label": "GitHub", "auth_mode": "oauth"},
        {
            "app": "custom_app", "native_app": "custom_app", "label": "Custom App",
            "auth_mode": "hosted_credentials",
            "connection_help": (
                "Les informations demandées seront saisies sur la page sécurisée du fournisseur."
            ),
        },
    ]
    provider.create_connect_link("workspace-a", "github")
    assert any("/toolkits/github" in call[1] for call in transport.calls)


def test_composio_oauth_catalog_is_paginated_and_never_returns_token_apps():
    class CatalogTransport:
        def __init__(self):
            self.urls = []

        def __call__(self, method, url, headers, body, timeout):
            assert method == "GET" and "/toolkits?" in url
            self.urls.append(url)
            return 200, {"items": [
                {"slug": "slack", "name": "Slack", "auth_schemes": ["oauth2"],
                 "composio_managed_auth_schemes": ["OAUTH2"]},
                {"slug": "telegram", "name": "Telegram", "auth_schemes": ["api_key"]},
                {"slug": "private_tool", "name": "Private", "auth_schemes": ["oauth2"]},
            ], "next_cursor": "cursor_next_1"}

    transport = CatalogTransport()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)
    assert provider.list_managed_oauth_apps(cursor="cursor_0", limit=999) == {
        "apps": [{
            "app": "slack", "native_app": "slack", "label": "Slack", "auth_mode": "oauth",
        }],
        "next_cursor": "cursor_next_1",
    }
    query = parse_qs(urlsplit(transport.urls[0]).query)
    assert query["managed_by"] == ["composio"]
    assert query["cursor"] == ["cursor_0"]
    assert query["limit"] == ["100"]
    with pytest.raises(ValueError, match="curseur"):
        provider.list_managed_oauth_apps(cursor="https://not-a-cursor")


def test_composio_exact_app_bypasses_fuzzy_search_results():
    class FuzzyTransport:
        def __call__(self, method, url, headers, body, timeout):
            if method == "GET" and "/toolkits?" in url:
                return 200, {"items": [{
                    "slug": "docnify", "name": "Docnify",
                    "auth_schemes": ["api_key"],
                }]}
            if method == "GET" and url.endswith("/toolkits/trello"):
                return 200, {
                    "slug": "trello", "name": "Trello",
                    "auth_schemes": ["oauth2"],
                    "composio_managed_auth_schemes": ["OAUTH2"],
                }
            raise AssertionError(f"unexpected call {method} {url}")

    provider = ComposioProvider.from_env(
        _composio_env(), transport=FuzzyTransport(),
    )
    assert provider.list_apps("trello")[0]["app"] == "docnify"
    assert provider.get_app("trello") == {
        "app": "trello", "native_app": "trello",
        "label": "Trello", "auth_mode": "oauth",
    }


def test_composio_telegram_uses_validated_bot_token_without_returning_it():
    token = "123456789:" + "A" * 35

    class TelegramTransport:
        def __init__(self):
            self.calls = []

        def __call__(self, method, url, headers, body, timeout):
            payload = json.loads(body) if body else None
            self.calls.append((method, url, payload))
            if method == "GET" and "/toolkits/telegram" in url:
                return 200, {"slug": "telegram"}
            if method == "GET" and "/connected_accounts?" in url:
                return 200, {"items": []}
            if method == "GET" and "/auth_configs?" in url:
                return 200, {"items": []}
            if method == "POST" and url.endswith("/api/v3/auth_configs"):
                assert payload["auth_config"] == {
                    "type": "use_custom_auth", "authScheme": "API_KEY",
                    "name": "Fluxo Telegram Bot", "credentials": {},
                }
                return 201, {"auth_config": {"id": "ac_telegram"}}
            if method == "POST" and url.endswith("/api/v3/connected_accounts"):
                assert payload["connection"]["state"]["val"]["generic_api_key"] == token
                return 201, {"id": "ca_telegram"}
            raise AssertionError(f"unexpected Telegram call {method} {url}")

    validated = []
    transport = TelegramTransport()
    provider = ComposioProvider.from_env(
        _composio_env(), transport=transport,
        telegram_validator=lambda value, timeout: validated.append((value, timeout)) or {"valid": True},
    )
    assert provider.create_api_key_account("workspace-a", "telegram", token) is None
    assert validated == [(token, 20.0)]
    assert token not in repr(provider)


def test_composio_telegram_catalog_exposes_token_help_not_a_fake_oauth():
    class TelegramCatalog:
        def __call__(self, method, url, headers, body, timeout):
            assert method == "GET" and "/toolkits?" in url
            return 200, {"items": [{
                "slug": "telegram", "name": "Telegram", "auth_schemes": ["API_KEY"],
                "composio_managed_auth_schemes": [],
            }]}

    provider = ComposioProvider.from_env(_composio_env(), transport=TelegramCatalog())
    assert provider.list_apps("telegram") == [{
        "app": "telegram", "native_app": "telegram", "label": "Telegram",
        "auth_mode": "token", "credential_label": "Jeton du bot Telegram",
        "credential_help": "Créez ou copiez ce jeton auprès de @BotFather.",
    }]


def test_composio_shopify_uses_hosted_credentials_without_exposing_token_fields():
    class ShopifyTransport:
        def __init__(self):
            self.calls = []

        def __call__(self, method, url, headers, body, timeout):
            payload = json.loads(body) if body else None
            self.calls.append((method, url, payload))
            if method == "GET" and "/toolkits/shopify" in url:
                return 200, {
                    "slug": "shopify", "composio_managed_auth_schemes": [],
                    "auth_config_details": [{
                        "name": "API_KEY", "mode": "API_KEY", "fields": {
                            "auth_config_creation": {"required": [], "optional": []},
                            "connected_account_initiation": {"required": [
                                {"name": "subdomain", "is_secret": False},
                                {"name": "generic_api_key", "is_secret": True},
                            ], "optional": []},
                        },
                    }],
                }
            if method == "GET" and "/auth_configs?" in url:
                return 200, {"items": []}
            if method == "POST" and url.endswith("/api/v3/auth_configs"):
                assert payload["auth_config"] == {
                    "type": "use_custom_auth", "authScheme": "API_KEY",
                    "name": "Fluxo Shopify API_KEY", "credentials": {},
                }
                return 201, {"auth_config": {"id": "ac_shopify"}}
            if method == "POST" and url.endswith("/connected_accounts/link"):
                assert payload["auth_config_id"] == "ac_shopify"
                assert "generic_api_key" not in str(payload)
                return 201, {"redirect_url": "https://connect.composio.dev/link/ln_shopify"}
            raise AssertionError(f"unexpected Shopify call {method} {url}")

    transport = ShopifyTransport()
    provider = ComposioProvider.from_env(_composio_env(), transport=transport)
    assert provider.create_connect_link("workspace-a", "shopify") == \
        "https://connect.composio.dev/link/ln_shopify"
    assert "shpat_" not in str(transport.calls)


def test_composio_refuses_toolkit_requiring_fluxo_owned_oauth_credentials():
    class OwnOAuthTransport:
        def __call__(self, method, url, headers, body, timeout):
            assert method == "GET" and "/toolkits/private_crm" in url
            return 200, {
                "slug": "private_crm", "composio_managed_auth_schemes": [],
                "auth_config_details": [{
                    "name": "OAuth2", "mode": "OAUTH2", "fields": {
                        "auth_config_creation": {"required": [
                            {"name": "client_id"}, {"name": "client_secret"},
                        ]},
                        "connected_account_initiation": {"required": []},
                    },
                }],
            }

    provider = ComposioProvider.from_env(_composio_env(), transport=OwnOAuthTransport())
    with pytest.raises(ComposioAPIError) as raised:
        provider.create_connect_link("workspace-a", "private_crm")
    assert raised.value.category == "auth_setup_required"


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


def test_composio_executes_an_exact_reviewed_long_tail_contract():
    """A reviewed Airtable read must not be blocked by the pilot UI aliases."""
    contract = ManagedActionContract(
        provider="composio", operation="airtable.list_bases", app="airtable",
        component_key="airtable.list_bases", component_version="1.0.0",
        provider_action="AIRTABLE_LIST_BASES", provider_version="20260721_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )

    class LongTailTransport:
        def __call__(self, method, url, headers, body, timeout):
            if method == "GET" and "/connected_accounts?" in url:
                user_id = parse_qs(urlsplit(url).query)["user_ids"][0]
                return 200, {"items": [{
                    "id": "ca_airtable", "user_id": user_id,
                    "alias": "Airtable", "status": "ACTIVE",
                    "toolkit": {"slug": "airtable"},
                }]}
            if method == "GET" and "/tools/AIRTABLE_LIST_BASES?" in url:
                return 200, {
                    "slug": "AIRTABLE_LIST_BASES", "version": "20260721_00",
                    "toolkit": {"slug": "airtable"},
                    "input_parameters": {"type": "object", "properties": {}},
                    "output_parameters": {"type": "object", "properties": {
                        "bases": {"type": "array"},
                    }},
                    "scopes": ["schema.bases:read"],
                }
            if method == "POST" and "/tools/execute/AIRTABLE_LIST_BASES" in url:
                return 200, {"successful": True, "data": {"bases": []}}
            raise AssertionError(f"unexpected Composio call {method} {url}")

    provider = ComposioProvider.from_env(
        _composio_env(), transport=LongTailTransport(),
        catalog=ManagedActionCatalog([contract]),
    )
    assert provider.execute_action(
        "workspace-a", "airtable.list_bases", "1.0.0", "ca_airtable", {},
    ) == {"bases": []}


def test_reviewed_read_can_execute_with_broad_oauth_scope() -> None:
    """Broad scopes quarantine discovery, not an exact reviewed contract."""
    contract = ManagedActionContract(
        provider="composio", operation="gmail.list_messages", app="gmail",
        component_key="gmail.list_messages", component_version="1.0.0",
        provider_action="GMAIL_LIST_MESSAGES", provider_version="20260721_00",
        effect=Effect.READ, allowed_inputs=frozenset({"max_results"}),
        required_inputs=frozenset(),
    )

    class BroadScopeTransport:
        def __call__(self, method, url, headers, body, timeout):
            if method == "GET" and "/connected_accounts?" in url:
                user_id = parse_qs(urlsplit(url).query)["user_ids"][0]
                return 200, {"items": [{
                    "id": "ca_gmail", "user_id": user_id, "status": "ACTIVE",
                    "toolkit": {"slug": "gmail"},
                }]}
            if method == "GET" and "/tools/GMAIL_LIST_MESSAGES?" in url:
                return 200, {
                    "slug": "GMAIL_LIST_MESSAGES", "version": "20260721_00",
                    "toolkit": {"slug": "gmail"},
                    "input_parameters": {"type": "object", "properties": {
                        "max_results": {"type": "integer"},
                    }},
                    "output_parameters": {"type": "object", "properties": {
                        "messages": {"type": "array"},
                    }},
                    "scopes": ["https://www.googleapis.com/auth/gmail.modify"],
                }
            if method == "POST" and "/tools/execute/GMAIL_LIST_MESSAGES" in url:
                return 200, {"successful": True, "data": {"messages": []}}
            raise AssertionError(f"unexpected Composio call {method} {url}")

    provider = ComposioProvider.from_env(
        _composio_env(), transport=BroadScopeTransport(),
        catalog=ManagedActionCatalog([contract]),
    )
    assert provider.execute_action(
        "workspace-a", "gmail.list_messages", "1.0.0", "ca_gmail",
        {"max_results": 1},
    ) == {"messages": []}


def test_composio_execution_rejects_live_app_or_version_drift_before_call():
    contract = ManagedActionContract(
        provider="composio", operation="airtable.list_bases", app="airtable",
        component_key="airtable.list_bases", component_version="1.0.0",
        provider_action="AIRTABLE_LIST_BASES", provider_version="20260721_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )

    class DriftTransport:
        def __call__(self, method, url, headers, body, timeout):
            if method == "GET" and "/connected_accounts?" in url:
                user_id = parse_qs(urlsplit(url).query)["user_ids"][0]
                return 200, {"items": [{
                    "id": "ca_airtable", "user_id": user_id, "status": "ACTIVE",
                    "toolkit": {"slug": "airtable"},
                }]}
            if method == "GET" and "/tools/AIRTABLE_LIST_BASES?" in url:
                return 200, {
                    "slug": "AIRTABLE_LIST_BASES", "version": "20260722_00",
                    "toolkit": {"slug": "github"},
                    "input_parameters": {"type": "object", "properties": {}},
                    "output_parameters": {"type": "object", "properties": {}},
                    "scopes": ["schema.bases:read"],
                }
            raise AssertionError("provider execution must stop before the POST")

    provider = ComposioProvider.from_env(
        _composio_env(), transport=DriftTransport(),
        catalog=ManagedActionCatalog([contract]),
    )
    with pytest.raises(ComposioAPIError, match="tool_contract_changed"):
        provider.execute_action(
            "workspace-a", "airtable.list_bases", "1.0.0", "ca_airtable", {},
        )


def test_composio_hot_reloads_certified_authority_for_long_lived_worker():
    provider = ComposioProvider.from_env(
        _composio_env(), transport=ComposioTransport(),
        catalog=ManagedActionCatalog(),
    )
    assert provider.effect_for_action("airtable.list_bases", "1.0.0") is None
    contract = ManagedActionContract(
        provider="composio", operation="airtable.list_bases", app="airtable",
        component_key="airtable.list_bases", component_version="1.0.0",
        provider_action="AIRTABLE_LIST_BASES", provider_version="20260721_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )
    provider.replace_catalog(ManagedActionCatalog([contract]))
    assert provider.effect_for_action("airtable.list_bases", "1.0.0") == "read"
    with pytest.raises(TypeError, match="catalogue managé invalide"):
        provider.replace_catalog(object())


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
