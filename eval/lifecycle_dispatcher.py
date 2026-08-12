"""Apply lifecycle decisions without mixing policy and side effects.

The monitor decides; this dispatcher turns that decision into one bounded,
idempotent command.  It never repeats a write directly and never invents a
repair. Engine defects enter a durable repair queue, client resource failures
pause the automation, and only proven-safe external failures are rescheduled.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Mapping

try:
    from .lifecycle import RecoveryAction, RecoveryDecision
except ImportError:  # pragma: no cover
    from lifecycle import RecoveryAction, RecoveryDecision


@dataclass(frozen=True)
class DispatchResult:
    """Secret-free outcome of one recovery command."""

    applied: bool
    action: str
    category: str | None = None
    delay_seconds: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "applied": self.applied,
            "action": self.action,
            "category": self.category,
            "delay_seconds": self.delay_seconds,
        }


class LifecycleDispatcher:
    """Execute only explicit, injected recovery capabilities."""

    def __init__(
        self,
        *,
        retry: Callable[[int], None] | None = None,
        pause: Callable[[str], None] | None = None,
        enqueue_repair: Callable[[str | None], None] | None = None,
        alert: Callable[[str], None] | None = None,
    ):
        self._retry = retry
        self._pause = pause
        self._enqueue_repair = enqueue_repair
        self._alert = alert

    def dispatch(self, decision: RecoveryDecision) -> DispatchResult:
        """Apply one normalized decision, failing closed when capability is absent."""
        action = decision.action
        if action is RecoveryAction.NONE:
            return DispatchResult(False, action.value)
        if action is RecoveryAction.RETRY_WITH_BACKOFF:
            if not decision.retry_allowed or decision.delay_seconds is None or self._retry is None:
                return DispatchResult(False, action.value, "retry_gate_closed")
            self._retry(int(decision.delay_seconds))
            return DispatchResult(True, action.value, delay_seconds=int(decision.delay_seconds))
        if action is RecoveryAction.REQUEST_CLIENT_RESOURCE:
            if self._pause is None:
                return DispatchResult(False, action.value, "pause_unavailable")
            self._pause("client_resource_required")
            return DispatchResult(True, action.value, "client_resource_required")
        if action is RecoveryAction.REPAIR:
            if self._enqueue_repair is None:
                return DispatchResult(False, action.value, "repair_queue_unavailable")
            self._enqueue_repair(decision.repair_class)
            return DispatchResult(True, action.value, "repair_queued")
        if action in {RecoveryAction.DEFER_EXTERNAL, RecoveryAction.INVESTIGATE}:
            if self._alert is None:
                return DispatchResult(False, action.value, "alert_unavailable")
            category = (
                "external_dependency_deferred"
                if action is RecoveryAction.DEFER_EXTERNAL else "investigation_required"
            )
            self._alert(category)
            return DispatchResult(True, action.value, category)
        return DispatchResult(False, str(action), "unsupported_recovery")


def recovery_summary(results: Mapping[str, DispatchResult]) -> dict[str, object]:
    """Return aggregate metadata only; step IDs remain internal."""
    rows = tuple(results.values())
    return {
        "total": len(rows),
        "applied": sum(1 for row in rows if row.applied),
        "retry_scheduled": any(row.action == "retry_with_backoff" and row.applied for row in rows),
        "repair_queued": any(row.category == "repair_queued" for row in rows),
        "client_action_required": any(row.category == "client_resource_required" for row in rows),
    }
