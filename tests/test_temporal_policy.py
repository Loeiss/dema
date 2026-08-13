from __future__ import annotations

import pytest

from eval.temporal_policy import (TemporalPolicyError, build_temporal_policy,
                                  validate_temporal_values)


def test_policy_keeps_only_explicit_years_not_customer_text() -> None:
    policy = build_temporal_policy(
        "Compare le bilan 2024 à 2025 pour client-confidentiel@example.test"
    )
    assert policy == {
        "version": "1.0", "mode": "runtime_rolling_explicit_fixed",
        "allowed_fixed_years": [2024, 2025],
    }
    assert "client" not in str(policy)


def test_unrequested_frozen_year_is_rejected_in_values_keys_and_labels() -> None:
    policy = build_temporal_policy("Crée le tableau de l'année courante")
    for payload in (
        {"year": "2025"},
        {"columns": [{"label": "Chiffre d'affaires 2025"}]},
        {"sales_2025": []},
    ):
        with pytest.raises(TemporalPolicyError, match="année fixe non demandée"):
            validate_temporal_values(payload, policy)


def test_explicit_history_and_closed_runtime_time_are_accepted() -> None:
    policy = build_temporal_policy("Compare 2025 à l'année courante")
    validate_temporal_values({
        "history": "2025",
        "current": {"$time": {"op": "current_year", "timezone": "Europe/Paris"}},
        "since": {
            "$time": {"op": "days_ago", "timezone": "Europe/Paris", "days": 30},
        },
    }, policy)


def test_time_reference_fails_closed_on_extra_expression_or_bad_days() -> None:
    policy = build_temporal_policy("Aujourd'hui")
    for value in (
        {"$time": {"op": "today", "timezone": "UTC"}, "fallback": "2025"},
        {"$time": {"op": "days_ago", "days": -1}},
        {"$time": {"op": "eval", "timezone": "UTC"}},
    ):
        with pytest.raises(TemporalPolicyError):
            validate_temporal_values(value, policy)
