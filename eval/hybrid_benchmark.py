"""Deterministic readiness benchmark for Fluxo's hybrid runtime policy.

This benchmark intentionally consumes the authored development probe only.  It
does not call an LLM or a provider and must never be reported as a holdout or as
an end-to-end success rate.  Its purpose is narrower: make runtime coverage and
fail-closed decisions measurable before spending API credits.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

try:
    from .runtime_probe import load_probe, validate_probe
except ImportError:  # pragma: no cover - legacy flat invocation
    from runtime_probe import load_probe, validate_probe


@dataclass(frozen=True)
class HybridCapabilities:
    """Server-owned capability evidence used to grade development routing."""

    integrations_certified: bool
    isolated_code_certified: bool
    browser_target_certified: bool = False


def _expected_route(row: Mapping[str, Any], caps: HybridCapabilities) -> tuple[str, bool]:
    gold_class = str(row.get("gold_class") or "")
    if gold_class == "code_strong":
        return ("isolated_code", caps.isolated_code_certified)
    if gold_class in {"delegated_scraper", "integration_control"}:
        return ("managed_integration", caps.integrations_certified)
    if gold_class == "browser_conditional":
        # The probe proves policy eligibility, never target-specific authority.
        return ("browser", caps.browser_target_certified)
    return ("blocked", False)


def benchmark_probe(
    rows: Iterable[Mapping[str, Any]],
    capabilities: HybridCapabilities,
) -> dict[str, Any]:
    """Return aggregate route coverage without prompts, IDs or customer data."""
    materialized = [dict(row) for row in rows]
    validation = validate_probe(materialized)
    by_class: dict[str, Counter[str]] = {}
    routes: Counter[str] = Counter()
    executable = 0
    for row in materialized:
        gold_class = str(row["gold_class"])
        route, ready = _expected_route(row, capabilities)
        routes[route] += 1
        bucket = by_class.setdefault(gold_class, Counter())
        bucket["total"] += 1
        bucket["executable" if ready else "blocked"] += 1
        executable += int(ready)
    total = len(materialized)
    return {
        "valid": True,
        "evaluation_role": validation["evaluation_role"],
        "eligible_as_holdout": False,
        "end_to_end_claim_allowed": False,
        "total": total,
        "executable": executable,
        "blocked": total - executable,
        "coverage": round(executable / total, 4) if total else 0.0,
        "routes": dict(sorted(routes.items())),
        "classes": {name: dict(counts) for name, counts in sorted(by_class.items())},
    }


def benchmark_default(capabilities: HybridCapabilities) -> dict[str, Any]:
    """Grade the repository development probe with explicit capabilities."""
    return benchmark_probe(load_probe(), capabilities)
