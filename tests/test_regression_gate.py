"""Tests for the zero-cost dev/holdout promotion gate."""
from __future__ import annotations

import importlib.util
import pathlib


ROOT = pathlib.Path(__file__).parent.parent


def _gate():
    spec = importlib.util.spec_from_file_location(
        "regression_gate", ROOT / "eval" / "regression_gate.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_holdout_stays_closed_without_enough_clean_dev_evidence():
    gate = _gate()
    rows = [
        {"id": str(i), "complexity": complexity,
         "client": "client_pret" if i >= 4 else "conditionnel", "bad": 0}
        for i, complexity in enumerate(["simple"] * 10 + ["medium"] * 10 + ["complex"] * 10)
    ]
    summary = gate.summarize(rows)
    earned, reasons = gate.dev_earns_holdout(summary)

    assert not earned
    assert any("client-prêt" in reason for reason in reasons)


def test_holdout_opens_only_after_stratified_clean_dev():
    gate = _gate()
    rows = [
        {"id": str(i), "complexity": complexity, "client": "client_pret", "bad": 0}
        for i, complexity in enumerate(["simple"] * 10 + ["medium"] * 10 + ["complex"] * 10)
    ]

    earned, reasons = gate.dev_earns_holdout(gate.summarize(rows))

    assert earned
    assert reasons == []


def test_frozen_holdout_is_stratified_and_has_no_dev_prompt_leak():
    spec = importlib.util.spec_from_file_location(
        "build_stratified_holdout30", ROOT / "eval" / "build_stratified_holdout30.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    rows = module.build()

    assert len(rows) == 30
    assert {row["split"] for row in rows} == {"holdout"}
    assert {row["benchmark_tier"] for row in rows} == {"simple", "medium", "hard"}
