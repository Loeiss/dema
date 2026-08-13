"""Privacy-safe temporal intent for durable managed automations.

Rolling dates must be represented by ``$time`` references and resolved at run
time. Fixed years are accepted only when the customer explicitly mentioned
them; the raw request is never persisted in the automation graph.
"""
from __future__ import annotations

from datetime import datetime, timezone
import re
from typing import Any, Mapping


class TemporalPolicyError(ValueError):
    """Raised when a generated plan freezes an unrequested calendar value."""


_YEAR = re.compile(r"(?<!\d)(?:19|20|21)\d{2}(?!\d)")
_TIME_OPS = {
    "current_year", "today", "now_iso", "start_of_year", "start_of_month",
    "days_ago",
}


def build_temporal_policy(request: str) -> dict[str, Any]:
    """Return a persistable policy containing no raw customer text."""
    years = sorted({int(value) for value in _YEAR.findall(str(request or ""))})
    return {
        "version": "1.0",
        "mode": "runtime_rolling_explicit_fixed",
        "allowed_fixed_years": years,
    }


def _policy_years(policy: Mapping[str, Any]) -> frozenset[int]:
    if (not isinstance(policy, Mapping) or policy.get("version") != "1.0"
            or policy.get("mode") != "runtime_rolling_explicit_fixed"):
        raise TemporalPolicyError("politique temporelle invalide")
    values = policy.get("allowed_fixed_years")
    if not isinstance(values, (list, tuple)) or len(values) > 20:
        raise TemporalPolicyError("politique temporelle invalide")
    result = set()
    for value in values:
        if (not isinstance(value, int) or isinstance(value, bool)
                or not 1900 <= value <= 2199):
            raise TemporalPolicyError("politique temporelle invalide")
        result.add(value)
    return frozenset(result)


def _validate_time_reference(value: Any) -> None:
    if not isinstance(value, Mapping) or set(value) - {"op", "timezone", "days"}:
        raise TemporalPolicyError("référence temporelle invalide")
    operation = str(value.get("op") or "")
    if operation not in _TIME_OPS:
        raise TemporalPolicyError("référence temporelle invalide")
    zone = value.get("timezone", "UTC")
    if not isinstance(zone, str) or not 1 <= len(zone) <= 64:
        raise TemporalPolicyError("référence temporelle invalide")
    if operation == "days_ago":
        days = value.get("days")
        if (not isinstance(days, int) or isinstance(days, bool)
                or not 0 <= days <= 3_650):
            raise TemporalPolicyError("référence temporelle invalide")
    elif "days" in value:
        raise TemporalPolicyError("référence temporelle invalide")


def validate_temporal_values(value: Any, policy: Mapping[str, Any]) -> None:
    """Reject unrequested fixed years while accepting closed ``$time`` values."""
    allowed = _policy_years(policy)

    def visit(current: Any) -> None:
        if isinstance(current, Mapping):
            if "$time" in current:
                if set(current) != {"$time"}:
                    raise TemporalPolicyError("référence temporelle ambiguë")
                _validate_time_reference(current["$time"])
                return
            for key, child in current.items():
                # Model-authored presentation labels and input keys can freeze a
                # year just as easily as values (for example ``CA 2025``).
                visit(str(key))
                visit(child)
            return
        if isinstance(current, (list, tuple)):
            for child in current:
                visit(child)
            return
        if isinstance(current, str):
            frozen = {int(year) for year in _YEAR.findall(current)}
            if frozen - allowed:
                raise TemporalPolicyError("année fixe non demandée")

    visit(value)


def current_policy_reference_year(now: datetime | None = None) -> int:
    """Expose the UTC reference year for diagnostics without persisting a date."""
    instant = now or datetime.now(timezone.utc)
    return instant.year
