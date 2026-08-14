from __future__ import annotations

import pytest

from eval.automation_ir import Effect
from eval.hierarchical_planner import (
    HierarchicalPlan,
    HierarchicalPlannerError,
    UniversalBlock,
    allowed_hierarchy_operations,
    binding_prompt,
    generic_discovery_operations,
    hierarchy_prompt,
    operation_block,
    validate_bound_hierarchy,
)
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract


def _catalog() -> ManagedActionCatalog:
    return ManagedActionCatalog([
        ManagedActionContract(
            provider="composio", operation="hubspot.list_contacts", app="hubspot",
            component_key="hubspot.list_contacts", component_version="1.0.0",
            provider_action="HUBSPOT_LIST_CONTACTS", provider_version="20260813_00",
            effect=Effect.READ, allowed_inputs=frozenset({"limit"}),
            required_inputs=frozenset(),
        ),
        ManagedActionContract(
            provider="composio", operation="slack.send_message", app="slack",
            component_key="slack.send_message", component_version="1.0.0",
            provider_action="SLACK_SEND_MESSAGE", provider_version="20260813_00",
            effect=Effect.WRITE, allowed_inputs=frozenset({"channel", "text"}),
            required_inputs=frozenset({"channel", "text"}),
            delivery_semantics="at_most_once",
        ),
    ])


def _hierarchy_payload() -> dict:
    return {
        "applicable": True,
        "name": "Contacts prioritaires",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "blocks": [
            {
                "step_id": "read_contacts", "block": "discover",
                "operation": "hubspot.list_contacts",
                "objective": "Lire les contacts récents", "depends_on": [],
            },
            {
                "step_id": "filter_contacts", "block": "filter",
                "operation": "data.filter",
                "objective": "Garder les contacts prioritaires",
                "depends_on": ["read_contacts"],
            },
            {
                "step_id": "notify_slack", "block": "notify",
                "operation": "slack.send_message",
                "objective": "Publier le bilan", "depends_on": ["filter_contacts"],
            },
        ],
    }


def test_operation_blocks_are_app_independent_and_effect_locked():
    assert operation_block("linear.list_issues", Effect.READ) is UniversalBlock.DISCOVER
    assert operation_block("slack.send_message", Effect.WRITE) is UniversalBlock.NOTIFY
    assert operation_block("notion.create_page", Effect.WRITE) is UniversalBlock.WRITE
    assert operation_block("data.filter") is UniversalBlock.FILTER
    assert operation_block("compute.transform") is UniversalBlock.TRANSFORM


def test_hierarchy_accepts_only_exact_server_authorized_operations_and_blocks():
    allowed = allowed_hierarchy_operations(
        _catalog(), "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    plan = HierarchicalPlan.from_mapping(_hierarchy_payload(), allowed_operations=allowed)
    assert [row.operation for row in plan.steps] == [
        "hubspot.list_contacts", "data.filter", "slack.send_message",
    ]
    invented = _hierarchy_payload()
    invented["blocks"][0]["operation"] = "hubspot.delete_everything"
    with pytest.raises(HierarchicalPlannerError):
        HierarchicalPlan.from_mapping(invented, allowed_operations=allowed)
    wrong_effect = _hierarchy_payload()
    wrong_effect["blocks"][2]["block"] = "read"
    with pytest.raises(HierarchicalPlannerError):
        HierarchicalPlan.from_mapping(wrong_effect, allowed_operations=allowed)


def test_hierarchy_rejects_forward_dependencies_and_cycles_before_binding():
    allowed = allowed_hierarchy_operations(
        _catalog(), "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    payload = _hierarchy_payload()
    payload["blocks"][0]["depends_on"] = ["notify_slack"]
    with pytest.raises(HierarchicalPlannerError, match="dépendances"):
        HierarchicalPlan.from_mapping(payload, allowed_operations=allowed)


def test_prompts_hide_provider_actions_and_separate_structure_from_values():
    prompt = hierarchy_prompt(
        "Lis HubSpot et publie dans Slack", "canal commercial", _catalog(),
        "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    assert "hubspot.list_contacts" in prompt
    assert "SLACK_SEND_MESSAGE" not in prompt
    assert "provider_version" not in prompt
    assert "sans configurer aucune valeur" in prompt
    allowed = allowed_hierarchy_operations(
        _catalog(), "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    plan = HierarchicalPlan.from_mapping(_hierarchy_payload(), allowed_operations=allowed)
    bound = binding_prompt("PROMPT STRICT", plan)
    assert "PLAN HIÉRARCHIQUE VALIDÉ ET IMMUTABLE" in bound
    assert "uniquement le LIAGE DES VALEURS" in bound


def test_bound_plan_cannot_change_operation_order_dependencies_or_trigger():
    allowed = allowed_hierarchy_operations(
        _catalog(), "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    hierarchy = HierarchicalPlan.from_mapping(
        _hierarchy_payload(), allowed_operations=allowed,
    )
    bound = {
        "applicable": True, "name": hierarchy.name,
        "trigger": hierarchy.trigger.to_dict(), "mini_software": None,
        "steps": [
            {"step_id": "read_contacts", "operation": "hubspot.list_contacts",
             "inputs": {"limit": 20}, "depends_on": []},
            {"step_id": "filter_contacts", "operation": "data.filter",
             "inputs": {"items": [], "conditions": [{"path": ["priority"],
                         "operator": "gte", "value": 75}]},
             "depends_on": ["read_contacts"]},
            {"step_id": "notify_slack", "operation": "slack.send_message",
             "inputs": {"channel": "commercial", "text": "résumé"},
             "depends_on": ["filter_contacts"], "idempotency_key": "cycle"},
        ],
    }
    validate_bound_hierarchy(bound, hierarchy)
    bound["steps"][2]["operation"] = "hubspot.list_contacts"
    with pytest.raises(HierarchicalPlannerError, match="structure"):
        validate_bound_hierarchy(bound, hierarchy)


def test_non_applicable_binding_remains_available_for_real_missing_values():
    allowed = allowed_hierarchy_operations(
        _catalog(), "composio", ["hubspot.list_contacts", "slack.send_message"],
    )
    hierarchy = HierarchicalPlan.from_mapping(
        _hierarchy_payload(), allowed_operations=allowed,
    )
    validate_bound_hierarchy({
        "applicable": False, "candidate_actions": [],
        "missing_values": [{"key": "channel", "question": "Quel canal ?"}],
    }, hierarchy)


def test_discovery_operations_are_derived_for_new_apps_without_hardcoding():
    catalog = ManagedActionCatalog([
        ManagedActionContract(
            provider="composio", operation="asana.list_projects", app="asana",
            component_key="asana.list_projects", component_version="1.0.0",
            provider_action="ASANA_LIST_PROJECTS", provider_version="20260813_00",
            effect=Effect.READ, allowed_inputs=frozenset({"limit"}),
            required_inputs=frozenset(),
        ),
        ManagedActionContract(
            provider="composio", operation="asana.get_project", app="asana",
            component_key="asana.get_project", component_version="1.0.0",
            provider_action="ASANA_GET_PROJECT", provider_version="20260813_00",
            effect=Effect.READ, allowed_inputs=frozenset({"project_id"}),
            required_inputs=frozenset({"project_id"}),
        ),
        ManagedActionContract(
            provider="composio", operation="asana.create_project", app="asana",
            component_key="asana.create_project", component_version="1.0.0",
            provider_action="ASANA_CREATE_PROJECT", provider_version="20260813_00",
            effect=Effect.WRITE, allowed_inputs=frozenset({"name"}),
            required_inputs=frozenset({"name"}), delivery_semantics="at_most_once",
        ),
    ])
    assert generic_discovery_operations(catalog, "composio", "asana") == (
        "asana.list_projects",
    )


def test_generic_discovery_never_grants_required_input_or_write_actions():
    assert generic_discovery_operations(_catalog(), "composio", "slack") == ()
    # Business records are not resource pickers: intake must not read customer
    # contacts merely because their operation starts with ``list``.
    assert generic_discovery_operations(_catalog(), "composio", "hubspot") == ()
    with pytest.raises(HierarchicalPlannerError):
        generic_discovery_operations(_catalog(), "composio", "slack", maximum=0)
