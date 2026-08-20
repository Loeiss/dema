from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "site"))

from action_certification_store import ActionCertificationStore
from eval.action_catalog_sync import _schema_hash
from eval.action_candidate_planner import AUTHORITY, CandidateAction
from eval.managed_action_catalog import ManagedActionCatalog
from eval.managed_contract_reconciliation import reconcile_managed_versions


def _files(tmp_path: pathlib.Path, *, changed_output: bool = False):
    inputs = [{"name": "query", "type": "string", "required": True}]
    old_outputs = [{"name": "items", "type": "array", "required": True}]
    new_outputs = (
        [{"name": "records", "type": "array", "required": True}]
        if changed_output else old_outputs
    )
    candidate_path = tmp_path / "candidates.json"
    candidate_path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY,
        "candidates": [{
            "provider": "composio", "app": "hubspot",
            "action": "HUBSPOT_SEARCH_CONTACTS", "version": "20260820_00",
            "name": "Search contacts", "effect": "read", "status": "version_drift",
            "sandbox_read_eligible": True, "managed_auth_available": True,
            "inputs": inputs, "outputs": new_outputs,
            "schema_hash": _schema_hash(inputs, new_outputs),
        }],
    }))
    candidate_path.chmod(0o600)
    managed_path = tmp_path / "managed.json"
    managed_path.write_text(json.dumps([{
        "provider": "composio", "operation": "hubspot.search_contacts",
        "app": "hubspot", "component_key": "hubspot.search_contacts",
        "component_version": "1.0.0",
        "provider_action": "HUBSPOT_SEARCH_CONTACTS",
        "provider_version": "20260812_00", "effect": "read",
        "allowed_inputs": ["query"], "required_inputs": ["query"],
    }]))
    managed_path.chmod(0o600)
    return candidate_path, managed_path, inputs, old_outputs, new_outputs


class _Provider:
    def __init__(self, inputs, old_outputs, new_outputs):
        self.inputs = inputs
        self.old_outputs = old_outputs
        self.new_outputs = new_outputs

    def inspect_candidate_action(self, app, action, version, *, expected_effect):
        outputs = self.old_outputs if version == "20260812_00" else self.new_outputs
        return {
            "app": app, "action": action, "version": version,
            "effect": expected_effect, "strict_read": True,
            "inputs": self.inputs, "outputs": outputs,
            "schema_hash": _schema_hash(self.inputs, outputs),
        }


def test_exact_live_schema_reconciliation_updates_once_and_registers_global_proof(tmp_path):
    candidates, managed, inputs, old_outputs, new_outputs = _files(tmp_path)
    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "certification.sqlite3"),
    })
    result = reconcile_managed_versions(
        candidates_path=candidates, managed_path=managed,
        provider_factory=lambda _catalog: _Provider(inputs, old_outputs, new_outputs),
        certification_store=store, apply=True,
    )
    assert result["compatible"] == 1 and result["updated"] == 1
    contract = ManagedActionCatalog.from_file(managed).require_operation(
        "composio", "hubspot.search_contacts",
    )
    assert contract.provider_version == "20260820_00"
    assert contract.schema_hash == _schema_hash(inputs, new_outputs)
    candidate = CandidateAction(
        "composio", "hubspot", "HUBSPOT_SEARCH_CONTACTS", "20260821_00",
        "Search contacts", "read", "version_drift", True, True, ("query",),
        schema_hash=contract.schema_hash,
    )
    assert store.global_proof(candidate)["certified_operation"] == "hubspot.search_contacts"


def test_changed_output_schema_is_not_reconciled(tmp_path):
    candidates, managed, inputs, old_outputs, new_outputs = _files(
        tmp_path, changed_output=True,
    )
    result = reconcile_managed_versions(
        candidates_path=candidates, managed_path=managed,
        provider_factory=lambda _catalog: _Provider(inputs, old_outputs, new_outputs),
        apply=True,
    )
    assert result["compatible"] == 0 and result["incompatible"] == 1
    contract = ManagedActionCatalog.from_file(managed).require_operation(
        "composio", "hubspot.search_contacts",
    )
    assert contract.provider_version == "20260812_00"
    assert contract.schema_hash == ""


def test_retired_previous_version_can_advance_only_for_an_exact_safe_read(tmp_path):
    candidates, managed, inputs, old_outputs, new_outputs = _files(tmp_path)

    class CurrentOnly(_Provider):
        def inspect_candidate_schema(self, app, action, version, *, expected_effect):
            if version == "20260812_00":
                raise RuntimeError("retired")
            return self.inspect_candidate_action(
                app, action, version, expected_effect=expected_effect,
            )

    result = reconcile_managed_versions(
        candidates_path=candidates, managed_path=managed,
        provider_factory=lambda _catalog: CurrentOnly(inputs, old_outputs, new_outputs),
        apply=True,
    )
    assert result["safe_read_forward"] == 1
    assert result["updated"] == 1
    assert ManagedActionCatalog.from_file(managed).require_operation(
        "composio", "hubspot.search_contacts",
    ).schema_hash == _schema_hash(inputs, new_outputs)
