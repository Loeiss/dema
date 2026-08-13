from __future__ import annotations

from collections import Counter
import json

import pytest

from eval.planner_candidate_benchmark import (
    WORKFLOWS,
    BenchmarkCase,
    _CaseUsage,
    load_market_workflows,
)


def test_development_benchmark_is_stratified_and_unique() -> None:
    assert len(WORKFLOWS) == 30
    assert all(isinstance(case, BenchmarkCase) for case in WORKFLOWS)
    assert len({case.case_id for case in WORKFLOWS}) == 30
    assert Counter(case.stratum for case in WORKFLOWS) == {
        "certified_core": 10,
        "long_tail_candidate": 10,
        "composition": 10,
    }


def test_development_benchmark_never_contains_real_client_values() -> None:
    joined = "\n".join(
        f"{case.request}\n{case.answers}" for case in WORKFLOWS
    ).lower()
    assert "@gmail.com" not in joined
    assert "api_key" not in joined
    assert "bearer " not in joined
    assert all(case.family and case.request and case.answers for case in WORKFLOWS)


def test_each_stratum_is_an_independent_ten_case_slice() -> None:
    for stratum in ("certified_core", "long_tail_candidate", "composition"):
        selected = tuple(case for case in WORKFLOWS if case.stratum == stratum)
        assert len(selected) == 10
        assert all(case.stratum == stratum for case in selected)


def test_case_usage_prefers_complete_provider_cost() -> None:
    usage = _CaseUsage()
    on_usage, on_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    on_usage("deepseek/deepseek-v4-flash-0731", 1_000, 500)
    on_details({"cost": 0.000123})

    assert usage.report() == {
        "llm_calls": 1,
        "input_tokens": 1_000,
        "output_tokens": 500,
        "provider_usd": 0.000123,
        "cost_source": "provider_usage",
    }


def test_case_usage_falls_back_if_one_call_has_no_provider_cost() -> None:
    usage = _CaseUsage()
    first_usage, first_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    first_usage("deepseek/deepseek-v4-flash-0731", 1_000, 500)
    first_details({"cost": 0.000123})
    second_usage, second_details = usage.callbacks("deepseek/deepseek-v4-flash-0731")
    second_usage("deepseek/deepseek-v4-flash-0731", 500, 250)
    second_details({})

    assert usage.report()["provider_usd"] == 0.00027
    assert usage.report()["cost_source"] == "catalog_estimate"


def test_market_loader_is_bounded_and_drops_source_metadata(tmp_path) -> None:
    path = tmp_path / "market.jsonl"
    rows = [
        {"id": "a", "domain": "sales", "prompt": "Liste mes prospects",
         "source": "must-never-reach-report"},
        {"id": "b", "domain": "support", "prompt": "Résume les tickets",
         "source": "must-never-reach-report"},
    ]
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")

    cases = load_market_workflows(path, limit=1)

    assert cases == (BenchmarkCase(
        "market-a", "market_discovery", "sales", "Liste mes prospects",
        "Ne rien exécuter. Sélectionner seulement les capacités exactes et "
        "signaler toute valeur propre au client qui manque.",
    ),)
    assert "must-never-reach-report" not in repr(cases)


def test_market_loader_rejects_invalid_or_unbounded_input(tmp_path) -> None:
    path = tmp_path / "market.jsonl"
    path.write_text("{}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="cas marché invalide"):
        load_market_workflows(path)
    with pytest.raises(ValueError, match="corpus marché invalide"):
        load_market_workflows(path, limit=201)
