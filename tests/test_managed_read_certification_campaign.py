from __future__ import annotations

import json

import pytest

from eval.action_candidate_planner import AUTHORITY
from eval.action_catalog_sync import _schema_hash
from eval.managed_read_certification_campaign import (
    ManagedReadCampaignError,
    _exclusive_campaign_lock,
    run_campaign,
)


class _Provider:
    calls: list[dict[str, object]] = []

    def __init__(self, catalog):
        self.catalog = catalog

    def list_accounts(self, _workspace: str, app: str | None = None):
        app = app or "acme"
        return [{"id": f"account-{app}", "healthy": True, "app": app}]

    def inspect_candidate_read(self, app: str, action: str, version: str):
        inputs = []
        if action == "ACME_FIND_ARCHIVES":
            inputs = [{"name": "query", "type": "string", "required": True}]
        outputs = [{"name": "items", "type": "array", "required": True}]
        return {
            "app": app, "action": action, "version": version,
            "effect": "read", "strict_read": True, "inputs": inputs,
            "outputs": outputs, "schema_hash": _schema_hash(inputs, outputs),
        }

    def execute_action(self, _workspace, key, version, _account, inputs):
        contract = self.catalog.require("composio", key, version)
        self.calls.append({"action": contract.provider_action, "inputs": dict(inputs)})
        return {"items": []}


def _files(tmp_path):
    outputs = [{"name": "items", "type": "array", "required": True}]
    rows = []
    for action, inputs in (
        ("ACME_LIST_PROJECTS", []),
        ("ACME_FIND_ARCHIVES", [{"name": "query", "type": "string", "required": True}]),
    ):
        rows.append({
            "provider": "composio", "app": "acme", "action": action,
            "version": "20260814_00", "name": action, "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        })
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": rows,
    }))
    candidates.chmod(0o600)
    managed = tmp_path / "managed.json"
    managed.write_text("[]")
    managed.chmod(0o600)
    return candidates, managed


def test_campaign_certifies_bounded_safe_reads_without_persisting_outputs(tmp_path):
    candidates, managed = _files(tmp_path)
    _Provider.calls = []
    result = run_campaign(
        workspace_id="workspace-test", candidates_path=candidates, managed_path=managed,
        provider_factory=_Provider, max_certifications=2, max_provider_reads=3,
        progress_path=tmp_path / "progress.json",
    )
    assert result["certified"] == 2
    assert result["provider_reads"] == 2
    assert result["healthy_apps"] == 1
    assert result["stopped"] == "certification_limit"
    assert [row["status"] for row in result["attempts"]] == ["certified", "certified"]
    assert len(_Provider.calls) == 2
    assert _Provider.calls[1]["inputs"] != {}
    stored = managed.read_text(encoding="utf-8")
    assert "__fluxo_certification_no_match_" not in stored
    assert "account-acme" not in stored
    assert len(json.loads(stored)) == 2
    progress = json.loads((tmp_path / "progress.json").read_text())
    assert progress == {
        "attempts": 2, "certified": 2, "last_status": "certified",
        "provider_reads": 2, "skipped": 0,
    }
    assert "ACME" not in (tmp_path / "progress.json").read_text()


def test_campaign_skips_an_app_without_exactly_one_healthy_account(tmp_path):
    candidates, managed = _files(tmp_path)

    class NoAccountProvider(_Provider):
        def list_accounts(self, _workspace, _app=None):
            return []

    result = run_campaign(
        workspace_id="workspace-test", candidates_path=candidates, managed_path=managed,
        provider_factory=NoAccountProvider, max_certifications=2, max_provider_reads=3,
    )
    assert result["certified"] == 0
    assert result["provider_reads"] == 0
    assert result["healthy_apps"] == 0
    assert result["skipped"] == 0
    assert result["attempts"] == []
    assert json.loads(managed.read_text()) == []


def test_campaign_lock_refuses_a_second_concurrent_runner(tmp_path):
    _candidates, managed = _files(tmp_path)
    with _exclusive_campaign_lock(managed):
        with pytest.raises(ManagedReadCampaignError, match="déjà active"):
            with _exclusive_campaign_lock(managed):
                pass
