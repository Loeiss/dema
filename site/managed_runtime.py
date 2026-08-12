"""Durable worker for provider-neutral managed automation graphs."""
from __future__ import annotations

import threading
import time
from typing import Any, Mapping

from eval.managed_executor import ExecutionMode, ManagedGraphExecutor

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


class ManagedRuntimeWorker:
    """Single-process pilot worker with durable leases and crash recovery."""

    def __init__(self, store: AutomationStore, providers: Mapping[str, Any], *,
                 poll_seconds: float = 2.0, lease_seconds: int = 300):
        if not 0.2 <= float(poll_seconds) <= 60:
            raise ValueError("poll_seconds invalide")
        self.store = store
        self.providers = dict(providers)
        self.poll_seconds = float(poll_seconds)
        self.lease_seconds = int(lease_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def run_once(self) -> bool:
        """Claim and settle at most one due graph."""
        claimed = self.store.claim_due_graph(lease_seconds=self.lease_seconds)
        if claimed is None:
            return False
        executor = ManagedGraphExecutor(
            self.providers, workspace_id=claimed["workspace_id"],
            automation_id=claimed["graph_id"], mode=ExecutionMode.PRODUCTION,
            ledger=StoreIdempotencyLedger(self.store),
        )
        try:
            outcome = executor.execute(claimed["automation"])
            state = "succeeded" if outcome.status == "succeeded" else "failed"
            result = outcome.to_dict()
        except Exception:  # noqa: BLE001 - never persist provider exception strings
            state, result = "failed", {"status": "failed", "steps": [{
                "step_id": "worker", "status": "failed",
                "error_category": "worker_error", "output_type": None,
            }]}
        self.store.finish_graph_run(
            claimed["workspace_id"], claimed["graph_id"], claimed["run_id"],
            state=state, result=result,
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
