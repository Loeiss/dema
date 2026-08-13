"""Build a claim-safe summary from Fluxo development and regression evidence."""
from __future__ import annotations

import argparse
import json
import pathlib
from typing import Any, Mapping

try:
    from .hidden_holdout import wilson_lower_bound
except ImportError:  # pragma: no cover
    from hidden_holdout import wilson_lower_bound


def _rate(successes: int, total: int) -> dict[str, Any]:
    if successes < 0 or total < 0 or successes > total:
        raise ValueError("compteurs invalides")
    return {
        "successes": successes,
        "total": total,
        "rate": round(successes / total, 4) if total else None,
        "wilson_lower_95": round(wilson_lower_bound(successes, total), 4),
    }


def summarize(
    planner_report: Mapping[str, Any], runtime_report: Mapping[str, Any],
    holdout_report: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Keep compilation, regression execution and unseen proof separate."""
    if planner_report.get("eligible_as_holdout") is not False:
        raise ValueError("le benchmark planner doit rester développement")
    if planner_report.get("execution_authority") != "none_candidate_selection_only":
        raise ValueError("autorité du benchmark planner invalide")
    summary = planner_report.get("summary")
    reads = runtime_report.get("real_reads_captured_writes")
    writes = runtime_report.get("controlled_real_writes")
    if not all(isinstance(value, Mapping) for value in (summary, reads, writes)):
        raise ValueError("rapport source incomplet")
    planner_cases = int(summary.get("cases") or 0)
    compiled = int(summary.get("plans_compiled") or 0)
    read_runs = int(reads.get("executions") or 0)
    read_passes = int(reads.get("passed_after_fix") or 0)
    write_cases = int(writes.get("selected_cases") or 0)
    write_passes = int(writes.get("passed_cases") or 0)
    unseen = None
    claim = "not_proven"
    if holdout_report is not None:
        overall = holdout_report.get("overall")
        if not isinstance(overall, Mapping):
            raise ValueError("rapport holdout invalide")
        unseen = dict(overall)
        claim = str(holdout_report.get("claim") or "not_proven")
    return {
        "schema_version": 1,
        "metrics_are_not_combinable": True,
        "development": {
            "capability_understanding": _rate(
                int(summary.get("capabilities_valid") or 0), planner_cases,
            ),
            "immediate_compilation": _rate(compiled, planner_cases),
            "note": "authored development; no provider execution authority",
        },
        "regression": {
            "real_reads_captured_writes": _rate(read_passes, read_runs),
            "controlled_write_cases": _rate(write_passes, write_cases),
            "note": "reviewed cases; protects closed classes, not generalization",
        },
        "unseen_client_ready_holdout": unseen,
        "product_client_ready_rate": (unseen.get("rate") if unseen else None),
        "claim": claim,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--planner", type=pathlib.Path, required=True)
    parser.add_argument("--runtime", type=pathlib.Path, required=True)
    parser.add_argument("--holdout", type=pathlib.Path)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    planner = json.loads(args.planner.read_text(encoding="utf-8"))
    runtime = json.loads(args.runtime.read_text(encoding="utf-8"))
    holdout = (
        json.loads(args.holdout.read_text(encoding="utf-8"))
        if args.holdout else None
    )
    report = summarize(planner, runtime, holdout)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
