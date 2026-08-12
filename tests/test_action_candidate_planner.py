from __future__ import annotations

import json
import os

import pytest

from eval.action_candidate_planner import (
    AUTHORITY, CandidateAction, CandidateActionCatalog, CandidateCatalogError,
    capability_review_status, capability_selection_prompt, parse_candidate_selection,
    parse_capability_selection,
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
        "effect": "read", "required_inputs": ["query"],
    }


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
    prompt = capability_selection_prompt(
        "Liste Slack puis HubSpot", "", managed, "composio", [candidate],
    )
    assert "sans encore configurer leurs valeurs" in prompt
    result = parse_capability_selection({
        "covered": True, "certified_operations": ["slack.list_channels"],
        "candidate_actions": [candidate.key], "missing_capabilities": [],
    }, managed, "composio", [candidate])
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
        }, managed, "composio", [candidate])
