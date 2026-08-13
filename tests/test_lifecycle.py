"""Provider-neutral lifecycle monitoring and recovery safety tests."""
from __future__ import annotations

import json
import pathlib
import stat
import sys

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[1]
EVAL = ROOT / "eval"
SITE = ROOT / "site"
if str(EVAL) not in sys.path:
    sys.path.insert(0, str(EVAL))
if str(SITE) not in sys.path:
    sys.path.insert(0, str(SITE))

from execution_router import ExecutionResult, ExecutionStatus  # noqa: E402
from lifecycle import (  # noqa: E402
    ExecutionObservation,
    FailureOwner,
    LifecycleMonitor,
    RecoveryAction,
    plan_recovery,
)


def _observation(**overrides):
    values = {
        "workspace_id": "workspace-a",
        "automation_id": "automation-a",
        "build_id": "build-a",
        "step_id": "step-a",
        "provider": "pipedream",
        "status": "failed",
        "effect": "read",
        "error_category": "external_dependency",
    }
    values.update(overrides)
    return ExecutionObservation(**values)


def test_client_resource_is_requested_not_repaired():
    decision = plan_recovery(_observation(error_category="account_disconnected"))
    assert decision.owner is FailureOwner.CLIENT_RESOURCE
    assert decision.action is RecoveryAction.REQUEST_CLIENT_RESOURCE
    assert decision.retry_allowed is False


def test_external_read_gets_bounded_backoff():
    decision = plan_recovery(_observation(attempt=2, max_attempts=3))
    assert decision.action is RecoveryAction.RETRY_WITH_BACKOFF
    assert decision.retry_allowed is True
    assert decision.delay_seconds == 10


def test_non_idempotent_write_is_never_replayed():
    decision = plan_recovery(_observation(effect="write"))
    assert decision.action is RecoveryAction.DEFER_EXTERNAL
    assert decision.retry_allowed is False
    assert decision.reason == "non_idempotent_write_not_replayed"


def test_idempotent_write_can_retry_within_budget():
    decision = plan_recovery(_observation(effect="write", idempotency_key="opaque-key"))
    assert decision.action is RecoveryAction.RETRY_WITH_BACKOFF
    assert decision.retry_allowed is True


def test_engine_failure_routes_to_existing_repair_logic():
    decision = plan_recovery(_observation(
        error_category="provider_contract", repair_class="fix_schema",
    ), issue="invalid configuration")
    assert decision.owner is FailureOwner.ENGINE
    assert decision.action is RecoveryAction.REPAIR
    assert decision.reason == "deterministic_checks_then_targeted_llm"


def test_runtime_input_contract_is_owned_by_engine_repair():
    decision = plan_recovery(_observation(error_category="runtime_input_contract"))
    assert decision.owner is FailureOwner.ENGINE
    assert decision.action is RecoveryAction.REPAIR


def test_monitor_log_never_contains_raw_issue_or_idempotency_key(tmp_path):
    monitor = LifecycleMonitor(data_dir=tmp_path)
    observation = _observation(
        effect="write", idempotency_key="secret-idempotency-value",
        error_category="account_disconnected",
    )
    monitor.observe(observation, issue="Authorization: Bearer top-secret-token")
    text = monitor.path.read_text(encoding="utf-8")
    assert "top-secret-token" not in text
    assert "secret-idempotency-value" not in text
    for raw_id in ("workspace-a", "automation-a", "build-a", "step-a"):
        assert raw_id not in text
    row = json.loads(text)
    assert row["workspace_id"].startswith("ws_")
    assert row["automation_id"].startswith("au_")
    assert row["build_id"].startswith("bu_")
    assert row["step_id"].startswith("st_")
    assert row["has_idempotency_key"] is True
    assert row["decision"]["action"] == "request_client_resource"
    assert stat.S_IMODE(monitor.path.stat().st_mode) == 0o600

    monitor.observe(observation, issue="same normalized incident")
    repeated = [json.loads(line) for line in monitor.path.read_text().splitlines()]
    for field in ("workspace_id", "automation_id", "build_id", "step_id"):
        assert repeated[0][field] == repeated[1][field]


def test_platform_auth_is_an_engine_incident_not_a_client_question():
    decision = plan_recovery(
        _observation(error_category="provider_auth", repair_class="refresh_platform_auth"),
        issue="provider server authentication failed",
    )
    assert decision.owner is FailureOwner.ENGINE
    assert decision.action is RecoveryAction.REPAIR


def test_ingest_normalized_results(tmp_path):
    monitor = LifecycleMonitor(data_dir=tmp_path)
    result = ExecutionResult(
        build_id="build-a", step_id="step-a", provider="pipedream",
        status=ExecutionStatus.FAILED, error_category="provider_rate_limit",
    )
    decisions = monitor.ingest_results(
        [result], workspace_id="workspace-a", automation_id="automation-a",
    )
    # Missing effect proof is a possible write, never an implicit read retry.
    assert decisions[0].action is RecoveryAction.DEFER_EXTERNAL
    assert decisions[0].reason == "non_idempotent_write_not_replayed"
    assert len(monitor.path.read_text(encoding="utf-8").splitlines()) == 1


def test_ingest_explicit_read_can_use_bounded_retry(tmp_path):
    monitor = LifecycleMonitor(data_dir=tmp_path)
    result = ExecutionResult(
        build_id="build-a", step_id="step-a", provider="pipedream",
        status=ExecutionStatus.FAILED, error_category="provider_rate_limit",
    )

    decisions = monitor.ingest_results(
        [result], workspace_id="workspace-a", automation_id="automation-a",
        effects={"step-a": "read"},
    )

    assert decisions[0].action is RecoveryAction.RETRY_WITH_BACKOFF


def test_existing_permissive_lifecycle_file_is_tightened_to_0600(tmp_path):
    path = tmp_path / "lifecycle_events.jsonl"
    path.write_text("", encoding="utf-8")
    path.chmod(0o644)

    LifecycleMonitor(data_dir=tmp_path).observe(_observation())

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("field", [
    "workspace_id", "automation_id", "build_id", "step_id", "provider",
])
def test_observation_rejects_empty_scope(field):
    with pytest.raises(ValueError):
        _observation(**{field: ""})


def test_n8n_final_verdict_enters_the_same_lifecycle_loop(tmp_path, monkeypatch):
    import server

    monkeypatch.setenv("FLUXO_DATA_DIR", str(tmp_path))
    state = {
        "workspace_id": "workspace-a",
        "automation_id": "automation-a",
        "deliverable": False,
    }
    summary = server._observe_build_lifecycle("build-a", state, [{
        "node": "HubSpot",
        "status": "error",
        "msg": "OAuth account not connected; Authorization: Bearer never-log-this",
    }])

    assert summary["ok"] is True
    assert summary["decisions"] == {
        "client_resource:request_client_resource": 1,
    }
    text = (tmp_path / "lifecycle_events.jsonl").read_text(encoding="utf-8")
    assert "never-log-this" not in text
    assert json.loads(text)["provider"] == "n8n"


def test_n8n_external_incident_never_replays_a_possible_write(tmp_path, monkeypatch):
    import server

    monkeypatch.setenv("FLUXO_DATA_DIR", str(tmp_path))
    state = {
        "workspace_id": "workspace-a",
        "automation_id": "automation-a",
        "deliverable": False,
        "bench_incident": "service unavailable 503",
    }
    summary = server._observe_build_lifecycle("build-b", state, [])

    assert summary["decisions"] == {
        "external_dependency:defer_external": 1,
    }
