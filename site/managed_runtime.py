"""Durable worker for provider-neutral managed automation graphs."""
from __future__ import annotations

import threading
import time
from typing import Any, Mapping

from eval.managed_executor import (ExecutionMode, ManagedExecutionError,
                                   ManagedGraphExecutor)
from eval.execution_router import ExecutionStatus
from eval.lifecycle import (ExecutionObservation, LifecycleMonitor, RecoveryAction,
                            plan_recovery)
from eval.lifecycle_dispatcher import LifecycleDispatcher, recovery_summary
from eval.pair_log import (begin_build, discard_build, record,
                           record_detached_outcome, record_outcome)

try:
    from .automation_store import AutomationStore
except ImportError:  # pragma: no cover
    from automation_store import AutomationStore


class StoreIdempotencyLedger:
    """Adapt the encrypted automation store's fail-closed outbox."""

    def __init__(self, store: AutomationStore):
        self.store = store

    def prepare(self, automation_id: str, key: str) -> str | None:
        return self.store.prepare_graph_effect(automation_id, key)

    def settle(self, automation_id: str, reservation: str, *, succeeded: bool) -> None:
        self.store.settle_graph_effect(automation_id, reservation, succeeded=succeeded)

    def status(self, automation_id: str, key: str) -> str | None:
        return self.store.graph_effect_status(automation_id, key)


class StoreMeteredProvider:
    """Reserve one durable tenant action before every external execution."""

    def __init__(self, store: AutomationStore, provider: Any):
        self.store, self.provider = store, provider

    def __getattr__(self, name: str) -> Any:
        return getattr(self.provider, name)

    def _reserve(self, workspace_id: str) -> None:
        try:
            self.store.reserve_provider_action(workspace_id)
        except Exception as exc:  # noqa: BLE001 - quota internals remain private
            raise ManagedExecutionError("provider_budget_exhausted") from exc

    def execute_action(self, workspace_id: str, component_key: str,
                       component_version: str, account_ref: str | None,
                       inputs: Mapping[str, Any]) -> Any:
        self._reserve(workspace_id)
        return self.provider.execute_action(
            workspace_id, component_key, component_version, account_ref, inputs,
        )

    def execute_code(self, workspace_id: str, runtime: str, runtime_version: str,
                     source: str, inputs: Mapping[str, Any]) -> Any:
        self._reserve(workspace_id)
        return self.provider.execute_code(
            workspace_id, runtime, runtime_version, source, inputs,
        )


class ManagedRuntimeWorker:
    """Single-process pilot worker with durable leases and crash recovery."""

    def __init__(self, store: AutomationStore, providers: Mapping[str, Any], *,
                 poll_seconds: float = 2.0, lease_seconds: int = 300,
                 projection_sink: Any = None, recovery_window_seconds: int = 900):
        if not 0.2 <= float(poll_seconds) <= 60:
            raise ValueError("poll_seconds invalide")
        self.store = store
        self.providers = dict(providers)
        self.poll_seconds = float(poll_seconds)
        self.lease_seconds = int(lease_seconds)
        if not 10 <= int(recovery_window_seconds) <= 3600:
            raise ValueError("fenêtre de reprise invalide")
        self.recovery_window_seconds = int(recovery_window_seconds)
        if projection_sink is not None and not callable(projection_sink):
            raise ValueError("projection_sink invalide")
        self.projection_sink = projection_sink
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> bool:
        """Claim and settle at most one due graph."""
        claimed = self.store.claim_graph_event(lease_seconds=self.lease_seconds)
        is_event = claimed is not None
        if claimed is None:
            claimed = self.store.claim_due_graph(lease_seconds=self.lease_seconds)
        if claimed is None:
            return False
        metered_providers = {
            name: StoreMeteredProvider(self.store, provider)
            for name, provider in self.providers.items()
        }
        executor = ManagedGraphExecutor(
            metered_providers, workspace_id=claimed["workspace_id"],
            automation_id=claimed["graph_id"], mode=ExecutionMode.PRODUCTION,
            ledger=StoreIdempotencyLedger(self.store),
            output_sink=(
                lambda step_id, output: self.projection_sink(
                    claimed["workspace_id"], claimed["graph_id"], step_id, output,
                )
                if self.projection_sink is not None else None
            ),
        )
        automation = claimed["automation"]
        effects = {step.step_id: step.effect for step in automation.steps}
        idempotency = {step.step_id: step.idempotency_key for step in automation.steps}
        durable_retry_delays: list[int] = []
        try:
            outcome = executor.execute(
                automation, trigger_payload=claimed.get("trigger_payload"),
            )
            # One same-run retry at most.  Successful/ambiguous writes are
            # protected by the durable outbox, so replay never resends them.
            retry_delays: list[int] = []
            for row in outcome.steps:
                if row.status != "failed":
                    continue
                if row.error_category == "provider_budget_exhausted":
                    self.store.set_graph_state(
                        claimed["workspace_id"], claimed["graph_id"], "paused",
                    )
                    continue
                decision = plan_recovery(ExecutionObservation(
                    workspace_id=claimed["workspace_id"],
                    automation_id=claimed["graph_id"], build_id=outcome.build_id,
                    step_id=row.step_id, provider="managed_runtime",
                    status=ExecutionStatus.FAILED, effect=effects[row.step_id],
                    error_category=row.error_category, attempt=1, max_attempts=2,
                    idempotency_key=idempotency[row.step_id],
                ))
                if decision.action is RecoveryAction.RETRY_WITH_BACKOFF \
                        and decision.retry_allowed and decision.delay_seconds is not None:
                    retry_delays.append(int(decision.delay_seconds))
            if retry_delays and claimed.get("resumed") is not True:
                self._stop.wait(min(max(retry_delays), 30))
                if not self._stop.is_set():
                    outcome = executor.execute(
                        automation, trigger_payload=claimed.get("trigger_payload"),
                    )

            dispatches = {}
            monitor = LifecycleMonitor()
            for row in outcome.steps:
                if row.status != "failed":
                    continue
                observation = ExecutionObservation(
                    workspace_id=claimed["workspace_id"],
                    automation_id=claimed["graph_id"], build_id=outcome.build_id,
                    step_id=row.step_id, provider="managed_runtime",
                    status=ExecutionStatus.FAILED, effect=effects[row.step_id],
                    error_category=row.error_category, attempt=2, max_attempts=2,
                    repair_class=row.error_category,
                    idempotency_key=idempotency[row.step_id],
                )
                decision = monitor.observe(observation)
                # The same-run retry above consumed attempt 1. If the external
                # dependency is still unavailable, keep the graph active and
                # persist a near-term retry instead of waiting for its normal
                # hourly/daily schedule. Writes remain fail-closed unless their
                # delivery contract and outbox prove replay safety.
                durable_decision = plan_recovery(ExecutionObservation(
                    workspace_id=claimed["workspace_id"],
                    automation_id=claimed["graph_id"], build_id=outcome.build_id,
                    step_id=row.step_id, provider="managed_runtime",
                    status=ExecutionStatus.FAILED, effect=effects[row.step_id],
                    error_category=row.error_category, attempt=2, max_attempts=3,
                    idempotency_key=idempotency[row.step_id],
                ))
                if (durable_decision.action is RecoveryAction.RETRY_WITH_BACKOFF
                        and durable_decision.retry_allowed
                        and durable_decision.delay_seconds is not None
                        and int(claimed.get("claimed_at") or 0)
                        - int(claimed.get("run_started_at") or 0)
                        < self.recovery_window_seconds):
                    elapsed = max(
                        0, int(claimed.get("claimed_at") or 0)
                        - int(claimed.get("run_started_at") or 0),
                    )
                    delay = 10 if elapsed < 30 else 30 if elapsed < 120 \
                        else 60 if elapsed < 300 else 300
                    durable_retry_delays.append(max(
                        int(durable_decision.delay_seconds), delay,
                    ))
                dispatcher = LifecycleDispatcher(
                    pause=lambda _reason: self.store.set_graph_state(
                        claimed["workspace_id"], claimed["graph_id"], "paused",
                    ),
                    enqueue_repair=lambda repair_class, step_id=row.step_id,
                            error_category=row.error_category: self.store.enqueue_graph_repair(
                        claimed["workspace_id"], claimed["graph_id"],
                        claimed["run_id"], repair_class, step_id=step_id,
                        error_category=error_category,
                    ),
                    # Alerts are emitted through lifecycle telemetry for now;
                    # provider-specific notification is a separate adapter.
                    alert=lambda _category: None,
                )
                dispatches[row.step_id] = dispatcher.dispatch(decision)
            state = "succeeded" if outcome.status == "succeeded" else "failed"
            result = outcome.to_dict()
            result["recovery"] = recovery_summary(dispatches)
            if durable_retry_delays:
                result["recovery"]["retry_scheduled"] = True
        except Exception:  # noqa: BLE001 - never persist provider exception strings
            state, result = "failed", {"status": "failed", "steps": [{
                "step_id": "worker", "status": "failed",
                "error_category": "worker_error", "output_type": None,
            }]}
        if is_event:
            verification = self.store.finish_graph_event(
                claimed["workspace_id"], claimed["graph_id"], claimed["event_id"],
                claimed["run_id"], state=state, result=result,
                retry_delay_seconds=(
                    min(durable_retry_delays) if state == "failed" and durable_retry_delays
                    else None
                ),
            )
        else:
            verification = self.store.finish_graph_run(
                claimed["workspace_id"], claimed["graph_id"], claimed["run_id"],
                state=state, result=result,
                retry_delay_seconds=(
                    min(durable_retry_delays) if state == "failed" and durable_retry_delays
                    else None
                ),
            )
        if verification is not None:
            record_detached_outcome(
                verification["repair_id"],
                "ready" if verification["state"] == "succeeded" else "failed",
                deliverable=verification["state"] == "succeeded",
            )
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.poll_seconds)

    def start(self) -> None:
        """Start one daemon worker; repeated calls are idempotent."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="fluxo-managed-runtime", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop polling without interrupting an in-flight provider request."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, float(timeout)))


class ManagedRepairWorker:
    """Durably consume engine-repair jobs through injected fail-closed capabilities."""

    def __init__(self, store: AutomationStore, repairer: Any, validator: Any, *,
                 poll_seconds: float = 5.0, lease_seconds: int = 300):
        if not callable(repairer) or not callable(validator):
            raise ValueError("capacités de réparation absentes")
        self.store, self.repairer, self.validator = store, repairer, validator
        self.poll_seconds, self.lease_seconds = float(poll_seconds), int(lease_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> bool:
        """Repair one queued graph, publishing only an independently valid IR."""
        claimed = self.store.claim_graph_repair(lease_seconds=self.lease_seconds)
        if claimed is None:
            return False
        trace_id = claimed["repair_id"]
        begin_build(
            trace_id, kind="managed_repair", privacy_mode="structural",
            model="deterministic", policy="managed",
        )
        try:
            repaired = self.repairer(claimed["automation"], {
                "repair_class": claimed["repair_class"],
                "step_id": claimed.get("step_id"),
                "error_category": claimed.get("error_category"),
            })
            if (
                repaired is None
                or repaired.to_dict() == claimed["automation"].to_dict()
                or self.validator(claimed["workspace_id"], repaired) is not True
            ):
                raise ValueError("réparation non certifiée")
            self.store.finish_graph_repair(
                claimed["repair_id"], resolved=True, automation=repaired,
            )
            record(
                claimed["automation"].to_dict(), repaired.to_dict(),
                claimed["repair_class"],
                issue={"status": claimed.get("error_category") or "unknown"},
            )
            # Sandbox proves that the candidate is safe to publish.  The final
            # outcome is deliberately deferred to the first production run.
            discard_build(trace_id)
        except Exception:  # noqa: BLE001 - repair details remain private
            self.store.finish_graph_repair(claimed["repair_id"], resolved=False)
            record_outcome(trace_id, "failed", deliverable=False)
        return True

    def _loop(self) -> None:
        while not self._stop.is_set():
            if not self.run_once():
                self._stop.wait(self.poll_seconds)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="fluxo-managed-repair", daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, float(timeout)))
