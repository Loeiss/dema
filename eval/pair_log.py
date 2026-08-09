"""Capture outcome-linked repair events for the closed-loop engine.

A before/after pair without the final build verdict cannot prove that a repair helped.
New events therefore carry a globally unique ``build_id`` and are joined to one final
outcome in ``repair_outcomes.jsonl``. Unscoped calls are intentionally ignored: this
prevents unit tests and ad-hoc mutations from polluting the learning dataset.
"""
from __future__ import annotations

import json
import pathlib
import threading
import time
from typing import Any

from data_paths import telemetry_path


# Kept as module attributes so focused tests and one-off forensic replays can
# override them.  In normal operation both resolve from the same FLUXO_DATA_DIR.
STORE = telemetry_path("repair_pairs.jsonl")
OUTCOMES = telemetry_path("repair_outcomes.jsonl")
_LOCAL = threading.local()
_WRITE_LOCK = threading.Lock()


def begin_build(build_id: str, kind: str = "build", **metadata: Any) -> None:
    """Start a repair trace in the current worker thread."""
    _LOCAL.trace = {
        "build_id": str(build_id),
        "kind": str(kind),
        "metadata": {k: v for k, v in metadata.items() if v is not None},
        "repairs": 0,
        "finalized": False,
    }


def current_build_id() -> str | None:
    """Return the active build id, if the caller is inside a traced job."""
    trace = getattr(_LOCAL, "trace", None)
    return str(trace["build_id"]) if trace else None


def _append(path: pathlib.Path, row: dict[str, Any]) -> None:
    path.parent.mkdir(exist_ok=True)
    with _WRITE_LOCK, open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def record(before: dict, after: dict, cls: str, *, issue: dict | str | None = None,
           node: str | None = None) -> bool:
    """Record one effective mutation inside the active build trace.

    ``issue`` and ``node`` are optional backwards-compatible context.  They let
    the reporting loop measure a repair class against the concrete failure that
    prompted it, without recording customer data outside the existing workflow
    snapshots.
    """
    try:
        trace = getattr(_LOCAL, "trace", None)
        if before == after or not trace or trace.get("finalized"):
            return False
        trace["repairs"] += 1
        row = {
            "ts": int(time.time()),
            "build_id": trace["build_id"],
            "repair_id": f"{trace['build_id']}:{trace['repairs']:04d}",
            "kind": trace["kind"],
            "cls": cls,
            "before": before,
            "after": after,
        }
        if node:
            row["node"] = str(node)[:160]
        if issue:
            if isinstance(issue, dict):
                row["issue"] = {
                    key: str(issue.get(key) or "")[:240]
                    for key in ("status", "msg", "message", "error")
                    if issue.get(key)
                }
            else:
                row["issue"] = {"message": str(issue)[:240]}
        _append(STORE, row)
        return True
    except Exception:  # noqa: BLE001
        return False


def record_outcome(build_id: str, final_outcome: str, *, deliverable: bool,
                   red_nodes: int = 0, model: str | None = None,
                   policy: str | None = None, error: str | None = None) -> bool:
    """Close the active trace with the build's final, deterministic verdict."""
    try:
        trace = getattr(_LOCAL, "trace", None)
        if not trace or trace.get("build_id") != str(build_id) \
                or trace.get("finalized"):
            return False
        metadata = trace.get("metadata", {})
        row = {
            **metadata,
            "ts": int(time.time()),
            "build_id": str(build_id),
            "kind": trace["kind"],
            "final_outcome": str(final_outcome),
            "deliverable": bool(deliverable),
            "red_nodes": max(0, int(red_nodes or 0)),
            "repair_count": int(trace.get("repairs") or 0),
            "model": model if model is not None else metadata.get("model"),
            "policy": policy if policy is not None else metadata.get("policy"),
            "error": str(error or "")[:240] or None,
        }
        _append(OUTCOMES, row)
        trace["finalized"] = True
        _LOCAL.trace = None
        return True
    except Exception:  # noqa: BLE001
        return False
