from __future__ import annotations

import json
import os

from eval.action_candidate_planner import AUTHORITY
from eval.action_certification import certify_read


class Provider:
    def __init__(self, catalog):
        self.catalog = catalog

    def list_accounts(self, workspace, app):
        return [{"id": "account-1", "healthy": True, "app": app}]

    def execute_action(self, workspace, key, version, account, inputs):
        contract = self.catalog.require("composio", key, version)
        assert contract.provider_action == "SLACK_FIND_CHANNELS"
        assert inputs == {"query": "general"}
        return {"items": []}


def test_certification_promotes_only_metadata_after_real_read(tmp_path):
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "slack", "action": "SLACK_FIND_CHANNELS",
            "version": "20260812_00", "name": "Find channels", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True,
            "inputs": [{"name": "query", "type": "string", "required": True}],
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
