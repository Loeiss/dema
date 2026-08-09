"""Evidence-based routing for workflow repair attempts.

This module deliberately does *not* modify workflows.  It separates an engine
defect from a missing customer resource or an external dependency, then uses
only outcome-linked repair history to recommend the next kind of action.  The
calling engine still validates every mutation against n8n before delivery.
"""
from __future__ import annotations

from collections import defaultdict
import json
import pathlib
import sys
from typing import Any


HERE = pathlib.Path(__file__).parent
ROOT = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
from data_paths import telemetry_path  # noqa: E402
_HISTORY_CACHE: tuple[tuple[str, int, str, int], list[dict[str, Any]]] | None = None


CLIENT_MARKERS = (
    "credential", "oauth", "authentication", "not connected", "needs account",
    "account to connect", "channel_not_found", "channel not found", "access token",
    "unauthorized", "forbidden", "401", "403", "could not get sheet",
    "resource you are requesting", "database could not be found",
)
EXTERNAL_MARKERS = (
    "rate limit", "too many requests", "429", "timeout", "timed out", "etimedout",
    "econnreset", "certificate", "ssl", "dns", "enotfound", "robots", "anti-bot",
    "service unavailable", "bad gateway", "gateway timeout", " 502", " 503", " 504",
)
ENGINE_MARKERS = (
    "invalid expression", "invalid configuration", "parameter", "required", "schema",
    "undefined", "empty", "cannot read", "is not defined", "syntax", "crash",
    "not a function", "doesn't return items", "must be connected", "typeversion",
)


def _issue_text(issue: dict[str, Any] | str) -> str:
    """Return the normalised text that can be classified deterministically."""
    if isinstance(issue, str):
        return issue.lower()
    return " ".join(str(issue.get(key) or "") for key in (
        "category", "status", "msg", "message", "error", "node", "type",
    )).lower()


def classify_issue(issue: dict[str, Any] | str) -> str:
    """Classify an observed issue without claiming that it is repairable.

    ``client_resource`` means that Fluxo should request/reconcile an account or
    a named client resource.  ``external_dependency`` means retry/defer or a
    safe boundary, not an LLM regeneration.  Ambiguous failures remain engine
    failures so they cannot be silently passed to the customer.
    """
    text = _issue_text(issue)
    if any(marker in text for marker in CLIENT_MARKERS):
        return "client_resource"
    if any(marker in text for marker in EXTERNAL_MARKERS):
        return "external_dependency"
    if any(marker in text for marker in ENGINE_MARKERS):
        return "engine"
    return "unknown"


def repair_class_stats(repair_rows: list[dict[str, Any]],
                       outcome_rows: list[dict[str, Any]],
                       *, min_builds: int = 3,
                       min_ready_rate: float = 0.8) -> list[dict[str, Any]]:
    """Measure repair classes by final build, never by raw mutation count.

    Several repairs may happen during one build.  Counting all of them as
    independent successes would be classic feedback-loop overfitting, so each
    build is counted once for each class it exercised.
    """
    outcomes = {
        str(row["build_id"]): row for row in outcome_rows if row.get("build_id")
    }
    by_class: dict[str, dict[str, Any]] = defaultdict(lambda: {
        "pairs": 0, "build_ids": set(), "unlinked_build_ids": set(),
    })
    for row in repair_rows:
        cls = str(row.get("cls") or "unknown")
        build_id = str(row.get("build_id") or "")
        entry = by_class[cls]
        entry["pairs"] += 1
        if build_id and build_id in outcomes:
            entry["build_ids"].add(build_id)
        elif build_id:
            entry["unlinked_build_ids"].add(build_id)

    report: list[dict[str, Any]] = []
    for cls, entry in by_class.items():
        build_ids = entry["build_ids"]
        linked = [outcomes[build_id] for build_id in build_ids]
        ready = sum(row.get("deliverable") is True for row in linked)
        red = sum(int(row.get("red_nodes") or 0) > 0 for row in linked)
        builds = len(linked)
        ready_rate = ready / builds if builds else 0.0
        report.append({
            "cls": cls,
            "pairs": entry["pairs"],
            "outcome_linked_builds": builds,
            "unlinked_builds": len(entry["unlinked_build_ids"]),
            "ready_builds": ready,
            "red_builds": red,
            "ready_rate": round(ready_rate, 4),
            "validated": builds >= min_builds and ready_rate >= min_ready_rate and red == 0,
        })
    return sorted(report, key=lambda row: (-row["outcome_linked_builds"], row["cls"]))


def _load_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    """Read valid append-only rows without letting a partial final line fail a build."""
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def history_class_stats(data_dir: str | pathlib.Path | None = None) -> list[dict[str, Any]]:
    """Return cached outcome-linked history for runtime routing.

    The cache is invalidated by file modification time, so a completed build
    becomes usable for later builds without adding a database or a model call.
    """
    global _HISTORY_CACHE
    pairs = telemetry_path("repair_pairs.jsonl", data_dir)
    outcomes = telemetry_path("repair_outcomes.jsonl", data_dir)
    stamp = (
        str(pairs), pairs.stat().st_mtime_ns if pairs.exists() else 0,
        str(outcomes), outcomes.stat().st_mtime_ns if outcomes.exists() else 0,
    )
    if _HISTORY_CACHE is None or _HISTORY_CACHE[0] != stamp:
        _HISTORY_CACHE = (stamp, repair_class_stats(_load_jsonl(pairs), _load_jsonl(outcomes)))
    return _HISTORY_CACHE[1]


def route_repair(issue: dict[str, Any] | str, repair_class: str | None,
                 class_stats: list[dict[str, Any]]) -> dict[str, str]:
    """Recommend a safe next action for one issue.

    A validated repair class may be tried deterministically, but it is still
    followed by the normal full execution gate.  Classes with insufficient
    evidence deliberately fall back to deterministic checks then a targeted
    LLM repair rather than pretending that prior labels solved the problem.
    """
    category = classify_issue(issue)
    if category == "client_resource":
        action = "request_or_reconcile_client_resource"
    elif category == "external_dependency":
        action = "retry_or_mark_external_boundary"
    else:
        known = next((row for row in class_stats if row["cls"] == repair_class), None)
        action = ("apply_validated_deterministic_repair"
                  if known and known.get("validated")
                  else "deterministic_checks_then_targeted_llm")
    return {
        "category": category,
        "action": action,
        "repair_class": str(repair_class or "unknown"),
    }
