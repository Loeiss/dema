#!/usr/bin/env python3
"""Read-only dev/holdout gate for paid Fluxo campaigns.

It never invokes a provider.  It decides whether a frozen build has earned one
holdout pass based on the dev results already produced by ``campaign.py``.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
from typing import Any

HERE = pathlib.Path(__file__).parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from improvement_pipeline import latest_by_id, load_jsonl


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Summarize final case results, preserving difficulty strata."""
    final = latest_by_id(rows)
    by_complexity: dict[str, dict[str, int]] = {}
    aliases = {"moyen": "medium", "complexe": "complex"}
    for complexity, group in _groups(final, "complexity").items():
        by_complexity[aliases.get(complexity, complexity)] = _count(group)
    return {"cases": len(final), **_count(final), "by_complexity": by_complexity}


def _groups(rows: list[dict[str, Any]], key: str) -> dict[str, list[dict[str, Any]]]:
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        groups.setdefault(str(row.get(key) or "unknown"), []).append(row)
    return groups


def _count(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ready = sum(row.get("client") == "client_pret" for row in rows)
    red = sum(int(row.get("bad") or 0) > 0 for row in rows)
    contracts = [row.get("family_contract") for row in rows
                 if isinstance(row.get("family_contract"), dict)]
    contract_passes = sum(
        bool(contract.get("technical_ok"))
        and bool(contract.get("business_ok"))
        and bool(contract.get("safety_ok"))
        for contract in contracts
    )
    return {
        "client_ready": ready,
        "red": red,
        "client_ready_rate": round(ready / len(rows), 4) if rows else 0.0,
        "family_contracts_observed": len(contracts),
        "family_contracts_passed": contract_passes,
    }


def dev_earns_holdout(summary: dict[str, Any], *, min_cases: int = 30,
                      min_ready_rate: float = 0.96) -> tuple[bool, list[str]]:
    """Return whether dev evidence justifies spending a one-shot holdout pass."""
    reasons: list[str] = []
    if summary["cases"] < min_cases:
        reasons.append(f"{summary['cases']}/{min_cases} cas dev seulement")
    if summary["client_ready_rate"] < min_ready_rate:
        reasons.append(
            f"client-prêt {summary['client_ready_rate']:.0%} < {min_ready_rate:.0%}"
        )
    if summary["red"]:
        reasons.append(f"{summary['red']} cas avec nœud rouge")
    for complexity in ("simple", "medium", "complex"):
        group = summary["by_complexity"].get(complexity)
        if not group:
            reasons.append(f"strate {complexity} absente")
    return not reasons, reasons


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dev-results", required=True, type=pathlib.Path)
    parser.add_argument("--holdout-results", type=pathlib.Path)
    parser.add_argument("--min-cases", type=int, default=30)
    parser.add_argument("--min-ready-rate", type=float, default=0.96)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    dev = summarize(load_jsonl(args.dev_results))
    earned, reasons = dev_earns_holdout(
        dev, min_cases=args.min_cases, min_ready_rate=args.min_ready_rate
    )
    payload: dict[str, Any] = {
        "dev": dev,
        "holdout_earned": earned,
        "reasons": reasons,
    }
    if args.holdout_results:
        payload["holdout"] = summarize(load_jsonl(args.holdout_results))
    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return
    print("HOLDOUT AUTORISÉ" if earned else "HOLDOUT BLOQUÉ")
    print(json.dumps(payload, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
