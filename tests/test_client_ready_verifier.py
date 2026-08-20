from __future__ import annotations

import json

from eval.client_ready_verifier import (
    ClientReadyVerifier, FeatureEncoder, VerifierPolicy, labelled_rows,
    temporal_group_split, temporal_three_way_split, train_verifier,
)


def _rows(n: int = 120) -> list[dict]:
    rows = []
    for i in range(n):
        difficult = i % 4 == 0
        repaired = i % 5 == 0
        good = not difficult and not repaired
        # Add some non-trivial overlap so the model is calibrated rather than a lookup.
        if i % 11 == 0:
            good = not good
        rows.append({
            "case_id": f"case-{i}",
            "timestamp": f"2026-08-{1 + i // 6:02d}T{i % 24:02d}:00:00Z",
            "client_ready_success": good,
            "client_ready_label_source": "independent_validator",
            "engine_success": True,  # forbidden outcome leakage; same for every row
            "difficulty": "hard" if difficult else "simple",
            "difficulty_score": 8 if difficult else 1,
            "apps_count": 5 if difficult else 2,
            "strategy": "current",
            "runtime_kind": "managed",
            "model": "model-a",
            "repairs": 2 if repaired else 0,
            "had_repair": repaired,
            "plan_valid": True,
            "capability_resolved": True,
            "artifact_present": True,
            "sandbox_complete": not (i % 13 == 0),
            "static_validation_passed": True,
            "safety_validation_passed": True,
            "runtime_certified": True,
        })
    return rows


def test_labelled_rows_strip_outcome_leakage() -> None:
    rows = _rows(2)
    safe = labelled_rows(rows)
    assert "client_ready_success" not in safe[0]
    assert "engine_success" not in safe[0]
    assert safe[0]["_label"] == rows[0]["client_ready_success"]


def test_feature_encoder_does_not_encode_label_or_failure_class() -> None:
    a = {"apps_count": 2, "difficulty": "simple", "strategy": "current"}
    b = {**a, "client_ready_success": False, "failure_class": "EXECUTION"}
    encoder = FeatureEncoder.fit([a, b])
    assert encoder.encode(a) == encoder.encode(b)
    forbidden = {"client_ready_success", "engine_success", "terminal_outcome",
                 "failure_class", "failure_stage"}
    assert forbidden.isdisjoint(set(encoder.feature_names))


def test_temporal_split_keeps_case_replays_together() -> None:
    rows = _rows(40)
    rows.append({**rows[-1], "client_ready_success": not rows[-1]["client_ready_success"]})
    train, validation = temporal_group_split(rows)
    assert {row["case_id"] for row in train}.isdisjoint(
        {row["case_id"] for row in validation}
    )


def test_train_verifier_serializes_and_stays_shadow_until_gate() -> None:
    verifier, report = train_verifier(_rows())
    assert report["validation"]["brier"] < 0.35
    payload = verifier.as_dict()
    restored = ClientReadyVerifier.from_dict(json.loads(json.dumps(payload)))
    sample = _rows()[3]
    assert abs(verifier.probability(sample) - restored.probability(sample)) < 1e-10
    # Trust gate depends on both sample count and calibration; whatever the gate says,
    # the action must agree with the policy rather than inventing a deploy decision.
    assessment = restored.assess(sample)
    if restored.trusted_for_decisions:
        assert assessment["action"] in {"deploy", "extra_test", "repair_replan", "escalate"}
    else:
        assert assessment["action"] == "shadow_only"


def test_policy_is_conservative_when_model_not_trusted() -> None:
    policy = VerifierPolicy()
    assert policy.action(0.999, model_trusted=False) == "shadow_only"
    assert policy.action(0.99, model_trusted=True) == "deploy"
    assert policy.action(0.95, model_trusted=True) == "extra_test"
    assert policy.action(0.8, model_trusted=True) == "repair_replan"
    assert policy.action(0.2, model_trusted=True) == "escalate"


def test_unproven_boolean_client_ready_label_is_rejected() -> None:
    row = _rows(1)[0]
    row.pop("client_ready_label_source")
    assert labelled_rows([row]) == []


def test_three_way_split_keeps_calibration_separate_from_final_evaluation() -> None:
    train, calibration, evaluation = temporal_three_way_split(_rows(80))
    train_ids = {row["case_id"] for row in train}
    cal_ids = {row["case_id"] for row in calibration}
    eval_ids = {row["case_id"] for row in evaluation}
    assert train_ids.isdisjoint(cal_ids | eval_ids)
    assert cal_ids.isdisjoint(eval_ids)
    assert max(row["_order"] for row in train) <= min(row["_order"] for row in calibration)
    assert max(row["_order"] for row in calibration) <= min(row["_order"] for row in evaluation)
