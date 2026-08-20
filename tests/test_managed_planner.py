"""The planning model selects operations but never provider authority."""
from __future__ import annotations

import pytest

from eval.automation_ir import Effect
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract
from eval.managed_planner import (ManagedPlannerError, parse_logical_plan,
                                  parse_missing_values, planner_prompt)
from eval.polyglot_runtime import Language, REVIEWED_RUNTIMES
from eval.runtime_selector import TaskKind


def _catalog() -> ManagedActionCatalog:
    return ManagedActionCatalog([
        ManagedActionContract(
            provider="composio", operation="crm.read", app="hubspot",
            component_key="crm.read", component_version="1.0.0",
            provider_action="HUBSPOT_PRIVATE_TOOL", provider_version="20260812_00",
            effect=Effect.READ, allowed_inputs=frozenset({"limit"}),
            required_inputs=frozenset({"limit"}),
        ),
        ManagedActionContract(
            provider="composio", operation="mail.send", app="gmail",
            component_key="mail.send", component_version="1.0.0",
            provider_action="GMAIL_PRIVATE_TOOL", provider_version="20260812_00",
            effect=Effect.WRITE, allowed_inputs=frozenset({"to", "body"}),
            required_inputs=frozenset({"to", "body"}),
            delivery_semantics="at_most_once",
        ),
    ])


def test_planner_prompt_hides_provider_actions_versions_and_accounts():
    prompt = planner_prompt("Lis mes contacts", "", _catalog(), "composio")
    assert "crm.read" in prompt
    assert "HUBSPOT_PRIVATE_TOOL" not in prompt
    assert "20260812_00" not in prompt
    assert "account_ref" not in prompt


def test_prompt_exposes_candidates_as_non_executable_exact_ids_only():
    prompt = planner_prompt(
        "Lis mes contacts", "", _catalog(), "composio",
        candidate_actions=[{
            "candidate_id": "composio:hubspot:HUBSPOT_LIST_CONTACTS@20260812_00",
            "application": "hubspot", "action": "HUBSPOT_LIST_CONTACTS",
            "name": "List contacts", "effect": "read", "required_inputs": [],
        }],
    )
    assert "ACTIONS CANDIDATES NON EXÉCUTABLES" in prompt
    assert "composio:hubspot:HUBSPOT_LIST_CONTACTS@20260812_00" in prompt
    assert "seulement proposées à la certification" in prompt


def test_prompt_distinguishes_validated_capabilities_from_missing_values():
    prompt = planner_prompt(
        "Lis mes contacts", "limite 20", _catalog(), "composio",
        validated_operations=["crm.read"],
    )
    assert "CAPACITÉS REQUISES DÉJÀ VALIDÉES" in prompt
    assert '"crm.read"' in prompt
    assert '"mail.send"' not in prompt
    assert "GMAIL_PRIVATE_TOOL" not in prompt
    assert "valeur métier indispensable" in prompt


def test_prompt_distinguishes_safe_table_keys_from_provider_paths():
    prompt = planner_prompt(
        "Crée un tableau de contacts", "", _catalog(), "composio",
        validated_operations=["crm.read"],
    )
    assert "snake_case en minuscules" in prompt
    assert 'path conserve exactement la casse du champ source' in prompt
    assert '["mimeType"]' in prompt
    assert "operation=data.filter" in prompt
    assert "equals, not_equals, in, exists" in prompt
    assert "valeur optionnelle absente" in prompt
    assert '"$time"' in prompt
    assert "current_year" in prompt
    assert "jamais « 2025 »" in prompt
    assert "Google Sheets" in prompt
    assert "n'est PAS un mini-logiciel Fluxo" in prompt
    assert "tableau de bord Fluxo" in prompt
    assert "schedule de polling" in prompt
    assert "n'invente jamais un événement provider" in prompt


def test_prompt_rejects_validated_capability_missing_from_catalog():
    with pytest.raises(ManagedPlannerError):
        planner_prompt(
            "Lis mes contacts", "", _catalog(), "composio",
            validated_operations=["crm.invented"],
        )


def test_prompt_can_lock_a_pure_transform_to_certified_internal_runtime():
    runtimes = {"python": REVIEWED_RUNTIMES[Language.PYTHON]}
    prompt = planner_prompt(
        "Rapproche deux fichiers CSV", "tolérance 90 %", _catalog(), "composio",
        polyglot_runtimes=runtimes,
        validated_internal_capabilities=["compute.transform"],
    )
    assert "compute.transform" in prompt
    assert "CAPACITÉS INTERNES REQUISES DÉJÀ VALIDÉES" in prompt
    assert "crm.read" not in prompt
    assert "mail.send" not in prompt
    with pytest.raises(ManagedPlannerError, match="interne validée indisponible"):
        planner_prompt(
            "Rapproche deux fichiers CSV", "", _catalog(), "composio",
            validated_internal_capabilities=["compute.transform"],
        )


def test_missing_client_values_are_strict_open_questions():
    rows = parse_missing_values({
        "applicable": False, "candidate_actions": [],
        "missing_values": [{
            "key": "spreadsheet_id", "question": "Quel est l’identifiant du classeur ?",
        }],
    })
    assert rows == ({
        "key": "spreadsheet_id", "question": "Quel est l’identifiant du classeur ?",
    },)
    with pytest.raises(ManagedPlannerError):
        parse_missing_values({
            "applicable": False, "candidate_actions": [],
            "missing_values": [{"key": "later", "question": ""}],
        })


def test_logical_plan_is_locked_to_catalog_effect_component_and_version():
    result = parse_logical_plan({
        "applicable": True,
        "name": "Contacts puis email",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [
            {"step_id": "read", "operation": "crm.read",
             "inputs": {"limit": 20}, "depends_on": []},
            {"step_id": "send", "operation": "mail.send",
             "inputs": {"to": "pilot@example.test", "body": {
                 "$ref": {"step": "read", "path": ["total"]},
             }}, "depends_on": ["read"], "idempotency_key": "cycle"},
        ],
    }, _catalog(), "composio", build_id="build-1")
    assert result is not None
    read, send = result.logical.steps
    assert (read.component_key, read.component_version, read.effect) == (
        "crm.read", "1.0.0", Effect.READ,
    )
    assert (send.component_key, send.effect) == ("mail.send", Effect.WRITE)
    assert send.account_ref is None


def test_planner_accepts_only_bounded_table_presentation():
    result = parse_logical_plan({
        "applicable": True,
        "name": "Tableau contacts",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "read", "operation": "crm.read",
            "inputs": {"limit": 20}, "depends_on": [],
        }, {
            "step_id": "project", "operation": "data.project_table",
            "inputs": {
                "items": {"$ref": {"step": "read", "path": ["items"]}},
                "columns": [
                    {"key": "id", "path": ["id"], "type": "string"},
                    {"key": "email", "path": ["email"], "type": "string"},
                ],
                "max_rows": 20,
            }, "depends_on": ["read"],
        }],
        "mini_software": {
            "name": "Suivi des contacts",
            "tables": [{
                "table_id": "contacts", "label": "Contacts",
                "source_step": "project", "source_path": ["rows"],
                "primary_key": "id", "columns": [
                    {"key": "id", "label": "Identifiant", "type": "string"},
                    {"key": "email", "label": "Email", "type": "string"},
                ],
            }],
            "views": [{
                "view_id": "contacts_table", "label": "Contacts",
                "type": "table", "table_id": "contacts", "fields": ["id", "email"],
            }],
        },
    }, _catalog(), "composio", build_id="build-table")
    assert result is not None and result.mini_software is not None
    assert result.mini_software.tables[0].source_step == "project"


def test_planner_compiles_the_certified_filter_primitive():
    result = parse_logical_plan({
        "applicable": True,
        "name": "Contacts filtrés",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "read", "operation": "crm.read",
            "inputs": {"limit": 20}, "depends_on": [],
        }, {
            "step_id": "filter", "operation": "data.filter",
            "inputs": {
                "items": {"$ref": {"step": "read", "path": ["items"]}},
                "conditions": [{
                    "path": ["priority"], "operator": "gte", "value": 3,
                }],
                "max_items": 20,
            },
            "depends_on": ["read"],
        }],
        "mini_software": None,
    }, _catalog(), "composio", build_id="build-filter")
    assert result is not None
    assert result.logical.steps[1].operation == "data.filter"


@pytest.mark.parametrize("injection", [
    {"html": "<script>alert(1)</script>"},
    {"sql": "select * from credentials"},
])
def test_planner_rejects_executable_presentation_fields(injection):
    manifest = {
        "name": "Unsafe", "tables": [{
            "table_id": "contacts", "label": "Contacts", "source_step": "read",
            "source_path": ["items"], "primary_key": "id",
            "columns": [{"key": "id", "label": "ID", "type": "string"}],
        }],
        "views": [{
            "view_id": "contacts_table", "label": "Contacts", "type": "table",
            "table_id": "contacts", "fields": ["id"],
        }],
        **injection,
    }
    with pytest.raises(ManagedPlannerError, match="schéma fermé"):
        parse_logical_plan({
            "applicable": True, "name": "Unsafe",
            "trigger": {"kind": "schedule", "config": {"interval_seconds": 60}},
            "steps": [{"step_id": "read", "operation": "crm.read",
                       "inputs": {"limit": 20}, "depends_on": []}],
            "mini_software": manifest,
        }, _catalog(), "composio", build_id="build-unsafe")


def test_event_plan_is_locked_to_reviewed_trigger_catalog():
    result = parse_logical_plan({
        "applicable": True,
        "name": "Journaliser les nouveaux mails",
        "trigger": {
            "kind": "event",
            "config": {
                "provider": "composio", "operation": "gmail.new_message",
                "config": {"interval": 2, "query": "is:unread"},
            },
        },
        "steps": [{
            "step_id": "read", "operation": "crm.read",
            "inputs": {"limit": 20}, "depends_on": [],
        }],
    }, _catalog(), "composio", build_id="build-event")
    assert result is not None
    assert result.trigger.kind.value == "event"
    assert result.trigger.config["operation"] == "gmail.new_message"


def test_public_fluxo_webhook_is_a_reviewed_event_trigger():
    result = parse_logical_plan({
        "applicable": True,
        "name": "Lead entrant",
        "trigger": {
            "kind": "event",
            "config": {
                "provider": "fluxo", "operation": "fluxo.public_webhook",
                "config": {},
            },
        },
        "steps": [{
            "step_id": "read", "operation": "crm.read",
            "inputs": {"limit": 20}, "depends_on": [],
        }],
    }, _catalog(), "composio", build_id="build-webhook")
    assert result is not None
    assert result.trigger.config["provider"] == "fluxo"
    assert result.trigger.config["operation"] == "fluxo.public_webhook"


def test_event_plan_rejects_unknown_or_provider_authored_trigger():
    for config in (
        {"provider": "evil", "operation": "gmail.new_message", "config": {}},
        {"provider": "composio", "operation": "gmail.anything", "config": {}},
    ):
        with pytest.raises(ManagedPlannerError):
            parse_logical_plan({
                "applicable": True, "name": "unsafe",
                "trigger": {"kind": "event", "config": config},
                "steps": [{
                    "step_id": "read", "operation": "crm.read",
                    "inputs": {"limit": 20}, "depends_on": [],
                }],
            }, _catalog(), "composio", build_id="build-event")


@pytest.mark.parametrize("mutation", [
    {"provider": "evil"}, {"component_key": "evil"}, {"effect": "read"},
    {"account_ref": "foreign"}, {"unexpected": True},
])
def test_planner_rejects_authority_fields(mutation):
    row = {"step_id": "read", "operation": "crm.read",
           "inputs": {"limit": 20}, "depends_on": [], **mutation}
    with pytest.raises(ManagedPlannerError):
        parse_logical_plan({
            "applicable": True, "name": "x",
            "trigger": {"kind": "schedule", "config": {"interval_seconds": 60}},
            "steps": [row],
        }, _catalog(), "composio", build_id="build-1")


def test_planner_falls_back_when_catalog_cannot_cover_the_request():
    assert parse_logical_plan({
        "applicable": False, "candidate_actions": [], "missing_values": [],
    }, _catalog(), "composio",
                              build_id="build-1") is None
    with pytest.raises(ManagedPlannerError):
        parse_logical_plan({"applicable": False, "provider": "evil"},
                           _catalog(), "composio", build_id="build-1")
    with pytest.raises(ManagedPlannerError):
        parse_logical_plan({
            "applicable": True, "name": "unknown",
            "trigger": {"kind": "schedule", "config": {"interval_seconds": 60}},
            "steps": [{"step_id": "x", "operation": "browser.scrape",
                       "inputs": {}, "depends_on": []}],
        }, _catalog(), "composio", build_id="build-1")


def test_hybrid_plan_accepts_only_exact_certified_polyglot_runtime():
    runtimes = {Language.RUST.value: REVIEWED_RUNTIMES[Language.RUST]}
    result = parse_logical_plan({
        "applicable": True, "name": "Score contacts",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
        "steps": [
            {"step_id": "read", "operation": "crm.read",
             "inputs": {"limit": 20}, "depends_on": []},
            {"step_id": "score", "kind": "code", "operation": "compute.transform",
             "runtime": "rust", "runtime_version": runtimes["rust"],
             "source": "fn main() { println!(\"{}\"); }",
             "inputs": {"rows": {"$ref": {"step": "read", "path": ["items"]}}},
             "depends_on": ["read"]},
        ],
    }, _catalog(), "composio", build_id="build-hybrid", polyglot_runtimes=runtimes)
    assert result is not None
    assert result.logical.steps[1].kind is TaskKind.CODE
    assert result.logical.steps[1].runtime == "rust"


def test_hybrid_plan_rejects_unpinned_or_unavailable_language():
    with pytest.raises(ManagedPlannerError):
        parse_logical_plan({
            "applicable": True, "name": "unsafe",
            "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
            "steps": [{"step_id": "code", "kind": "code",
                       "operation": "compute.transform", "runtime": "cpp",
                       "runtime_version": "latest", "source": "int main(){}",
                       "inputs": {}, "depends_on": []}],
        }, _catalog(), "composio", build_id="build-hybrid", polyglot_runtimes={})
