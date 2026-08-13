#!/usr/bin/env python3
"""Aggregate a private planner campaign into a secret-free connection plan."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import json
import pathlib
from typing import Any, Iterable, Mapping


class ActionCampaignReportError(ValueError):
    """Raised when a planner campaign cannot be summarized safely."""


_EFFECTS = frozenset({"read", "write", "destructive", "unknown"})


def summarize_connection_plan(
    report: Mapping[str, Any], *, connected_apps: Iterable[str] = (),
) -> dict[str, Any]:
    """Return aggregate action demand without prompts, values or account ids."""
    if (not isinstance(report, Mapping) or report.get("schema_version") != 2
            or report.get("execution_authority") != "none_candidate_selection_only"):
        raise ActionCampaignReportError("campagne planner invalide")
    rows = report.get("results")
    summary = report.get("summary")
    if not isinstance(rows, list) or not isinstance(summary, Mapping):
        raise ActionCampaignReportError("campagne planner invalide")
    connected = frozenset(str(app).strip().lower() for app in connected_apps if str(app).strip())
    by_app: dict[str, Counter[str]] = defaultdict(Counter)
    by_action: Counter[tuple[str, str, str]] = Counter()
    for row in rows:
        if not isinstance(row, Mapping):
            raise ActionCampaignReportError("résultat planner invalide")
        selected = row.get("selected_actions") or []
        if not isinstance(selected, list) or len(selected) > 60:
            raise ActionCampaignReportError("sélection planner invalide")
        for action in selected:
            if not isinstance(action, Mapping):
                raise ActionCampaignReportError("action planner invalide")
            app = str(action.get("app") or "").strip().lower()
            slug = str(action.get("action") or "").strip()
            effect = str(action.get("effect") or "").strip().lower()
            if not app or not slug or effect not in _EFFECTS:
                raise ActionCampaignReportError("action planner invalide")
            by_app[app][effect] += 1
            by_action[(app, slug, effect)] += 1
    applications = []
    for app, counts in sorted(
        by_app.items(), key=lambda item: (-sum(item[1].values()), item[0]),
    ):
        applications.append({
            "app": app,
            "selections": sum(counts.values()),
            "read": counts["read"],
            "write": counts["write"],
            "destructive": counts["destructive"],
            "unknown": counts["unknown"],
            "connected": app in connected,
            "needs_oauth": app not in connected,
        })
    top_actions = [{
        "app": app, "action": action, "effect": effect, "selections": count,
    } for (app, action, effect), count in sorted(
        by_action.items(), key=lambda item: (-item[1], item[0]),
    )[:50]]
    cases = int(summary.get("cases") or 0)
    valid = int(summary.get("capabilities_valid") or 0)
    return {
        "schema_version": 1,
        "campaign_role": str(report.get("evaluation_role") or ""),
        "cases": cases,
        "capabilities_valid": valid,
        "capability_valid_rate": round(valid / cases, 4) if cases else 0.0,
        "selected_actions": sum(row["selections"] for row in applications),
        "provider_usd": round(float(summary.get("provider_usd") or 0), 6),
        "applications": applications,
        "top_actions": top_actions,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--connected-apps", default="")
    args = parser.parse_args()
    if args.report.is_symlink() or not args.report.is_file() \
            or args.report.stat().st_mode & 0o077:
        raise SystemExit("rapport privé 0600 requis")
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit("rapport privé invalide") from exc
    result = summarize_connection_plan(
        report,
        connected_apps=(value.strip() for value in args.connected_apps.split(",")),
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
