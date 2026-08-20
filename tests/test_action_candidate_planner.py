from __future__ import annotations

import json
import os

import pytest

from eval.action_candidate_planner import (
    AUTHORITY, CandidateAction, CandidateActionCatalog, CandidateCatalogError,
    automatic_read_preflight_selection, automatic_sandbox_preflight_selection,
    capability_review_status, capability_selection_prompt, parse_candidate_selection,
    detects_pure_compute_request, parse_capability_selection,
)
from eval.automation_ir import Effect
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract


def _candidate(action="HUBSPOT_SEARCH_CONTACTS", effect="read", eligible=True):
    return CandidateAction(
        provider="composio", app="hubspot", action=action, version="20260812_00",
        name="Search contacts", effect=effect,
        status="read_sandbox_candidate" if eligible else "quarantined_write",
        sandbox_read_eligible=eligible, managed_auth_available=True,
        required_inputs=("query",),
    )


def test_shortlist_prefers_exact_requested_application():
    catalog = CandidateActionCatalog([
        _candidate(),
        CandidateAction("composio", "slack", "SLACK_LIST_CHANNELS", "20260812_00",
                        "List channels", "read", "read_sandbox_candidate", True, True, ()),
    ])
    rows = catalog.shortlist("Cherche les contacts HubSpot appelés", limit=10)
    assert rows[0].app == "hubspot"
    assert rows[0].prompt_dict() == {
        "candidate_id": rows[0].key, "application": "hubspot",
        "action": "HUBSPOT_SEARCH_CONTACTS", "name": "Search contacts",
        "effect": "read", "summary": "", "required_inputs": ["query"],
        "preflight": "automatic_real_read", "connection": "managed_oauth",
        "upstream_reference": "provider_schema",
    }


def test_requested_apps_are_derived_from_catalog_without_a_hand_alias_list():
    catalog = CandidateActionCatalog([
        _candidate(),
        CandidateAction(
            "composio", "googledrive", "GOOGLEDRIVE_FIND_FILE", "20260812_00",
            "Find files", "read", "read_sandbox_candidate", True, True, (),
            "Search files in Google Drive",
        ),
        CandidateAction(
            "composio", "asana", "ASANA_LIST_TASKS", "20260812_00",
            "List tasks", "read", "read_sandbox_candidate", True, True, (),
            "List tasks in an Asana workspace",
        ),
    ])
    assert catalog.requested_apps(
        "Recherche un fichier Google Drive puis liste mes tâches Asana"
    ) == frozenset({"googledrive", "asana"})
    assert catalog.requested_apps(
        "Envoyer le résultat à client@gmail.com"
    ) == frozenset()


def test_common_business_word_is_not_treated_as_an_app_without_explicit_context():
    catalog = CandidateActionCatalog([
        CandidateAction(
            "composio", "segment", "SEGMENT_TRACK_EVENT", "20260812_00",
            "Track event", "write", "quarantined_write", False, True, (),
        ),
    ])
    assert catalog.requested_apps(
        "Router le lead selon le pays, le segment et la charge"
    ) == frozenset()
    assert catalog.requested_apps("Envoie cet événement via Segment") == frozenset({"segment"})


def test_candidate_summary_is_bounded_and_visible_but_never_authoritative(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY,
        "candidates": [{
            "provider": "composio", "app": "slack",
            "action": "SLACK_LIST_MESSAGES", "version": "20260812_00",
            "name": "List messages", "description": "Read recent Slack messages",
            "effect": "read", "status": "read_sandbox_candidate",
            "sandbox_read_eligible": True, "managed_auth_available": True,
            "inputs": [],
        }],
    }))
    path.chmod(0o600)
    row = CandidateActionCatalog.from_file(path).shortlist(
        "Lis les messages Slack"
    )[0]
    assert row.prompt_dict()["summary"] == "Read recent Slack messages"


def test_official_n8n_reference_enables_preflight_not_unconditional_execution(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY,
        "candidates": [{
            "provider": "composio", "app": "slack",
            "action": "SLACK_LIST_CHANNELS", "version": "20260812_00",
            "name": "List channels", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True,
            "n8n_reference": {"matched": True, "nodes": ["Slack"]},
            "inputs": [],
        }],
    }))
    path.chmod(0o600)
    row = CandidateActionCatalog.from_file(path).shortlist("Liste les canaux Slack")[0]
    assert row.upstream_n8n_supported is True
    assert row.automatic_read_preflight_eligible is True
    assert row.prompt_dict()["upstream_reference"] == "n8n_official"
    assert row.prompt_dict()["preflight"] == "automatic_real_read"


def test_sandbox_selection_does_not_require_managed_auth() -> None:
    unmanaged = CandidateAction(
        "composio", "sora", "OPENAI_CREATE_VIDEO", "v1", "Create video",
        "write", "quarantined_write", False, False, ("prompt",),
        schema_hash="a" * 64,
    )
    managed = ManagedActionCatalog()
    assert unmanaged.automatic_read_preflight_eligible is False
    assert unmanaged.synthetic_sandbox_eligible is True
    assert unmanaged.prompt_dict()["preflight"] == "synthetic_sandbox"
    assert unmanaged.prompt_dict()["connection"] == "customer_auth_configuration_required"
    assert automatic_sandbox_preflight_selection((unmanaged,), managed) == (unmanaged,)


def test_recovery_selection_keeps_only_exact_safe_unpromoted_reads() -> None:
    root = CandidateAction(
        "composio", "asana", "ASANA_LIST_PROJECTS", "v1", "List projects",
        "read", "read_sandbox_candidate", True, True, (),
    )
    dependent = CandidateAction(
        "composio", "asana", "ASANA_LIST_TASKS", "v1", "List tasks",
        "read", "read_sandbox_candidate", True, True, ("project_gid",),
    )
    write = CandidateAction(
        "composio", "asana", "ASANA_CREATE_TASK", "v1", "Create task",
        "write", "quarantined_write", False, True, (),
    )
    managed = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="asana.list_projects", app="asana",
        component_key="asana.list_projects", component_version="1.0.0",
        provider_action="ASANA_LIST_PROJECTS", provider_version="v1",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )])
    assert automatic_read_preflight_selection(
        [dependent, write, root], managed,
    ) == (dependent,)


def test_planner_can_select_only_exact_supplied_candidate():
    row = _candidate()
    assert parse_candidate_selection({
        "applicable": False, "candidate_actions": [row.key],
    }, [row]) == (row,)
    with pytest.raises(CandidateCatalogError, match="hors shortlist"):
        parse_candidate_selection({
            "applicable": False,
            "candidate_actions": ["composio:gmail:GMAIL_SEND_EMAIL@20260812_00"],
        }, [row])
    with pytest.raises(CandidateCatalogError, match="mélangée"):
        parse_candidate_selection({
            "applicable": False, "candidate_actions": [row.key],
            "missing_values": [{"key": "query", "question": "Quelle recherche ?"}],
        }, [row])


def test_legacy_candidate_parser_rejects_an_exact_promoted_action():
    row = _candidate()
    managed = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="hubspot.search_contacts", app="hubspot",
        component_key="hubspot.search_contacts", component_version="1.0.0",
        provider_action=row.action, provider_version=row.version,
        effect=Effect.READ, allowed_inputs=frozenset({"query"}),
        required_inputs=frozenset({"query"}),
    )])
    with pytest.raises(CandidateCatalogError, match="déjà certifiée"):
        parse_candidate_selection({
            "applicable": False, "candidate_actions": [row.key],
        }, [row], managed=managed)


def test_snapshot_requires_private_permissions_and_candidate_authority(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY,
        "candidates": [{
            "provider": "composio", "app": "hubspot",
            "action": "HUBSPOT_SEARCH_CONTACTS", "version": "20260812_00",
            "name": "Search contacts", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True,
            "inputs": [{"name": "query", "type": "string", "required": True}],
        }],
    }))
    path.chmod(0o600)
    assert len(CandidateActionCatalog.from_file(path)) == 1
    path.chmod(0o644)
    with pytest.raises(CandidateCatalogError, match="permissions"):
        CandidateActionCatalog.from_file(path)
    path.chmod(0o600)
    path.write_text(path.read_text().replace(AUTHORITY, "execution_authority"))
    os.chmod(path, 0o600)
    with pytest.raises(CandidateCatalogError, match="autorité"):
        CandidateActionCatalog.from_file(path)


def test_capability_selection_separates_certified_and_candidate_authority():
    managed = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="slack.list_channels", app="slack",
        component_key="slack.list_channels", component_version="1.0.0",
        provider_action="SLACK_LIST_CHANNELS", provider_version="20260812_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )])
    candidate = _candidate("HUBSPOT_SEARCH_CONTACTS")
    slack_candidate = CandidateAction(
        "composio", "slack", "SLACK_SEARCH_MESSAGES", "20260812_00",
        "Search messages", "read", "read_sandbox_candidate", True, True,
        ("query",),
    )
    prompt = capability_selection_prompt(
        "Liste Slack puis HubSpot", "", managed, "composio",
        [candidate, slack_candidate],
    )
    assert "sans encore configurer leurs valeurs" in prompt
    assert "sans identifiant client" in prompt
    assert "identifiant découvrable" in prompt
    assert '"allowed_inputs": []' in prompt
    assert '"required_inputs": []' in prompt
    result = parse_capability_selection({
        "covered": True, "certified_operations": ["slack.list_channels"],
        "candidate_actions": [candidate.key], "missing_capabilities": [],
    }, managed, "composio", [candidate, slack_candidate])
    assert result["candidate_actions"] == (candidate,)
    assert capability_review_status(result) == "certification_required"
    assert capability_review_status({
        **result, "missing_capabilities": ["une capacité exacte"],
    }) == "certification_and_capability_gap"
    assert capability_review_status({
        **result, "candidate_actions": (), "covered": False,
        "missing_capabilities": ["une capacité exacte"],
    }) == "capability_gap"
    assert capability_review_status({
        **result, "candidate_actions": (), "covered": True,
    }) == "covered"
    with pytest.raises(CandidateCatalogError, match="inventée"):
        parse_capability_selection({
            "covered": True, "certified_operations": ["slack.delete_everything"],
            "candidate_actions": [], "missing_capabilities": [],
        }, managed, "composio", [candidate, slack_candidate])


def test_promoted_exact_provider_action_is_hidden_and_rejected_as_candidate():
    promoted = _candidate("HUBSPOT_SEARCH_CONTACTS")
    other_version = CandidateAction(
        provider=promoted.provider, app=promoted.app, action=promoted.action,
        version="20260813_00", name=promoted.name, effect=promoted.effect,
        status=promoted.status, sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=promoted.required_inputs,
    )
    managed = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="hubspot.search_contacts", app="hubspot",
        component_key="hubspot.search_contacts", component_version="1.0.0",
        provider_action=promoted.action, provider_version=promoted.version,
        effect=Effect.READ, allowed_inputs=frozenset({"query"}),
        required_inputs=frozenset({"query"}),
    )])

    prompt = capability_selection_prompt(
        "Cherche des contacts HubSpot", "", managed, "composio",
        [promoted, other_version],
    )
    assert promoted.key not in prompt
    assert other_version.key in prompt

    with pytest.raises(CandidateCatalogError, match="déjà certifiée"):
        parse_capability_selection({
            "covered": True,
            "certified_operations": [],
            "candidate_actions": [promoted.key],
            "missing_capabilities": [],
        }, managed, "composio", [promoted, other_version])

    result = parse_capability_selection({
        "covered": True,
        "certified_operations": [],
        "candidate_actions": [other_version.key],
        "missing_capabilities": [],
    }, managed, "composio", [promoted, other_version])
    assert result["candidate_actions"] == (other_version,)


def test_pure_compute_can_be_covered_only_by_certified_internal_runtime():
    managed = ManagedActionCatalog()
    prompt = capability_selection_prompt(
        "Rapproche deux CSV par similarité", "",
        managed, "composio", [],
        internal_capabilities=("compute.transform",),
    )
    assert "CAPACITÉS INTERNES CERTIFIÉES" in prompt
    result = parse_capability_selection({
        "covered": True,
        "certified_operations": [],
        "candidate_actions": [],
        "internal_capabilities": ["compute.transform"],
        "missing_capabilities": [],
    }, managed, "composio", [], internal_capabilities=("compute.transform",))
    assert result["covered"] is True
    assert result["internal_capabilities"] == ["compute.transform"]
    with pytest.raises(CandidateCatalogError, match="interne inventée"):
        parse_capability_selection({
            "covered": True,
            "certified_operations": [],
            "candidate_actions": [],
            "internal_capabilities": ["compute.transform"],
            "missing_capabilities": [],
        }, managed, "composio", [], internal_capabilities=())


def test_pure_compute_detector_unlocks_only_local_transformations():
    assert detects_pure_compute_request(
        "Rapproche deux fichiers CSV par similarité approximative"
    ) is True
    assert detects_pure_compute_request(
        "Rapproche deux fichiers CSV", external_apps_present=True,
    ) is False
    assert detects_pure_compute_request("Trouve des restaurants sur le web") is False
    assert detects_pure_compute_request("Lis mes contacts HubSpot") is False


def test_french_business_terms_retrieve_long_tail_reads():
    rows = [
        CandidateAction(
            "composio", "trello", "TRELLO_GET_BOARDS_CARDS_BY_ID_BOARD", "v1",
            "Get board cards", "read", "read_sandbox_candidate", True, True,
            ("idBoard",),
        ),
        CandidateAction(
            "composio", "stripe", "STRIPE_LIST_PAYMENT_INTENTS", "v1",
            "List payment intents", "read", "read_sandbox_candidate", True, True, (),
        ),
        CandidateAction(
            "composio", "shopify", "SHOPIFY_GET_ORDERS_WITH_FILTERS", "v1",
            "Get orders", "read", "read_sandbox_candidate", True, True, (),
        ),
        CandidateAction(
            "composio", "quickbooks", "QUICKBOOKS_LIST_INVOICES", "v1",
            "List invoices", "read", "read_sandbox_candidate", True, True, (),
        ),
    ]
    catalog = CandidateActionCatalog(rows)
    cases = {
        "Liste les cartes ouvertes du tableau Trello": rows[0].action,
        "Liste les paiements Stripe récents": rows[1].action,
        "Liste les commandes Shopify": rows[2].action,
        "Liste les factures QuickBooks en retard": rows[3].action,
    }
    for request, expected_action in cases.items():
        assert expected_action in {row.action for row in catalog.shortlist(request)}


def test_shortlist_reserves_value_free_discovery_reads_for_large_apps():
    direct = CandidateAction(
        "composio", "trello", "TRELLO_GET_BOARDS_CARDS_BY_ID_BOARD", "v1",
        "Get board cards", "read", "read_sandbox_candidate", True, True,
        ("idBoard",),
    )
    discovery = CandidateAction(
        "composio", "trello", "TRELLO_GET_MEMBERS_BOARDS_BY_ID_MEMBER", "v1",
        "List member boards", "read", "read_sandbox_candidate", True, True, (),
    )
    noise = [CandidateAction(
        "composio", "trello", f"TRELLO_GET_BOARD_CARDS_VARIANT_{index}", "v1",
        "Get board cards", "read", "read_sandbox_candidate", True, True,
        ("idBoard",),
    ) for index in range(25)]
    catalog = CandidateActionCatalog([direct, discovery, *noise])
    rows = catalog.shortlist("Liste les cartes du tableau Trello", limit=20)
    assert direct in rows
    assert discovery in rows
    assert len(rows) == 20


def test_capability_parser_adds_exact_discovery_for_required_resource_id():
    direct = CandidateAction(
        "composio", "asana", "ASANA_GET_TASKS_FROM_A_PROJECT", "v1",
        "Get project tasks", "read", "read_sandbox_candidate", True, True,
        ("project_gid",),
    )
    discovery = CandidateAction(
        "composio", "asana", "ASANA_GET_MULTIPLE_PROJECTS", "v1",
        "List projects", "read", "read_sandbox_candidate", True, True, (),
    )
    result = parse_capability_selection({
        "covered": True,
        "certified_operations": [],
        "candidate_actions": [direct.key],
        "missing_capabilities": [],
    }, ManagedActionCatalog(), "composio", [direct, discovery])
    assert result["candidate_actions"] == (direct, discovery)


def test_capability_selection_rejects_certified_operation_from_another_app():
    candidate = CandidateAction(
        "composio", "dropbox", "DROPBOX_FILES_SEARCH", "v1",
        "Search Dropbox files", "read", "read_sandbox_candidate", True, True,
        ("query",),
    )
    managed = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="airtable.list_bases", app="airtable",
        component_key="airtable.list_bases", component_version="1.0.0",
        provider_action="AIRTABLE_LIST_BASES", provider_version="v1",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )])
    prompt = capability_selection_prompt(
        "Recherche des PDF Dropbox", "", managed, "composio", [candidate],
    )
    assert "airtable.list_bases" not in prompt
    with pytest.raises(CandidateCatalogError, match="inventée"):
        parse_capability_selection({
            "covered": True,
            "certified_operations": ["airtable.list_bases"],
            "candidate_actions": [candidate.key],
            "missing_capabilities": [],
        }, managed, "composio", [candidate])
