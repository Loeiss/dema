from __future__ import annotations

import json
import os

from eval.action_candidate_planner import AUTHORITY
from eval.action_certification import certify_read
from eval.action_catalog_sync import _schema_hash


class Provider:
    def __init__(self, catalog):
        self.catalog = catalog

    def list_accounts(self, workspace, app):
        return [{"id": "account-1", "healthy": True, "app": app}]

    def inspect_candidate_read(self, app, action, version):
        inputs = [{"name": "query", "type": "string", "required": True}]
        outputs = [{"name": "items", "type": "array", "required": True}]
        return {
            "app": app, "action": action, "version": version,
            "effect": "read", "strict_read": True,
            "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }

    def execute_action(self, workspace, key, version, account, inputs):
        contract = self.catalog.require("composio", key, version)
        assert contract.provider_action == "SLACK_FIND_CHANNELS"
        assert inputs == {"query": "general"}
        return {"items": []}


def test_certification_promotes_only_metadata_after_real_read(tmp_path):
    inputs = [{"name": "query", "type": "string", "required": True}]
    outputs = [{"name": "items", "type": "array", "required": True}]
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "slack", "action": "SLACK_FIND_CHANNELS",
            "version": "20260812_00", "name": "Find channels", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True,
            "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    candidates.chmod(0o600)
    managed = tmp_path / "managed.json"
    managed.write_text("[]")
    managed.chmod(0o600)
    result = certify_read(
        workspace_id="workspace-1",
        candidate_id="composio:slack:SLACK_FIND_CHANNELS@20260812_00",
        operation="slack.find_channels", inputs={"query": "general"},
        candidates_path=candidates, managed_path=managed,
        provider_factory=Provider,
    )
    assert result == {"certified": True, "operation": "slack.find_channels",
                      "effect": "read", "output_shape": "object"}
    raw = managed.read_text()
    assert "general" not in raw and "items" not in raw
    assert json.loads(raw)[0]["provider_action"] == "SLACK_FIND_CHANNELS"
    assert managed.stat().st_mode & 0o777 == 0o600


def test_certification_refuses_live_schema_drift(tmp_path):
    inputs = [{"name": "query", "type": "string", "required": True}]
    outputs = [{"name": "items", "type": "array", "required": True}]
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "slack", "action": "SLACK_FIND_CHANNELS",
            "version": "20260812_00", "name": "Find channels", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": "0" * 64,
        }],
    }))
    candidates.chmod(0o600)
    managed = tmp_path / "managed.json"
    managed.write_text("[]")
    managed.chmod(0o600)
    try:
        certify_read(
            workspace_id="workspace-1",
            candidate_id="composio:slack:SLACK_FIND_CHANNELS@20260812_00",
            operation="slack.find_channels", inputs={"query": "general"},
            candidates_path=candidates, managed_path=managed,
            provider_factory=Provider,
        )
    except Exception as exc:
        assert "dérive" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("schéma fournisseur dérivé certifié")
    assert managed.read_text() == "[]"
