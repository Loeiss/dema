from __future__ import annotations

import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from reliability_benchmark import benchmark_manifest, normalize_run, summarize


def _jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_normalize_does_not_invent_client_ready_from_managed_pass():
    row = normalize_run(
        {"case_id": "a", "status": "passed", "duration_seconds": 2.5},
        {"case_id": "a", "benchmark_tier": "hard", "tools": ["Slack", "HubSpot"]},
        source="managed_dev",
    )
    assert row["engine_success"] is True
    assert row["client_ready_success"] is None
    assert row["difficulty"] == "hard"
    assert row["apps_count"] == 2


def test_summary_separates_user_input_from_true_engine_failure():
    rows = [
        normalize_run({"case_id": "a", "status": "passed"}),
        normalize_run({"case_id": "b", "status": "needs_input"}),
        normalize_run({"case_id": "c", "status": "plan_invalid"}),
    ]
    report = summarize(rows)
    assert report["terminal_outcomes"] == {
        "engine_failure": 1,
        "engine_success": 1,
        "needs_user_input": 1,
    }
    assert report["engine_failure_classes"]["PLANNING_ERROR"] == 1
    assert report["non_success_diagnostic_classes"]["USER_INPUT"] == 1
    assert report["engine_failure_rate"]["failures"] == 1
    assert report["phase0_gate"]["all_engine_failures_classified"] is True


def test_manifest_rejects_dev_holdout_prompt_leak(tmp_path):
    dev = tmp_path / "dev.jsonl"
    hold = tmp_path / "hold.jsonl"
    _jsonl(dev, [{"id": "d1", "prompt": " Résume mes EMAILS ", "benchmark_tier": "simple"}])
    _jsonl(hold, [{"id": "h1", "prompt": "résume   mes emails", "benchmark_tier": "simple"}])
    with pytest.raises(ValueError, match="fuite"):
        benchmark_manifest(dev, hold)


def test_repo_dev_and_internal_holdout_are_separated():
    report = benchmark_manifest(
        ROOT / "eval" / "stratified_dev30.jsonl",
        ROOT / "eval" / "stratified_holdout30.jsonl",
    )
    assert report["development"]["cases"] == 30
    assert report["internal_holdout"]["cases"] == 30
    assert report["separation"] == {
        "case_id_overlap": 0,
        "normalized_prompt_overlap": 0,
    }
    assert report["internal_holdout"]["eligible_for_marketing_claim"] is False


def test_normalize_preserves_shadow_ml_and_runtime_signals_without_prompts():
    row = normalize_run({
        "case_id": "ml",
        "status": "sandbox_failed",
        "failure_category": "external_dependency",
        "model_trace": [{"model": "flash"}, {"model_id": "sonnet"}],
        "policy": "current",
        "runtime_kind": "managed",
        "nodes": 7,
        "repairs": 2,
        "candidate_actions_count": 3,
        "missing_capabilities_count": 1,
        "artifact_present": True,
        "sandbox_complete": False,
        "prompt": "must not leak",
    }, {
        "case_id": "ml", "classifier_score": 6, "tools": ["A", "B", "C"],
        "unseen_app": True, "documentation_quality": "openapi_clean",
    })
    assert row["models_used"] == ["flash", "sonnet"]
    assert row["strategy"] == "current"
    assert row["runtime_kind"] == "managed"
    assert row["difficulty_score"] == 6
    assert row["plan_nodes"] == 7
    assert row["candidate_actions"] == 3
    assert row["missing_capabilities"] == 1
    assert row["unseen_app"] is True
    assert row["label_provenance"] == "reliability_taxonomy_v1"
    assert "prompt" not in row


def test_normalize_and_summary_preserve_capability_gap_collections():
    normalized = normalize_run({
        "case_id": "gap",
        "status": "capability_gap",
        "candidate_actions": ["candidate-a", "candidate-b"],
        "required_apps": ["stripe", "slack"],
        "certified_operations": ["slack.send_message"],
        "missing_capabilities": ["stripe trigger"],
        "missing_connections": ["slack"],
        "managed_stage": "capability_selection",
        "capability_diagnostic_code": "capability_gap",
    })
    assert normalized["candidate_actions"] == 2
    assert normalized["missing_capabilities"] == 1
    assert normalized["required_apps"] == ["stripe", "slack"]
    report = summarize([normalized])
    assert report["runtime_diagnostic_codes"] == {"capability_gap": 1}
    assert report["required_apps"] == {"slack": 1, "stripe": 1}
    assert report["missing_capabilities"] == {"stripe trigger": 1}
    assert report["missing_connections"] == {"slack": 1}


def test_summary_reports_p50_p95_and_client_ready_strata():
    rows = []
    for i, cost in enumerate([1.0, 2.0, 3.0, 4.0]):
        rows.append({
            **normalize_run({
                "case_id": str(i), "status": "passed", "cost_eur": cost,
                "duration_seconds": cost * 10, "repair_count": i,
                "client_ready_success": i < 3,
                "client_ready_label_source": "independent_validator",
            }, {"case_id": str(i), "benchmark_tier": "simple", "unseen_app": i == 3}),
        })
    report = summarize(rows)
    assert report["economics"]["cost_eur"]["p50"] == 2.5
    assert report["economics"]["cost_eur"]["p95"] == pytest.approx(3.85)
    assert report["economics"]["cost_eur"]["sum"] == 10.0
    assert report["client_ready_by_difficulty"]["simple"]["successes"] == 3
    assert report["client_ready_by_unseen_app"]["True"]["rate"] == 0.0


def test_hidden_contract_client_ready_label_gets_provenance():
    raw = {
        "case_id": "h", "artifact_present": True, "sandbox_complete": True,
        "execution_complete": True, "business_contract_passed": True,
        "safety_passed": True, "red_nodes": 0, "unknowns": 0,
        "client_resource_missing": False, "engine_error": False,
        "external_error": False, "severe_safety_defect": False,
        "repetitions": 3, "successful_repetitions": 3,
    }
    normalized = normalize_run(raw)
    assert normalized["client_ready_success"] is True
    assert normalized["client_ready_label_source"] == "hidden_holdout_contract_v1"


def test_naked_client_ready_claim_is_not_counted_as_an_outcome_label():
    normalized = normalize_run({
        "case_id": "self-report", "status": "passed", "client_ready_success": True,
    })
    assert normalized["client_ready_success"] is None
    assert normalized["client_ready_label_source"] is None


def test_non_finite_economics_are_ignored():
    normalized = normalize_run({
        "case_id": "bad-cost", "status": "passed", "cost_eur": "NaN",
        "duration_seconds": "Infinity",
    })
    report = summarize([normalized])
    assert report["economics"]["cost_eur"]["count"] == 0
    assert report["economics"]["latency_seconds"]["count"] == 0


def test_summary_reports_frozen_app_familiarity_and_planning_provenance():
    rows = [
        normalize_run({
            "case_id": "known", "status": "passed", "repair_count": 0,
            "managed_plan_path": "deterministic_certified_read",
        }, {"case_id": "known", "app_familiarity": "known"}),
        normalize_run({
            "case_id": "new", "status": "plan_invalid", "repair_count": 2,
            "managed_plan_fallback": "synthetic_contract_graph",
            "managed_plan_path": "synthetic_contract_fallback",
        }, {"case_id": "new", "app_familiarity": "little_known"}),
    ]
    report = summarize(rows)
    assert report["by_app_familiarity"]["known"]["rate"] == 1.0
    assert report["by_app_familiarity"]["little_known"]["rate"] == 0.0
    assert report["planning_provenance"]["repair_count_measured"] == 2
    assert report["planning_provenance"]["repair_count_missing"] == 0
    assert report["planning_provenance"]["fallbacks"] == {
        "synthetic_contract_graph": 1,
    }


def test_false_successes_require_independent_client_ready_labels():
    labeled = [
        normalize_run({
            "case_id": "fp", "status": "passed", "client_ready_success": False,
            "client_ready_label_source": "independent_validator",
        }),
        normalize_run({
            "case_id": "fn", "status": "plan_invalid", "client_ready_success": True,
            "client_ready_label_source": "independent_validator",
        }),
    ]
    confusion = summarize(labeled)["independent_verification_confusion"]
    assert confusion["labeled_runs"] == 2
    assert confusion["false_successes"] == 1
    assert confusion["false_negatives"] == 1
    unlabeled = summarize([normalize_run({"case_id": "x", "status": "passed"})])
    assert unlabeled["independent_verification_confusion"]["false_successes"] is None
