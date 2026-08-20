from __future__ import annotations

import json

import pytest

from eval.distillation_pilot import (
    DistillationError, build_validated_dataset, dataset_commitment,
    evaluate_student, export_dataset, safe_feature_record, temporal_class_split,
)


def _row(case: str, label: str, ts: int) -> dict:
    return {
        "case_id": case,
        "terminal_outcome": "engine_failure",
        "failure_class": label,
        "failure_stage": "execution" if label == "EXECUTION" else "planning",
        "status": "execution_failed" if label == "EXECUTION" else "plan_invalid",
        "difficulty": "hard",
        "apps": ["hubspot", "gmail"],
        "runtime_kind": "managed",
        "strategy": "current",
        "ts": ts,
    }


def test_dataset_accepts_only_canonical_independently_rederived_labels() -> None:
    rows = [
        _row("a", "PLANNING_ERROR", 1),
        _row("b", "EXECUTION", 2),
        {**_row("c", "UNKNOWN", 3)},
        {**_row("d", "AUTH", 4), "terminal_outcome": "needs_user_input"},
    ]
    dataset = build_validated_dataset(rows)
    assert {row["case_id"] for row in dataset} == {"a", "b"}
    assert {row["label"] for row in dataset} == {"PLANNING_ERROR", "EXECUTION"}


def test_safe_features_do_not_copy_prompt_answers_logs_or_secretish_values() -> None:
    row = {
        **_row("a", "EXECUTION", 1),
        "prompt": "client secret text",
        "answers": "private account id",
        "message": "Bearer " + "very-secret-token-value-1234567890",
        "model": "sk-abcdefghijklmnopqrstuvwxyz123456",
    }
    safe = safe_feature_record(row)
    blob = json.dumps(safe)
    assert "client secret text" not in blob
    assert "private account id" not in blob
    assert "very-secret-token" not in blob
    assert "sk-abcdefghijklmnopqrstuvwxyz" not in blob
    assert "[redacted]" in blob


def test_temporal_class_split_never_splits_same_case_id() -> None:
    rows = []
    for i in range(6):
        rows.append(_row(f"p{i}", "PLANNING_ERROR", i))
        rows.append(_row(f"e{i}", "EXECUTION", 20 + i))
    dataset = build_validated_dataset(rows)
    train, validation = temporal_class_split(dataset, validation_fraction=0.33)
    assert {row["case_id"] for row in train}.isdisjoint({row["case_id"] for row in validation})
    assert {row["label"] for row in validation} == {"PLANNING_ERROR", "EXECUTION"}


def test_dataset_commitment_is_stable_across_input_order() -> None:
    dataset = build_validated_dataset([
        _row("a", "PLANNING_ERROR", 1), _row("b", "EXECUTION", 2),
    ])
    assert dataset_commitment(dataset) == dataset_commitment(list(reversed(dataset)))


def test_export_requires_explicit_model_license_review_for_training(tmp_path) -> None:
    rows = []
    for i in range(8):
        rows += [_row(f"p{i}", "PLANNING_ERROR", i), _row(f"e{i}", "EXECUTION", 100+i)]
    manifest = export_dataset(
        rows,
        train_path=tmp_path / "train.jsonl",
        validation_path=tmp_path / "val.jsonl",
        manifest_path=tmp_path / "manifest.json",
    )
    assert manifest["training_authorized"] is False
    assert manifest["privacy_contract"].startswith("metadata_only")
    first = json.loads((tmp_path / "train.jsonl").read_text().splitlines()[0])
    assert first["messages"][-1]["content"] in {"PLANNING_ERROR", "EXECUTION"}


def test_student_gate_is_conservative_and_shadow_only_without_enough_cases() -> None:
    rows = [_row(f"p{i}", "PLANNING_ERROR", i) for i in range(12)]
    dataset = build_validated_dataset(rows)
    predictions = [
        {"case_id": row["case_id"], "predicted_label": row["label"], "latency_ms": 2, "cost_eur": 0}
        for row in dataset
    ]
    report = evaluate_student(
        dataset, predictions, student_model_id="tiny-model", license_reviewed=True,
    )
    assert report["quality_gate_passed"] is True
    assert report["rollout_eligible"] is False
    assert report["decision"] == "pilot_pass_review_required"


def test_prediction_coverage_is_required() -> None:
    dataset = build_validated_dataset([
        _row("a", "PLANNING_ERROR", 1), _row("b", "EXECUTION", 2),
    ])
    with pytest.raises(DistillationError, match="manquantes"):
        evaluate_student(dataset, [{"case_id": "a", "predicted_label": "PLANNING_ERROR"}])
