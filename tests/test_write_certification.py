from __future__ import annotations

import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "site"))

from action_certification_store import ActionCertificationStore  # noqa: E402
from eval.action_candidate_planner import AUTHORITY
from eval.action_catalog_sync import _schema_hash
from eval.write_certification import WriteCertificationError, certify_write


def _paths(tmp_path):
    inputs = [
        {"name": "channel", "type": "string", "required": True},
        {"name": "text", "type": "string", "required": True},
    ]
    outputs = [{"name": "data", "type": "object", "required": True}]
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "slack", "action": "SLACK_SEND_MESSAGE",
            "version": "20260814_00", "name": "Send message", "effect": "write",
            "status": "write_candidate", "sandbox_read_eligible": False,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    candidates.chmod(0o600)
    managed = tmp_path / "managed.json"
    managed.write_text("[]")
    managed.chmod(0o600)
    return candidates, managed, inputs, outputs


def test_controlled_write_real_effect_is_promoted_only_after_deduplicated_replay(tmp_path):
    candidates, managed, inputs, outputs = _paths(tmp_path)
    calls = []

    class Provider:
        def __init__(self, catalog):
            self.catalog = catalog

        def list_accounts(self, workspace, app):
            return [{"id": "account-1", "app": app, "healthy": True}]

        def inspect_candidate_action(self, app, action, version, *, expected_effect):
            assert expected_effect == "write"
            return {
                "app": app, "action": action, "version": version, "effect": "write",
                "inputs": inputs, "outputs": outputs,
                "schema_hash": _schema_hash(inputs, outputs),
            }

        def effect_for_action(self, key, version):
            return self.catalog.require("composio", key, version).effect.value

        def action_is_idempotent(self, key, version):
            return self.catalog.require("composio", key, version).idempotent

        def action_delivery_semantics(self, key, version):
            return self.catalog.require("composio", key, version).delivery_semantics

        def execute_action(self, workspace, key, version, account, values):
            calls.append((workspace, key, account, dict(values)))
            return {"private_provider_result": "not persisted"}

    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "queue.sqlite3"),
    })
    from eval.action_candidate_planner import CandidateActionCatalog
    candidate = CandidateActionCatalog.from_file(candidates).require(
        "composio:slack:SLACK_SEND_MESSAGE@20260814_00"
    )
    store.enqueue("workspace-a", [candidate])
    result = certify_write(
        workspace_id="workspace-a", candidate_id=candidate.key,
        inputs={"channel": "private-fixture-id", "text": "private fixture message"},
        destination={"label": "fluxo-certification", "input": "channel",
                     "disposable": True, "authorized": True},
        delivery_semantics="at_most_once", candidates_path=candidates,
        managed_path=managed, provider_factory=Provider, certification_store=store,
    )
    assert result == {
        "certified": True, "operation": "slack.send_message", "effect": "write",
        "delivery_semantics": "at_most_once", "fixture_label": "fluxo-certification",
        "replay_provider_writes": 0,
    }
    assert len(calls) == 1
    assert "private-fixture-id" not in managed.read_text()
    assert "private fixture message" not in managed.read_text()
    assert store.list("workspace-a")[0]["state"] == "certified_write"


def test_write_certification_refuses_non_disposable_or_wrong_destination(tmp_path):
    candidates, managed, _inputs, _outputs = _paths(tmp_path)
    with pytest.raises(WriteCertificationError, match="destination"):
        certify_write(
            workspace_id="workspace-a",
            candidate_id="composio:slack:SLACK_SEND_MESSAGE@20260814_00",
            inputs={"channel": "x", "text": "x"},
            destination={"label": "production", "input": "channel",
                         "disposable": False, "authorized": True},
            delivery_semantics="at_most_once", candidates_path=candidates,
            managed_path=managed, provider_factory=lambda _catalog: None,
        )
