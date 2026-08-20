from __future__ import annotations

from eval.managed_trigger_catalog import ManagedTriggerCatalog, ManagedTriggerError


def test_trigger_catalog_exposes_reviewed_first_party_events() -> None:
    catalog = ManagedTriggerCatalog()
    assert len(catalog.contracts()) == 11
    assert catalog.require_operation("fluxo.public_webhook").provider == "fluxo"
    assert catalog.require_operation("gmail.new_message").provider_version == "20260721_00"
    assert catalog.require_operation("slack.channel_message").app == "slack"
    assert catalog.require_operation("notion.page_created").app == "notion"
    assert catalog.require_operation("google_sheets.new_rows").app == "google_sheets"
    assert catalog.require_operation("stripe.payment_failed").provider_slug == (
        "STRIPE_PAYMENT_FAILED_TRIGGER"
    )
    assert catalog.require_operation("stripe.invoice_payment_succeeded").provider_version == (
        "20260817_00"
    )


def test_trigger_config_fails_closed() -> None:
    contract = ManagedTriggerCatalog().require_operation("gmail.new_message")
    assert contract.validate_config({"interval": 2, "query": "is:unread"})["interval"] == 2
    for invalid in ({"secret": "x"}, {"interval": 0}, {"interval": 2000}):
        try:
            contract.validate_config(invalid)
        except ManagedTriggerError:
            pass
        else:  # pragma: no cover
            raise AssertionError("unsafe trigger configuration accepted")


def test_composio_trigger_revalidates_definition_and_tenant_account() -> None:
    from integrations.composio import ComposioConfig, ComposioProvider

    calls = []

    def transport(method, url, _headers, body, _timeout):
        calls.append((method, url, body))
        if "/connected_accounts?" in url:
            return 200, {"items": [{
                "id": "ca_owned", "user_id": "fxc_" + "0" * 64,
                "toolkit": {"slug": "gmail"}, "status": "ACTIVE",
            }]}
        raise AssertionError(url)

    provider = ComposioProvider(
        ComposioConfig("key", "development", "http://localhost:8800"),
        transport=transport,
    )
    # Use provider's real tenant hash in the fixture without exposing any secret.
    import integrations.composio as module
    owner = module._external_user_id("workspace-a")

    def complete_transport(method, url, _headers, body, _timeout):
        calls.append((method, url, body))
        if "/connected_accounts?" in url:
            return 200, {"items": [{"id": "ca_owned", "user_id": owner,
                                    "toolkit": {"slug": "gmail"}, "status": "ACTIVE"}]}
        if "/triggers_types/" in url:
            return 200, {"slug": "GMAIL_NEW_GMAIL_MESSAGE", "version": "20260721_00"}
        if "/trigger_instances/" in url:
            return 201, {"trigger_id": "ti_reviewed"}
        raise AssertionError(url)

    provider._transport = complete_transport
    result = provider.create_trigger("workspace-a", "gmail.new_message", {"interval": 2})
    assert result == {
        "id": "ti_reviewed", "operation": "gmail.new_message",
        "slug": "GMAIL_NEW_GMAIL_MESSAGE", "state": "active",
    }
    assert b'"connected_account_id":"ca_owned"' in calls[-1][2]


def test_composio_deletes_only_a_tenant_owned_trigger() -> None:
    from integrations.composio import ComposioConfig, ComposioProvider, _external_user_id

    owner = _external_user_id("workspace-a")
    calls = []

    def transport(method, url, _headers, _body, _timeout):
        calls.append((method, url))
        if method == "GET":
            return 200, {"items": [{"id": "ti_owned", "user_id": owner}]}
        if method == "DELETE":
            return 204, {}
        raise AssertionError((method, url))

    provider = ComposioProvider(
        ComposioConfig("key", "development", "http://localhost:8800"),
        transport=transport,
    )
    provider.delete_trigger("workspace-a", "ti_owned")
    assert calls[-1][0] == "DELETE"

    def foreign(method, url, _headers, _body, _timeout):
        return 200, {"items": [{"id": "ti_owned", "user_id": "other"}]}

    provider._transport = foreign
    try:
        provider.delete_trigger("workspace-a", "ti_owned")
    except LookupError:
        pass
    else:  # pragma: no cover
        raise AssertionError("cross-tenant trigger deletion accepted")
