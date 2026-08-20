from __future__ import annotations

import pytest

from eval.active_learning import (
    build_candidates, campaign_plan, dedupe_candidates, hamming_distance,
    learning_gain_per_euro, semantic_fingerprint, teacher_acceptance,
)


def _row(case_id: str, prompt: str, failure: str, p: float, *, cost: float = 0.5) -> dict:
    return {
        "case_id": case_id,
        "prompt": prompt,
        "terminal_outcome": "engine_failure",
        "failure_class": failure,
        "difficulty": "hard",
        "apps": ["crm", "mail", "sheet"],
        "p_client_ready": p,
        "estimated_teacher_cost_eur": cost,
    }


def test_semantic_fingerprint_is_stable_and_near_paraphrases_are_close() -> None:
    a = semantic_fingerprint("Cherche le contact HubSpot puis envoie un email Gmail")
    b = semantic_fingerprint("Cherche le contact HubSpot et ensuite envoie un email Gmail")
    c = semantic_fingerprint("Calcule la TVA d'un fichier CSV local")
    assert a == semantic_fingerprint("Cherche le contact HubSpot puis envoie un email Gmail")
    assert hamming_distance(a, b) < hamming_distance(a, c)


def test_dedupe_keeps_higher_value_duplicate() -> None:
    rows = [
        _row("a", "Cherche le contact HubSpot puis envoie Gmail", "PLANNING_ERROR", 0.5),
        _row("b", "Cherche le contact HubSpot puis envoie Gmail", "PLANNING_ERROR", 0.2),
    ]
    candidates = build_candidates(rows)
    kept = dedupe_candidates(candidates)
    assert len(kept) == 1
    assert kept[0].case_id == "a"


def test_campaign_respects_budget_and_compares_random() -> None:
    rows = [
        _row(f"c{i}", f"Cas distinct {i} avec opération {i*i} et service api_{i}",
             "EXECUTION" if i % 2 else "PLANNING_ERROR", 0.48 + (i % 3) * 0.01, cost=0.4)
        for i in range(12)
    ]
    plan = campaign_plan(rows, budget_eur=2.0, default_teacher_cost_eur=0.4)
    assert plan["estimated_spend_eur"] <= 2.0
    assert plan["selected_cases"] <= 5
    assert "random_baseline" in plan
    assert plan["teacher_acceptance_rule"] == "independent_validator_plus_artifact_sha256"


def test_teacher_output_never_self_certifies() -> None:
    base = {
        "case_id": "a",
        "independent_validation_passed": True,
        "artifact_sha256": "sha256:" + "a" * 64,
        "teacher_model": "frontier",
    }
    assert teacher_acceptance({**base, "validator": "teacher"})["accepted"] is False
    accepted = teacher_acceptance({**base, "validator": "sandbox+contract-v2"})
    assert accepted["accepted"] is True
    assert "teacher_output" not in accepted


def test_gain_per_euro() -> None:
    assert learning_gain_per_euro(0.7, 0.8, 2.0) == pytest.approx(0.05)
