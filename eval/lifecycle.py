"""Provider-neutral monitoring and recovery decisions for Fluxo automations.

The lifecycle layer receives the normalized results emitted by runtime adapters.
It does not execute a repair itself: it produces a fail-closed decision that the
existing repair engine can consume.  In particular, a write is never replayed
unless the caller supplied an idempotency key.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import os
import pathlib
import threading
import time
from typing import Any, Iterable, Mapping

try:  # Package imports in the app; flat imports in legacy eval scripts.
    from .automation_ir import Effect
    from .data_paths import telemetry_path
    from .execution_router import ExecutionResult, ExecutionStatus, sanitize_result
    from .repair_router import classify_issue, route_repair
except ImportError:  # pragma: no cover - legacy flat imports
    from automation_ir import Effect
    from data_paths import telemetry_path
    from execution_router import ExecutionResult, ExecutionStatus, sanitize_result
    from repair_router import classify_issue, route_repair


class FailureOwner(str, Enum):
    """The party or boundary that must resolve a failed execution."""

    ENGINE = "engine"
    CLIENT_RESOURCE = "client_resource"
    EXTERNAL_DEPENDENCY = "external_dependency"
    UNKNOWN = "unknown"


class RecoveryAction(str, Enum):
    """A side-effect-free instruction for the lifecycle orchestrator."""

    NONE = "none"
    REPAIR = "repair"
    REQUEST_CLIENT_RESOURCE = "request_client_resource"
    RETRY_WITH_BACKOFF = "retry_with_backoff"
    DEFER_EXTERNAL = "defer_external"
    INVESTIGATE = "investigate"


_CLIENT_CATEGORIES = {
    "client_resource", "missing_credential", "missing_resource",
    "client_permission_denied", "oauth_required", "account_disconnected",
}
_EXTERNAL_CATEGORIES = {
    "external_dependency", "provider_rate_limit", "timeout", "network",
    "service_unavailable", "anti_bot", "provider_unavailable",
}
_ENGINE_CATEGORIES = {
    "engine", "provider_contract", "unverified_effect", "invalid_ir",
    "configuration", "runtime_error", "dependency_failed", "provider_auth",
    "platform_auth", "invalid_output_reference", "missing_step_output",
    "missing_output_path", "invalid_condition", "invalid_foreach",
    "foreach_limit", "invalid_dependency_graph", "invalid_control_primitive",
    "code_side_effect_blocked", "effect_not_certified",
    "destructive_action_blocked", "durable_control_required",
    "write_delivery_not_certified", "idempotency_ledger_required",
    "runtime_input_contract",
}
_WRITE_LOCK = threading.Lock()


@dataclass(frozen=True)
class ExecutionObservation:
    """Secret-free execution metadata used by monitoring and repair routing."""

    workspace_id: str
    automation_id: str
    build_id: str
    step_id: str
    provider: str
    status: ExecutionStatus | str
    # Unknown effects are treated as possible writes.  A caller must prove READ
    # explicitly before an external failure can enter the retry path.
    effect: Effect | str = Effect.WRITE
    error_category: str | None = None
    repair_class: str | None = None
    attempt: int = 1
    max_attempts: int = 3
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        for field in ("workspace_id", "automation_id", "build_id", "step_id", "provider"):
            value = getattr(self, field)
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
                raise ValueError(f"{field} must be a non-empty string")
            object.__setattr__(self, field, value.strip())
        object.__setattr__(self, "status", ExecutionStatus(self.status))
        object.__setattr__(self, "effect", Effect(self.effect))
        if self.attempt < 1 or self.max_attempts < 1:
            raise ValueError("attempt and max_attempts must be positive")
        if self.attempt > self.max_attempts:
            raise ValueError("attempt cannot exceed max_attempts")


@dataclass(frozen=True)
class RecoveryDecision:
    """Deterministic next step; executing it remains the orchestrator's job."""

    owner: FailureOwner
    action: RecoveryAction
    retry_allowed: bool
    delay_seconds: int | None
    reason: str
    repair_class: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the stable, JSON-safe public decision."""
        return {
            "owner": self.owner.value,
            "action": self.action.value,
            "retry_allowed": self.retry_allowed,
            "delay_seconds": self.delay_seconds,
            "reason": self.reason,
            "repair_class": self.repair_class,
        }


def failure_owner(error_category: str | None, issue: Mapping[str, Any] | str = "") -> FailureOwner:
    """Classify a normalized failure, with the existing issue router as fallback."""
    category = str(error_category or "").strip().lower()
    if category in _CLIENT_CATEGORIES:
        return FailureOwner.CLIENT_RESOURCE
    if category in _EXTERNAL_CATEGORIES:
        return FailureOwner.EXTERNAL_DEPENDENCY
    if category in _ENGINE_CATEGORIES:
        return FailureOwner.ENGINE
    fallback = classify_issue(issue)
    try:
        return FailureOwner(fallback)
    except ValueError:
        return FailureOwner.UNKNOWN


def _retry_is_safe(observation: ExecutionObservation) -> bool:
    return observation.effect is Effect.READ or bool(observation.idempotency_key)


def _backoff_seconds(attempt: int) -> int:
    return min(300, 5 * (2 ** max(0, attempt - 1)))


def plan_recovery(
    observation: ExecutionObservation,
    *,
    issue: Mapping[str, Any] | str = "",
    class_stats: list[dict[str, Any]] | None = None,
) -> RecoveryDecision:
    """Choose the next safe action from the observed final runtime state."""
    if observation.status is ExecutionStatus.SUCCEEDED:
        return RecoveryDecision(
            FailureOwner.UNKNOWN, RecoveryAction.NONE, False, None, "execution_succeeded",
        )
    if observation.status in {ExecutionStatus.CAPTURED, ExecutionStatus.SKIPPED}:
        return RecoveryDecision(
            FailureOwner.UNKNOWN, RecoveryAction.NONE, False, None,
            "execution_not_attempted",
        )

    owner = failure_owner(observation.error_category, issue)
    if owner is FailureOwner.CLIENT_RESOURCE:
        return RecoveryDecision(
            owner, RecoveryAction.REQUEST_CLIENT_RESOURCE, False, None,
            "client_account_or_resource_required", observation.repair_class,
        )
    if owner is FailureOwner.EXTERNAL_DEPENDENCY:
        safe = _retry_is_safe(observation)
        available = observation.attempt < observation.max_attempts
        if safe and available:
            return RecoveryDecision(
                owner, RecoveryAction.RETRY_WITH_BACKOFF, True,
                _backoff_seconds(observation.attempt), "bounded_safe_retry",
                observation.repair_class,
            )
        reason = "retry_budget_exhausted" if safe else "non_idempotent_write_not_replayed"
        return RecoveryDecision(
            owner, RecoveryAction.DEFER_EXTERNAL, False, None, reason,
            observation.repair_class,
        )
    if owner is FailureOwner.ENGINE:
        routed = route_repair(issue, observation.repair_class, class_stats or [])
        return RecoveryDecision(
            owner, RecoveryAction.REPAIR, False, None,
            str(routed.get("action") or "deterministic_checks_then_targeted_llm"),
            observation.repair_class,
        )
    return RecoveryDecision(
        FailureOwner.UNKNOWN, RecoveryAction.INVESTIGATE, False, None,
        "unclassified_failure", observation.repair_class,
    )


def _fingerprint(observation: ExecutionObservation, decision: RecoveryDecision) -> str:
    material = "|".join((
        observation.provider,
        observation.error_category or "unknown",
        observation.repair_class or "unknown",
        decision.owner.value,
        decision.action.value,
    ))
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:20]


def _pseudonym(scope: str, value: str) -> str:
    """Return a deterministic, domain-separated telemetry identifier.

    Workspace IDs are random UUIDs in Fluxo, so a one-way digest preserves
    correlation without persisting the tenant identifier itself.  Domain
    separation prevents an identical value used in two fields from producing
    the same pseudonym.
    """
    digest = hashlib.sha256(
        f"fluxo:lifecycle:v1:{scope}:{value}".encode("utf-8")
    ).hexdigest()[:32]
    prefix = {
        "workspace": "ws",
        "automation": "au",
        "build": "bu",
        "step": "st",
    }[scope]
    return f"{prefix}_{digest}"


def _append_private_line(path: pathlib.Path, encoded: bytes) -> None:
    """Append one telemetry row to a regular private file (mode 0600)."""
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT
    flags |= getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    try:
        # Tighten a file created by an older release or a permissive umask.
        os.fchmod(descriptor, 0o600)
        view = memoryview(encoded)
        while view:
            written = os.write(descriptor, view)
            if written <= 0:  # pragma: no cover - defensive OS boundary
                raise OSError("lifecycle telemetry write failed")
            view = view[written:]
    finally:
        os.close(descriptor)


class LifecycleMonitor:
    """Append normalized lifecycle events and return recovery decisions."""

    def __init__(self, *, data_dir: str | pathlib.Path | None = None):
        self.path = telemetry_path("lifecycle_events.jsonl", data_dir)

    def observe(
        self,
        observation: ExecutionObservation,
        *,
        issue: Mapping[str, Any] | str = "",
        class_stats: list[dict[str, Any]] | None = None,
    ) -> RecoveryDecision:
        """Record one sanitized event and compute its safe next action."""
        decision = plan_recovery(observation, issue=issue, class_stats=class_stats)
        row = {
            "ts": int(time.time()),
            "workspace_id": _pseudonym("workspace", observation.workspace_id),
            "automation_id": _pseudonym("automation", observation.automation_id),
            "build_id": _pseudonym("build", observation.build_id),
            "step_id": _pseudonym("step", observation.step_id),
            "provider": observation.provider,
            "status": observation.status.value,
            "effect": observation.effect.value,
            "error_category": observation.error_category,
            "repair_class": observation.repair_class,
            "attempt": observation.attempt,
            "max_attempts": observation.max_attempts,
            "has_idempotency_key": bool(observation.idempotency_key),
            "fingerprint": _fingerprint(observation, decision),
            "decision": decision.to_dict(),
        }
        # No raw error, output, token, account reference or idempotency key is stored.
        safe_row = sanitize_result(row)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        encoded = (
            json.dumps(safe_row, ensure_ascii=False, sort_keys=True) + "\n"
        ).encode("utf-8")
        with _WRITE_LOCK:
            _append_private_line(self.path, encoded)
        return decision

    def ingest_results(
        self,
        results: Iterable[ExecutionResult],
        *,
        workspace_id: str,
        automation_id: str,
        effects: Mapping[str, Effect | str] | None = None,
    ) -> list[RecoveryDecision]:
        """Convert normalized router results into lifecycle decisions."""
        decisions: list[RecoveryDecision] = []
        effect_map = effects or {}
        for result in results:
            observation = ExecutionObservation(
                workspace_id=workspace_id,
                automation_id=automation_id,
                build_id=result.build_id,
                step_id=result.step_id,
                provider=result.provider,
                status=result.status,
                effect=effect_map.get(result.step_id, Effect.WRITE),
                error_category=result.error_category,
            )
            decisions.append(self.observe(observation))
        return decisions
