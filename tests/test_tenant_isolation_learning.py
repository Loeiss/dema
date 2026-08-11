"""P0 tenant isolation for managed credentials and customer learning data."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import pair_log  # noqa: E402


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_tenant_isolation", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_managed_binding_overwrites_cross_tenant_ids_and_fails_closed(tmp_path, monkeypatch):
    srv = _server()
    workspace = "company-a-private"
    state = {
        "v": 2,
        "workspaces": {
            srv._workspace_fingerprint(workspace): {
                "credentials": {
                    "gmailOAuth2": {"id": "gmail-company-a", "name": "Google A"},
                }
            },
            srv._workspace_fingerprint("company-b-private"): {
                "credentials": {
                    "gmailOAuth2": {"id": "gmail-company-b", "name": "Google B"},
                    "notionApi": {"id": "notion-company-b", "name": "Notion B"},
                }
            },
        },
    }
    srv._save_managed_google_state(state, tmp_path)
    monkeypatch.setitem(
        srv._SCHEMAS, "n8n-nodes-base.gmail", {"credentials": ["gmailOAuth2"]}
    )
    monkeypatch.setitem(
        srv._SCHEMAS, "n8n-nodes-base.notion", {"credentials": ["notionApi"]}
    )
    workflow = {"nodes": [
        {
            "name": "Email privé du client",
            "type": "n8n-nodes-base.gmail",
            "parameters": {},
            "credentials": {
                "gmailOAuth2": {"id": "gmail-company-b", "name": "Google B"}
            },
        },
        {
            "name": "Base privée du client",
            "type": "n8n-nodes-base.notion",
            "parameters": {},
            "credentials": {
                "notionApi": {"id": "notion-company-b", "name": "Notion B"}
            },
        },
    ]}

    binding = srv.bind_managed_workspace_credentials(workflow, workspace, tmp_path)

    assert binding["ok"] is False
    assert workflow["nodes"][0]["credentials"] == {
        "gmailOAuth2": {"id": "gmail-company-a", "name": "Google A"}
    }
    assert "credentials" not in workflow["nodes"][1]
    assert binding["missing"] == [{
        "node": "Base privée du client",
        "credential_types": ["notionApi"],
        "category": "client_resource",
    }]
    assert "company-b" not in json.dumps(binding)


def test_managed_deploy_never_uses_global_credential_inventory(monkeypatch):
    srv = _server()
    monkeypatch.setitem(
        srv._SCHEMAS, "n8n-nodes-base.notion", {"credentials": ["notionApi"]}
    )
    monkeypatch.setattr(srv, "_deterministic_reheal", lambda _wf: 0)
    monkeypatch.setattr(srv, "_public_n8n_host", lambda *_args: None)
    monkeypatch.setattr(srv, "_managed_workspace_google_credentials", lambda *_a, **_k: {})
    monkeypatch.setattr(
        srv, "_client_cred_index",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("global inventory used")),
    )
    monkeypatch.setattr(
        srv, "reconcile_credentials",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("global reconciliation used")),
    )
    calls = []

    def api(_url, _key, method, path, body=None):
        calls.append((method, path, body))
        if method == "GET":
            return 200, {"data": []}
        raise AssertionError("managed workflow must not be imported without its account")

    monkeypatch.setattr(srv, "n8n_api", api)
    workflow = {"name": "Private", "nodes": [{
        "name": "Notion",
        "type": "n8n-nodes-base.notion",
        "parameters": {"resource": "page", "operation": "create"},
        "credentials": {"notionApi": {"id": "some-other-tenant", "name": "Other"}},
    }], "connections": {}}

    result = srv.deploy_to_n8n(
        "https://managed-n8n.test", "server-key", workflow,
        managed_workspace_id="company-a",
    )

    assert result["ok"] is False
    assert result["category"] == "client_resource"
    assert result["missing_resources"][0]["credential_types"] == ["notionApi"]
    assert all("/credentials" not in path for _, path, _ in calls)
    assert "credentials" not in workflow["nodes"][0]


def test_managed_generation_context_uses_only_explicit_workspace_subset(monkeypatch):
    srv = _server()
    monkeypatch.setattr(
        srv, "_client_cred_index",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("shared inventory used")),
    )

    empty = srv._available_accounts_block(
        "https://managed.test", "server-key", credential_index={}
    )
    owned = srv._available_accounts_block(
        "https://managed.test", "server-key",
        credential_index={
            "gmailOAuth2": [{"id": "workspace-id", "name": "Private Google"}],
        },
    )

    assert empty == ""
    assert "Gmail" in owned
    assert "workspace-id" not in owned and "Private Google" not in owned


def test_client_build_telemetry_contains_structure_only(tmp_path):
    srv = _server()
    private_values = {
        "prompt": "Contact alice@example.com about https://private.example/acme",
        "node": "Send contract to alice@example.com",
        "url": "https://private.example/customers/secret-id-123",
        "credential": "credential-secret-id",
        "error": "alice@example.com rejected secret-id-123",
    }
    workflow = {
        "id": private_values["credential"],
        "name": private_values["prompt"],
        "nodes": [{
            "id": "secret-node-id",
            "name": private_values["node"],
            "type": "n8n-nodes-base.httpRequest",
            "parameters": {
                "url": private_values["url"],
                "body": private_values["prompt"],
            },
            "credentials": {
                "httpHeaderAuth": {"id": private_values["credential"], "name": "Acme"}
            },
        }],
        "connections": {},
    }
    issues = [{
        "node": private_values["node"],
        "status": "error",
        "msg": private_values["error"],
    }]

    event = srv.record_client_build_structure(workflow, False, issues, tmp_path)
    path = tmp_path / "client_build_telemetry.jsonl"
    stored = path.read_text(encoding="utf-8")

    assert set(event) == {
        "v", "ts", "deliverable", "node_count", "edge_count",
        "node_types", "issue_classes",
    }
    assert event["node_types"] == {"n8n-nodes-base.httprequest": 1}
    assert event["issue_classes"] == {"error": 1}
    assert path.stat().st_mode & 0o777 == 0o600
    for value in private_values.values():
        assert value not in stored

    # A browser-controlled node type is not safe merely because it matches a
    # permissive identifier regex. Only exact catalogue types may be retained.
    malicious = json.loads(json.dumps(workflow))
    malicious["nodes"][0]["type"] = "alice@example.com"
    redacted = srv.record_client_build_structure(malicious, False, [], tmp_path)
    assert redacted["node_types"] == {"unknown": 1}


def test_customer_build_path_has_no_global_recipe_or_raw_lesson_promotion():
    srv = _server()
    source = __import__("inspect").getsource(srv.run_build)

    assert "recipe_library import learn" not in source
    assert "store_skeleton_auto" not in source
    assert "lessons_queue.jsonl" not in source
    assert "record_client_build_structure" in source


def test_customer_repair_trace_keeps_only_structural_deltas(tmp_path, monkeypatch):
    store = tmp_path / "repair_pairs.jsonl"
    outcomes = tmp_path / "repair_outcomes.jsonl"
    monkeypatch.setattr(pair_log, "STORE", store)
    monkeypatch.setattr(pair_log, "OUTCOMES", outcomes)
    pair_log._LOCAL.trace = None
    secret = "alice@example.com https://private.example/customer/secret-id"
    before = {"name": secret, "nodes": [{
        "name": secret,
        "type": "n8n-nodes-base.set",
        "parameters": {"value": secret},
    }], "connections": {}}
    after = json.loads(json.dumps(before))
    after["nodes"].append({
        "name": "Private destination",
        "type": "n8n-nodes-base.noOp",
        "parameters": {"notice": secret},
    })

    pair_log.begin_build(
        "job-random-id", "build", privacy_mode="structural",
        policy="current", customer_prompt=secret,
    )
    assert pair_log.record(
        before, after, "safe_fix", node=secret,
        issue={"status": "error", "msg": secret},
    ) is True
    assert pair_log.record_outcome(
        "job-random-id", "draft", deliverable=False, error=secret,
        model=secret, policy=secret,
    ) is True

    persisted = store.read_text(encoding="utf-8") + outcomes.read_text(encoding="utf-8")
    repair = json.loads(store.read_text(encoding="utf-8"))
    outcome = json.loads(outcomes.read_text(encoding="utf-8"))
    assert secret not in persisted
    assert "before" not in repair and "after" not in repair
    assert repair["before_structure"]["node_types"] == {"n8n-nodes-base.set": 1}
    assert repair["after_structure"]["node_count"] == 2
    assert repair["issue_status"] == "error"
    assert outcome["error"] is None
    assert outcome["model"] == "unknown"
    assert outcome["policy"] == "unknown"
    assert "customer_prompt" not in outcome
    assert store.stat().st_mode & 0o777 == 0o600
    assert outcomes.stat().st_mode & 0o777 == 0o600


def test_global_recipe_and_skeleton_promotions_fail_closed_by_default(tmp_path, monkeypatch):
    import recipe_library
    import skeleton_lib

    monkeypatch.setattr(recipe_library, "LEARNED", tmp_path / "recipes.jsonl")
    monkeypatch.setattr(skeleton_lib, "STORE", tmp_path / "skeletons.jsonl")
    workflow = {"nodes": [
        {"name": "A", "type": "n8n-nodes-base.manualTrigger", "parameters": {}},
        {"name": "B", "type": "n8n-nodes-base.set", "parameters": {}},
        {"name": "C", "type": "n8n-nodes-base.noOp", "parameters": {}},
    ], "connections": {}}

    assert recipe_library.learn("alice@example.com private prompt", workflow) is False
    assert skeleton_lib.store_skeleton_auto(
        "alice@example.com private prompt", workflow
    ) is False
    assert not recipe_library.LEARNED.exists()
    assert not skeleton_lib.STORE.exists()


def test_client_telemetry_refuses_a_symlink_target(tmp_path):
    srv = _server()
    target = tmp_path / "unrelated.txt"
    target.write_text("must remain unchanged", encoding="utf-8")
    (tmp_path / "client_build_telemetry.jsonl").symlink_to(target)

    with pytest.raises(OSError):
        srv.record_client_build_structure(
            {"nodes": [], "connections": {}}, True, [], tmp_path
        )

    assert target.read_text(encoding="utf-8") == "must remain unchanged"


def test_repair_telemetry_refuses_a_symlink_target(tmp_path, monkeypatch):
    target = tmp_path / "unrelated-repair.txt"
    target.write_text("must remain unchanged", encoding="utf-8")
    store = tmp_path / "repair_pairs.jsonl"
    store.symlink_to(target)
    monkeypatch.setattr(pair_log, "STORE", store)
    pair_log._LOCAL.trace = None
    pair_log.begin_build("job-safe", "build", privacy_mode="structural")

    before = {"nodes": [{"type": "n8n-nodes-base.set"}], "connections": {}}
    after = {"nodes": [{"type": "n8n-nodes-base.noOp"}], "connections": {}}
    assert pair_log.record(before, after, "safe_fix") is False
    assert target.read_text(encoding="utf-8") == "must remain unchanged"
