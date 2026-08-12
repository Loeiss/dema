from __future__ import annotations

from collections import Counter

from eval.planner_candidate_benchmark import WORKFLOWS, BenchmarkCase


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
