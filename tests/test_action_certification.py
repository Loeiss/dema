from __future__ import annotations

import json
import os

import pytest

from eval.action_candidate_planner import AUTHORITY
from eval.action_certification import (automatic_operation,
                                       automatic_read_probe_inputs,
                                       cascade_discovery_values, certify_read,
                                       certify_schema_bound_read, discovery_probe_values,
                                       semantic_read_evidence)
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract
from eval.automation_ir import Effect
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
                      "effect": "read", "output_shape": "object",
                      "semantic_status": "valid_non_empty", "semantic_score": 100}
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


def test_schema_bound_read_accepts_exact_schema_without_strict_live_probe(tmp_path):
    inputs = [{"name": "message_id", "type": "string", "required": True}]
    outputs = [{"name": "file", "type": "object", "required": True}]
    candidates = tmp_path / "candidates.json"
    candidates.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "gmail",
            "action": "GMAIL_GET_ATTACHMENT", "version": "20260817_00",
            "name": "Get attachment", "effect": "read",
            "status": "quarantined_read_ambiguous",
            "sandbox_read_eligible": False, "managed_auth_available": True,
            "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    candidates.chmod(0o600)
    managed = tmp_path / "managed.json"
    managed.write_text("[]")
    managed.chmod(0o600)

    class SchemaOnlyProvider:
        def __init__(self, _catalog):
            pass

        def inspect_candidate_schema(self, app, action, version, *, expected_effect):
            assert expected_effect == "read"
            return {
                "app": app, "action": action, "version": version,
                "effect": "read", "strict_read": False,
                "inputs": inputs, "outputs": outputs,
                "schema_hash": _schema_hash(inputs, outputs),
            }

        def inspect_candidate_read(self, *_args):  # pragma: no cover
            raise AssertionError("schema-only promotion must not require a live probe")

    result = certify_schema_bound_read(
        candidate_id="composio:gmail:GMAIL_GET_ATTACHMENT@20260817_00",
        candidates_path=candidates, managed_path=managed,
        provider_factory=SchemaOnlyProvider,
    )
    assert result["proof"] == "schema_bound"
    assert ManagedActionCatalog.from_file(managed).require_operation(
        "composio", "gmail.get_attachment",
    ).provider_action == "GMAIL_GET_ATTACHMENT"


def _candidate_file(tmp_path, *, required=False, with_limit=False):
    inputs = []
    if required:
        inputs.append({"name": "resource_id", "type": "string", "required": True})
    if with_limit:
        inputs.append({"name": "pageSize", "type": "integer", "required": False})
    outputs = [{"name": "items", "type": "array", "required": True}]
    target = tmp_path / f"candidates-{required}-{with_limit}.json"
    target.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "linear",
            "action": "LINEAR_LIST_LINEAR_TEAMS", "version": "20260812_00",
            "name": "List teams", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    target.chmod(0o600)
    return target


def test_automatic_probe_is_value_free_and_bounds_optional_pagination(tmp_path):
    candidate = _candidate_file(tmp_path, with_limit=True)
    assert automatic_read_probe_inputs(
        candidate_id="composio:linear:LINEAR_LIST_LINEAR_TEAMS@20260812_00",
        candidates_path=candidate,
    ) == {"pageSize": 1}


def test_automatic_probe_refuses_required_customer_value(tmp_path):
    candidate = _candidate_file(tmp_path, required=True)
    assert automatic_read_probe_inputs(
        candidate_id="composio:linear:LINEAR_LIST_LINEAR_TEAMS@20260812_00",
        candidates_path=candidate,
    ) is None


def test_discovery_resolves_required_resource_id_without_persisting_output(tmp_path):
    candidate = _candidate_file(tmp_path, required=True)
    values = discovery_probe_values(
        {"data": {"teams": [{"id": "team-private", "name": "Produit"}]}},
        operation="linear.list_teams",
    )
    assert values["team_id"] == "team-private"
    assert automatic_read_probe_inputs(
        candidate_id="composio:linear:LINEAR_LIST_LINEAR_TEAMS@20260812_00",
        candidates_path=candidate, resolved_values={"resource_id": values["team_id"]},
    ) == {"resource_id": "team-private"}


def test_github_discovery_resolves_owner_and_repository_in_memory() -> None:
    values = discovery_probe_values(
        {"data": [{"id": 1, "name": "fluxo", "owner": {"login": "loeis"}}]},
        operation="github.list_repositories",
    )
    assert values["repo"] == "fluxo"
    assert values["owner"] == "loeis"


def test_semantic_evidence_rejects_provider_failure() -> None:
    raw = {"outputs": [
        {"name": "data", "required": True},
        {"name": "successful", "required": True},
    ]}
    with pytest.raises(Exception, match="non réussie"):
        semantic_read_evidence(
            {"data": [], "successful": False, "error": "denied"}, raw,
        )


def test_semantic_evidence_accepts_inner_data_from_reviewed_provider_adapter() -> None:
    raw = {"outputs": [
        {"name": "data", "required": True},
        {"name": "successful", "required": True},
        {"name": "error", "required": False},
    ]}
    assert semantic_read_evidence([{"id": "ephemeral"}], raw) == {
        "semantic_status": "valid_non_empty", "semantic_score": 100,
    }


def test_automatic_probe_uses_non_matching_marker_for_plain_search_query(tmp_path):
    inputs = [{"name": "query", "type": "string", "required": True}]
    outputs = [{"name": "items", "type": "array", "required": True}]
    target = tmp_path / "query-candidate.json"
    target.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "dropbox",
            "action": "DROPBOX_FILES_SEARCH", "version": "20260812_00",
            "name": "Search files", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    target.chmod(0o600)
    probe = automatic_read_probe_inputs(
        candidate_id="composio:dropbox:DROPBOX_FILES_SEARCH@20260812_00",
        candidates_path=target,
    )
    assert set(probe or {}) == {"query"}
    assert str(probe["query"]).startswith("__fluxo_certification_no_match_")


def test_automatic_operation_is_stable_and_collision_safe(tmp_path):
    candidate = _candidate_file(tmp_path)
    candidate_id = "composio:linear:LINEAR_LIST_LINEAR_TEAMS@20260812_00"
    assert automatic_operation(
        candidate_id=candidate_id, candidates_path=candidate,
        managed=ManagedActionCatalog(),
    ) == "linear.list_linear_teams"
    occupied = ManagedActionContract(
        provider="composio", operation="linear.list_linear_teams", app="linear",
        component_key="linear.other", component_version="1.0.0",
        provider_action="LINEAR_OTHER", provider_version="20260812_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )
    derived = automatic_operation(
        candidate_id=candidate_id, candidates_path=candidate,
        managed=ManagedActionCatalog([occupied]),
    )
    assert derived.startswith("linear.list_linear_teams.") and len(derived) <= 180


def test_cascade_discovers_two_hop_resource_ids_without_persisting_values(tmp_path):
    schemas = {
        "ACME_LIST_PROJECTS": ([{"name": "pageSize", "type": "integer", "required": False}],),
        "ACME_LIST_TASKS": ([{"name": "project_id", "type": "string", "required": True}],),
        "ACME_GET_TASK": ([{"name": "task_id", "type": "string", "required": True}],),
    }
    outputs = [{"name": "items", "type": "array", "required": True}]
    candidates = []
    for action, (inputs,) in schemas.items():
        candidates.append({
            "provider": "composio", "app": "acme", "action": action,
            "version": "20260814_00", "name": action, "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        })
    candidate_path = tmp_path / "candidates.json"
    candidate_path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": candidates,
    }))
    candidate_path.chmod(0o600)
    managed_path = tmp_path / "managed.json"
    managed_path.write_text("[]")
    managed_path.chmod(0o600)

    class CascadeProvider:
        def __init__(self, catalog):
            self.catalog = catalog

        def list_accounts(self, _workspace, app):
            return [{"id": "account-1", "app": app, "healthy": True}]

        def inspect_candidate_read(self, app, action, version):
            inputs = schemas[action][0]
            return {
                "app": app, "action": action, "version": version,
                "effect": "read", "strict_read": True, "inputs": inputs,
                "outputs": outputs, "schema_hash": _schema_hash(inputs, outputs),
            }

        def execute_action(self, _workspace, key, version, _account, _inputs):
            action = self.catalog.require("composio", key, version).provider_action
            if action == "ACME_LIST_PROJECTS":
                return {"items": [{"id": "project-private"}]}
            if action == "ACME_LIST_TASKS":
                return {"items": [{"id": "task-private"}]}
            return {"items": [{"id": "task-private"}]}

    from eval.action_candidate_planner import CandidateActionCatalog
    target = CandidateActionCatalog.from_file(candidate_path).require(
        "composio:acme:ACME_GET_TASK@20260814_00"
    )
    result = cascade_discovery_values(
        workspace_id="workspace-a", target_candidates=(target,),
        candidates_path=candidate_path, managed_path=managed_path,
        provider_factory=CascadeProvider,
    )
    assert result["attempted"] >= 2 and result["depth"] >= 2
    assert result["values"]["acme"]["task_id"] == "task-private"
    assert "task-private" not in managed_path.read_text()


def test_cascade_absorbs_provider_read_failure_without_breaking_build(tmp_path):
    """A temporary discovery outage is a pending certification, never a crash."""
    inputs = [{"name": "pageSize", "type": "integer", "required": False}]
    outputs = [{"name": "items", "type": "array", "required": True}]
    candidate_path = tmp_path / "candidates.json"
    candidate_path.write_text(json.dumps({
        "schema_version": "1.0", "authority": AUTHORITY, "candidates": [{
            "provider": "composio", "app": "acme", "action": "ACME_LIST_ITEMS",
            "version": "20260814_00", "name": "List items", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    candidate_path.chmod(0o600)
    managed_path = tmp_path / "managed.json"
    managed_path.write_text("[]")
    managed_path.chmod(0o600)

    class FailingProvider:
        def __init__(self, _catalog):
            pass

        def list_accounts(self, _workspace, _app):
            return [{"id": "account-1", "healthy": True}]

        def inspect_candidate_read(self, app, action, version):
            return {
                "app": app, "action": action, "version": version,
                "effect": "read", "strict_read": True, "inputs": inputs,
                "outputs": outputs, "schema_hash": _schema_hash(inputs, outputs),
            }

        def execute_action(self, *_args):
            raise RuntimeError("temporary provider failure")

    from eval.action_candidate_planner import CandidateActionCatalog
    target = CandidateActionCatalog.from_file(candidate_path).require(
        "composio:acme:ACME_LIST_ITEMS@20260814_00"
    )
    result = cascade_discovery_values(
        workspace_id="workspace-a", target_candidates=(target,),
        candidates_path=candidate_path, managed_path=managed_path,
        provider_factory=FailingProvider,
    )
    assert result["attempted"] == 1
    assert result["resolved"] == 0
    assert result["values"] == {"acme": {}}
