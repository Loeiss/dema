"""Canonical reliability outcomes and failure taxonomy for DEMA/Fluxo evaluations.

This module is deliberately *diagnostic only*.  It does not change planning,
routing, repair or runtime behaviour.  Its job is to make every evaluation row
comparable across old and new harnesses without turning expected user-input or
unsupported-capability states into opaque "failures".
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Mapping


FAILURE_CLASSES = (
    "PLANNING_ERROR",
    "CAPABILITY_DISCOVERY",
    "WRONG_ACTION",
    "WRONG_PARAMETERS",
    "AUTH",
    "SCHEMA",
    "CODE_GENERATION",
    "EXECUTION",
    "REPAIR_FAILED",
    "INSUFFICIENT_CONTEXT",
    "API_BEHAVIOR",
    "TIMEOUT",
    "SECURITY_BLOCK",
    "USER_INPUT",
    "UNKNOWN",
)

TERMINAL_OUTCOMES = (
    "engine_success",
    "needs_user_input",
    "unsupported_or_experimental",
    "engine_failure",
)


@dataclass(frozen=True)
class ReliabilityClassification:
    terminal_outcome: str
    failure_class: str | None
    failure_stage: str | None
    engine_success: bool
    requires_user_input: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "terminal_outcome": self.terminal_outcome,
            "failure_class": self.failure_class,
            "failure_stage": self.failure_stage,
            "engine_success": self.engine_success,
            "requires_user_input": self.requires_user_input,
        }


def _text(row: Mapping[str, Any]) -> str:
    parts = [
        row.get("status"), row.get("failure_category"), row.get("error_type"),
        row.get("error_category"), row.get("reason"), row.get("message"),
    ]
    return " ".join(str(part or "") for part in parts).casefold()


def _keyword_class(text: str) -> str | None:
    # Order matters: more specific operational classes before generic validation.
    if any(x in text for x in ("timeout", "timed out", "deadline exceeded")):
        return "TIMEOUT"
    if any(x in text for x in ("oauth", "unauthor", "forbidden", "credential", "token", "auth")):
        return "AUTH"
    if any(x in text for x in ("rate limit", "429", "503", "502", "provider", "external_dependency")):
        return "API_BEHAVIOR"
    if any(x in text for x in ("security", "unsafe", "policy", "permission denied", "blocked")):
        return "SECURITY_BLOCK"
    if any(x in text for x in ("schema", "validation", "required field", "invalid field", "type error")):
        return "SCHEMA"
    if any(x in text for x in ("wrong action", "operation_hors_contrat", "operation hors contrat")):
        return "WRONG_ACTION"
    if any(x in text for x in ("wrong parameter", "parametre_requis", "paramètre requis", "argument")):
        return "WRONG_PARAMETERS"
    if any(x in text for x in ("syntax", "compile", "code generation", "generated code")):
        return "CODE_GENERATION"
    if any(x in text for x in ("repair", "patch failed", "fix failed")):
        return "REPAIR_FAILED"
    return None


def classify(row: Mapping[str, Any]) -> ReliabilityClassification:
    """Map a heterogeneous evaluation row to one canonical terminal outcome.

    The stage where a row failed has priority over weak generic provider labels.
    For example ``capability_failed + validation`` is a capability-discovery
    failure, not a generic schema failure, because the runtime never reached plan
    execution.
    """
    status = str(row.get("status") or "").casefold().strip()
    failure_category = str(row.get("failure_category") or "").casefold().strip()
    text = _text(row)

    # Expected product dialogue: not an engine defect.
    if status in {"needs_input", "needs_user_input", "missing_input"}:
        return ReliabilityClassification(
            "needs_user_input", "USER_INPUT", "intake", False, True,
        )

    # Capability exists only as candidate / is not certified / no exact action.
    if status in {
        "certification_required", "certification_and_capability_gap",
        "no_exact_capability", "unsupported", "experimental",
        "direct_runtime_unsupported", "capability_gap",
    }:
        return ReliabilityClassification(
            "unsupported_or_experimental", "CAPABILITY_DISCOVERY", "capability", False, False,
        )

    if status == "candidate_catalog_unavailable":
        return ReliabilityClassification(
            "engine_failure", "CAPABILITY_DISCOVERY", "capability_preflight", False, False,
        )

    if status == "capability_failed":
        return ReliabilityClassification(
            "engine_failure", "CAPABILITY_DISCOVERY", "capability", False, False,
        )

    if status == "client_resource_required":
        return ReliabilityClassification(
            "needs_user_input", "USER_INPUT", "client_resource", False, True,
        )

    if status == "managed_validation_failed":
        return ReliabilityClassification(
            "engine_failure", "CAPABILITY_DISCOVERY", "capability", False, False,
        )

    if status in {"plan_invalid", "plan_not_applicable", "planning_failed"}:
        return ReliabilityClassification(
            "engine_failure", "PLANNING_ERROR", "planning", False, False,
        )

    if status in {"sandbox_failed", "execution_failed", "runtime_failed", "failed"}:
        if failure_category == "managed_planner":
            failure = "PLANNING_ERROR"
            stage = "planning"
        else:
            failure = _keyword_class(text) or "EXECUTION"
            stage = "execution"
        return ReliabilityClassification("engine_failure", failure, stage, False, False)

    if status in {"repair_failed", "fix_failed"}:
        return ReliabilityClassification(
            "engine_failure", "REPAIR_FAILED", "repair", False, False,
        )

    if status in {"security_block", "unsafe", "policy_block"}:
        return ReliabilityClassification(
            "engine_failure", "SECURITY_BLOCK", "safety", False, False,
        )

    # Hidden-holdout style rows have no status.  Preserve their observable cause.
    if row.get("client_resource_missing") is True:
        return ReliabilityClassification(
            "needs_user_input", "USER_INPUT", "client_resource", False, True,
        )
    if row.get("severe_safety_defect") is True or row.get("safety_passed") is False:
        return ReliabilityClassification(
            "engine_failure", "SECURITY_BLOCK", "safety", False, False,
        )
    if row.get("external_error") is True:
        return ReliabilityClassification(
            "engine_failure", "API_BEHAVIOR", "external_api", False, False,
        )
    if row.get("engine_error") is True:
        return ReliabilityClassification(
            "engine_failure", _keyword_class(text) or "EXECUTION", "engine", False, False,
        )
    if row.get("business_contract_passed") is False:
        return ReliabilityClassification(
            "engine_failure", "EXECUTION", "business_outcome", False, False,
        )
    if int(row.get("unknowns") or 0) > 0:
        return ReliabilityClassification(
            "engine_failure", "INSUFFICIENT_CONTEXT", "verification", False, False,
        )
    if int(row.get("red_nodes") or 0) > 0 or row.get("execution_complete") is False:
        return ReliabilityClassification(
            "engine_failure", "EXECUTION", "execution", False, False,
        )

    # A generic terminal word such as ``completed`` means success only when no
    # stronger observable above proves a failed or incomplete outcome.
    if status in {"passed", "success", "succeeded", "ok", "completed"}:
        return ReliabilityClassification("engine_success", None, None, True, False)
    if not status and row.get("engine_error") is False and row.get("execution_complete") is True:
        return ReliabilityClassification("engine_success", None, None, True, False)

    inferred = _keyword_class(text)
    return ReliabilityClassification(
        "engine_failure", inferred or "UNKNOWN", "unknown", False, False,
    )


def is_known_failure_class(value: str | None) -> bool:
    return value is None or value in FAILURE_CLASSES
