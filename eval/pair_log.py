"""Capture outcome-linked repair events for the closed-loop engine.

A before/after pair without the final build verdict cannot prove that a repair helped.
New events therefore carry a globally unique ``build_id`` and are joined to one final
outcome in ``repair_outcomes.jsonl``. Unscoped calls are intentionally ignored: this
prevents unit tests and ad-hoc mutations from polluting the learning dataset.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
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


def _known_node_types() -> frozenset[str]:
    """Load the local n8n catalogue used to validate structural telemetry."""
    try:
        payload = json.loads((pathlib.Path(__file__).parent / "schemas.json").read_text())
        return frozenset(str(key) for key in payload if isinstance(key, str))
    except (OSError, ValueError, TypeError):
        return frozenset()


_KNOWN_NODE_TYPES = _known_node_types()


def _structural_model_label(value: Any) -> str:
    """Collapse a model label to a non-customer provider family."""
    text = str(value or "").lower()
    families = (
        ("openai", ("openai", "gpt-", "o3", "o4")),
        ("anthropic", ("anthropic", "claude", "sonnet", "opus", "haiku")),
        ("google", ("google", "gemini")),
        ("deepseek", ("deepseek",)),
        ("moonshot", ("moonshot", "kimi")),
        ("zhipu", ("zhipu", "glm")),
        ("muse", ("muse",)),
        ("qwen", ("qwen",)),
        ("meta", ("meta", "llama")),
    )
    return next((family for family, markers in families
                 if any(marker in text for marker in markers)), "unknown")


def _structural_policy_label(value: Any) -> str:
    """Keep only controlled routing policy identifiers in shared telemetry."""
    text = str(value or "").strip().lower()
    allowed = {
        "current", "cheap", "quality", "balanced", "baseline",
        "adaptive", "adaptive_v2", "legacy", "unknown",
    }
    return text if text in allowed else "unknown"


def begin_build(build_id: str, kind: str = "build", **metadata: Any) -> None:
    """Start a repair trace in the current worker thread."""
    privacy_mode = str(metadata.pop("privacy_mode", "full") or "full")
    if privacy_mode == "structural":
        metadata = {
            "model": _structural_model_label(metadata.get("model")),
            "policy": _structural_policy_label(metadata.get("policy")),
        }
    _LOCAL.trace = {
        "build_id": str(build_id),
        "kind": str(kind),
        "privacy_mode": privacy_mode if privacy_mode in ("full", "structural") else "structural",
        "metadata": {k: v for k, v in metadata.items() if v is not None},
        "repairs": 0,
        "finalized": False,
    }


def current_build_id() -> str | None:
    """Return the active build id, if the caller is inside a traced job."""
    trace = getattr(_LOCAL, "trace", None)
    return str(trace["build_id"]) if trace else None


def _append(path: pathlib.Path, row: dict[str, Any]) -> None:
    """Append private telemetry without following a pre-created symlink."""
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
    flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0)
    with _WRITE_LOCK:
        descriptor = os.open(path, flags, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            view = memoryview(encoded)
            while view:
                written = os.write(descriptor, view)
                if written <= 0:  # pragma: no cover - defensive OS boundary
                    raise OSError("repair telemetry write failed")
                view = view[written:]
        finally:
            os.close(descriptor)


def _structural_snapshot(workflow: dict) -> dict[str, Any]:
    """Return a non-reversible workflow shape without customer-owned values."""
    type_counts: dict[str, int] = {}
    for node in workflow.get("nodes") or []:
        node_type = str(node.get("type") or "unknown")
        if node_type not in _KNOWN_NODE_TYPES:
            node_type = "unknown"
        else:
            node_type = node_type.lower()
        type_counts[node_type] = type_counts.get(node_type, 0) + 1
    edges = 0
    for connection in (workflow.get("connections") or {}).values():
        if not isinstance(connection, dict):
            continue
        for branch in connection.get("main") or []:
            edges += len(branch or [])
    return {
        "node_count": sum(type_counts.values()),
        "edge_count": edges,
        "node_types": dict(sorted(type_counts.items())),
    }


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
        row: dict[str, Any] = {
            "ts": int(time.time()),
            "build_id": trace["build_id"],
            "repair_id": f"{trace['build_id']}:{trace['repairs']:04d}",
            "kind": trace["kind"],
            "cls": cls,
        }
        if trace.get("privacy_mode") == "structural":
            row["cls"] = (str(cls).lower() if re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(cls))
                          else "unknown")
            row["before_structure"] = _structural_snapshot(before)
            row["after_structure"] = _structural_snapshot(after)
            if isinstance(issue, dict) and issue.get("status"):
                status = str(issue.get("status") or "unknown").lower()
                row["issue_status"] = (status if re.fullmatch(r"[a-z0-9_-]{1,64}", status)
                                       else "unknown")
        else:
            row["before"] = before
            row["after"] = after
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
        model_value = model if model is not None else metadata.get("model")
        policy_value = policy if policy is not None else metadata.get("policy")
        if trace.get("privacy_mode") == "structural":
            model_value = _structural_model_label(model_value)
            policy_value = _structural_policy_label(policy_value)
        row = {
            **metadata,
            "ts": int(time.time()),
            "build_id": str(build_id),
            "kind": trace["kind"],
            "final_outcome": str(final_outcome),
            "deliverable": bool(deliverable),
            "red_nodes": max(0, int(red_nodes or 0)),
            "repair_count": int(trace.get("repairs") or 0),
            "model": model_value,
            "policy": policy_value,
            # Customer traces never persist raw error text: provider responses can
            # echo emails, URLs, record IDs or prompt fragments.
            "error": (None if trace.get("privacy_mode") == "structural"
                      else str(error or "")[:240] or None),
        }
        _append(OUTCOMES, row)
        trace["finalized"] = True
        _LOCAL.trace = None
        return True
    except Exception:  # noqa: BLE001
        return False
