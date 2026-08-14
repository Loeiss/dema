from __future__ import annotations

import pytest

from eval.automation_ir import Effect
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract, ManagedCatalogError
from eval.semantic_contracts import SemanticContractError, validate_read_semantics


def test_explicit_contact_collection_contract_requires_business_fields_without_retaining_values():
    contract = {
        "version": 1, "mode": "collection", "entity_fields": ["id", "status", "updatedAt"],
        "pagination_bounded": True,
    }
    assert validate_read_semantics(
        {"contacts": [{"id": "opaque", "status": "open", "updatedAt": "2026-01-01"}]},
        contract,
    ) == {"semantic_status": "valid_non_empty", "semantic_score": 100}
    with pytest.raises(SemanticContractError, match="essentiels"):
        validate_read_semantics({"contacts": [{"id": "opaque"}]}, contract)


def test_semantic_contract_is_read_only_metadata_in_managed_catalog():
    read = ManagedActionContract(
        provider="composio", operation="hubspot.list_contacts", app="hubspot",
        component_key="hubspot.list_contacts", component_version="1.0.0",
        provider_action="HUBSPOT_LIST_CONTACTS", provider_version="20260814_00",
        effect=Effect.READ, allowed_inputs=frozenset({"limit"}), required_inputs=frozenset(),
        semantic_contract={
            "version": 1, "mode": "collection", "entity_fields": ["id", "status"],
            "pagination_bounded": True,
        },
    )
    assert ManagedActionCatalog([read]).require("composio", "hubspot.list_contacts", "1.0.0").semantic_contract["mode"] == "collection"
    with pytest.raises(ManagedCatalogError, match="réservé"):
        ManagedActionContract(
            provider="composio", operation="hubspot.update_contact", app="hubspot",
            component_key="hubspot.update_contact", component_version="1.0.0",
            provider_action="HUBSPOT_UPDATE_CONTACT", provider_version="20260814_00",
            effect=Effect.WRITE, allowed_inputs=frozenset({"id"}), required_inputs=frozenset({"id"}),
            delivery_semantics="at_most_once",
            semantic_contract={"version": 1, "mode": "object", "entity_fields": [], "pagination_bounded": False},
        )
