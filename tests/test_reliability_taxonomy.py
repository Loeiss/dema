from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from reliability_taxonomy import FAILURE_CLASSES, classify


def test_expected_user_input_is_not_an_opaque_engine_failure():
    result = classify({"status": "needs_input", "missing_values": 2})
    assert result.terminal_outcome == "needs_user_input"
    assert result.failure_class == "USER_INPUT"
    assert result.requires_user_input is True


def test_capability_stage_has_priority_over_generic_validation_label():
    result = classify({"status": "capability_failed", "failure_category": "validation"})
    assert result.failure_class == "CAPABILITY_DISCOVERY"
    assert result.failure_stage == "capability"


def test_planner_failure_and_execution_failure_are_separate():
    assert classify({"status": "plan_invalid"}).failure_class == "PLANNING_ERROR"
    assert classify({"status": "sandbox_failed", "failure_category": "managed_planner"}).failure_class == "PLANNING_ERROR"
    assert classify({"status": "sandbox_failed", "failure_category": "external_dependency"}).failure_class == "API_BEHAVIOR"


def test_hidden_holdout_observables_map_to_stable_classes():
    assert classify({"external_error": True}).failure_class == "API_BEHAVIOR"
    assert classify({"client_resource_missing": True}).terminal_outcome == "needs_user_input"
    assert classify({"safety_passed": False}).failure_class == "SECURITY_BLOCK"


def test_generic_completed_status_cannot_override_explicit_failure_evidence():
    result = classify({"status": "completed", "business_contract_passed": False})
    assert result.terminal_outcome == "engine_failure"
    assert result.failure_stage == "business_outcome"


def test_taxonomy_is_closed_and_unknown_is_explicit():
    result = classify({"status": "mystery_state"})
    assert result.failure_class == "UNKNOWN"
    assert result.failure_class in FAILURE_CLASSES


def test_direct_runtime_unsupported_is_a_capability_outcome():
    result = classify({"status": "direct_runtime_unsupported"})
    assert result.terminal_outcome == "unsupported_or_experimental"
    assert result.failure_class == "CAPABILITY_DISCOVERY"
    assert result.failure_stage == "capability"


def test_client_resource_required_is_not_an_engine_failure():
    result = classify({"status": "client_resource_required"})
    assert result.terminal_outcome == "needs_user_input"
    assert result.failure_class == "USER_INPUT"
    assert result.requires_user_input is True


def test_managed_validation_failure_is_classified_at_capability_stage():
    result = classify({"status": "managed_validation_failed"})
    assert result.terminal_outcome == "engine_failure"
    assert result.failure_class == "CAPABILITY_DISCOVERY"
    assert result.failure_stage == "capability"


def test_candidate_catalog_outage_is_a_preflight_engine_failure():
    result = classify({"status": "candidate_catalog_unavailable"})
    assert result.terminal_outcome == "engine_failure"
    assert result.failure_class == "CAPABILITY_DISCOVERY"
    assert result.failure_stage == "capability_preflight"


def test_explicit_capability_gap_is_not_unknown():
    result = classify({"status": "capability_gap"})
    assert result.terminal_outcome == "unsupported_or_experimental"
    assert result.failure_class == "CAPABILITY_DISCOVERY"
