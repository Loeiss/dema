"""Fail-closed checks for the isolated runtime-routing probe corpus."""
from __future__ import annotations

from copy import deepcopy
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from runtime_probe import (  # noqa: E402
    EVALUATION_ROLE,
    EXPECTED_COUNTS,
    RuntimeProbeValidationError,
    load_probe,
    validate_probe,
)


def test_default_runtime_probe_is_balanced_and_separate_from_dev_holdout():
    report = validate_probe(load_probe())

    assert report == {
        "valid": True,
        "evaluation_role": "development_probe",
        "eligible_as_holdout": False,
        "rows": 12,
        "counts": EXPECTED_COUNTS,
        "reference_rows_checked": 60,
    }

    assert EVALUATION_ROLE == "development_probe"
    assert all(row["evaluation_role"] == EVALUATION_ROLE for row in load_probe())


@pytest.mark.parametrize("invalid_role", ["holdout", None])
def test_probe_can_never_be_relabelled_as_holdout(invalid_role):
    rows = load_probe()
    changed = deepcopy(rows)
    if invalid_role is None:
        changed[0].pop("evaluation_role")
    else:
        changed[0]["evaluation_role"] = invalid_role

    with pytest.raises(RuntimeProbeValidationError, match="invalid_evaluation_role"):
        validate_probe(changed)


def test_probe_rejects_balance_drift_and_reference_lineage():
    rows = load_probe()
    changed = deepcopy(rows)
    changed[0]["gold_class"] = "integration_control"
    changed[0]["gold_runtime"] = "n8n_or_pipedream"
    with pytest.raises(RuntimeProbeValidationError, match="gold_class_balance_changed"):
        validate_probe(changed)

    changed = deepcopy(rows)
    changed[0]["source_id"] = "p69"
    with pytest.raises(RuntimeProbeValidationError, match="reference_lineage_forbidden"):
        validate_probe(changed)


def test_probe_rejects_a_copied_holdout_prompt():
    rows = load_probe()
    holdout = [
        __import__("json").loads(line)
        for line in (ROOT / "eval" / "stratified_holdout30.jsonl").read_text().splitlines()
        if line.strip()
    ]
    changed = deepcopy(rows)
    changed[0]["prompt"] = holdout[0]["prompt"]
    with pytest.raises(RuntimeProbeValidationError, match="reference_prompt_copy"):
        validate_probe(changed)


def test_browser_route_requires_every_safety_gate():
    rows = load_probe()
    changed = deepcopy(rows)
    browser = next(row for row in changed if row["gold_class"] == "browser_conditional")
    browser["route_preconditions"].remove("automation_authorized")

    with pytest.raises(RuntimeProbeValidationError, match="browser_gates_missing"):
        validate_probe(changed)


def test_delegated_scraper_cannot_become_an_implicit_browser_route():
    rows = load_probe()
    changed = deepcopy(rows)
    delegated = next(row for row in changed if row["gold_class"] == "delegated_scraper")
    delegated["gold_runtime"] = "browser"

    with pytest.raises(RuntimeProbeValidationError, match="gold_runtime_mismatch"):
        validate_probe(changed)
