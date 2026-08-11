"""Exact contracts and pure compilation for the first Pipedream slice."""
from __future__ import annotations

import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from action_catalog import (  # noqa: E402
    ActionCatalogError,
    action_contract,
    action_contracts_by_effect,
    public_catalog,
)
from automation_ir import Effect  # noqa: E402
from pipedream_compiler import PipedreamCompiler  # noqa: E402
from runtime_orchestrator import LogicalStep  # noqa: E402
from runtime_selector import TaskKind  # noqa: E402


def _logical(operation, effect, component, version, inputs, account="apn_owned"):
    return LogicalStep(
        step_id="step-1",
        kind=TaskKind.INTEGRATION_ACTION,
        effect=effect,
        operation=operation,
        service=action_contract(operation).app,
        component_key=component,
        component_version=version,
        account_ref=account,
        inputs=inputs,
    )


def test_catalog_is_exact_public_and_effect_partitioned():
    assert action_contract("hubspot.search_called_contacts").action_contract == (
        "hubspot-search-crm", "1.1.11",
    )
    assert action_contracts_by_effect(Effect.WRITE) == {
        ("google_sheets-upsert-row", "0.1.20"),
        ("gmail-send-email", "0.3.2"),
    }
    assert all(set(row) == {"operation", "app", "effect"} for row in public_catalog())
    with pytest.raises(ActionCatalogError):
        action_contract("gmail.send_anything_the_model_wants")


def test_compiler_pins_hubspot_read_and_preserves_account():
    step = _logical(
        "hubspot.search_called_contacts", Effect.READ,
        "hubspot-search-crm", "1.1.11",
        {
            "status_property": "call_status",
            "status_value": "Appele",
            "dynamic_props_id": "dyp_contractA",
            "offset": 0,
        },
    )
    compiled = PipedreamCompiler().compile_step(step)
    assert compiled.provider == "pipedream"
    assert compiled.account_ref == "apn_owned"
    assert compiled.inputs["objectType"] == "contact"
    assert compiled.inputs["createIfNotFound"] is False
    assert compiled.inputs["_dynamic_props_id"] == "dyp_contractA"


def test_compiler_builds_idempotent_sheet_upsert_and_bounded_email():
    sheet = _logical(
        "google_sheets.upsert_called_contact", Effect.WRITE,
        "google_sheets-upsert-row", "0.1.20",
        {
            "sheet_id": "sheet_identifier_12345",
            "worksheet_id": 0,
            "key_column": "A",
            "contact": {
                "id": "42", "firstname": "Ada", "lastname": "Lovelace",
                "email": "ada@example.test", "phone": "+331", "status": "Appele",
                "updated_at": "2030-01-01T00:00:00Z",
            },
        },
    )
    compiled = PipedreamCompiler().compile_step(sheet)
    assert compiled.inputs["value"] == "42"
    assert compiled.inputs["column"] == "A"
    assert compiled.inputs["insert"][1:3] == ("Ada", "Lovelace")
    assert compiled.inputs["updates"]["G"] == "2030-01-01T00:00:00Z"

    email = _logical(
        "gmail.send_called_contacts_summary", Effect.WRITE,
        "gmail-send-email", "0.3.2",
        {"recipient": "owner@example.test", "subject": "Resume", "body": "1 contact"},
    )
    message = PipedreamCompiler().compile_step(email)
    assert message.inputs == {
        "to": ("owner@example.test",), "subject": "Resume",
        "body": "1 contact", "bodyType": "plaintext",
    }


def test_compiler_rejects_version_effect_props_and_credentials():
    with pytest.raises(ActionCatalogError, match="composant"):
        PipedreamCompiler().compile_step(_logical(
            "hubspot.search_called_contacts", Effect.READ,
            "hubspot-search-crm", "1.1.12",
            {"status_property": "status", "status_value": "x",
             "dynamic_props_id": "dyp_contractA"},
        ))
    with pytest.raises(ActionCatalogError, match="effet"):
        PipedreamCompiler().compile_step(_logical(
            "gmail.send_called_contacts_summary", Effect.READ,
            "gmail-send-email", "0.3.2",
            {"recipient": "a@example.test", "subject": "s", "body": "b"},
        ))
    with pytest.raises(ActionCatalogError):
        PipedreamCompiler().compile_step(_logical(
            "google_sheets.upsert_called_contact", Effect.WRITE,
            "google_sheets-upsert-row", "0.1.20",
            {"sheet_id": "short", "worksheet_id": 0, "contact": {"id": "1"}},
        ))
