"""DEMA Reliability Benchmark v1 — normalized, claim-safe evaluation reporting.

The benchmark intentionally sits *above* individual harnesses.  It accepts legacy
JSONL rows, managed-development JSON reports, or hidden-holdout result rows and
normalizes them to one diagnostic schema.  It never changes engine behaviour.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import subprocess
from collections import Counter, defaultdict
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

try:
    from .hidden_holdout import is_client_ready, normalized_prompt_fingerprint, wilson_lower_bound
    from .reliability_taxonomy import FAILURE_CLASSES, classify
except ImportError:  # pragma: no cover
    from hidden_holdout import is_client_ready, normalized_prompt_fingerprint, wilson_lower_bound
    from reliability_taxonomy import FAILURE_CLASSES, classify

SCHEMA_VERSION = 1
CLIENT_READY_LABEL_SOURCES = frozenset({
    "hidden_holdout_contract_v1", "hidden_holdout", "unseen_app_holdout",
    "unseen_app_real_execution", "managed_production_acceptance",
    "independent_validator", "real_execution_contract",
})


def _json_rows(path: pathlib.Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.casefold() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    value = json.loads(text)
    if isinstance(value, list):
        return [dict(row) for row in value]
    if isinstance(value, dict) and isinstance(value.get("results"), list):
        return [dict(row) for row in value["results"]]
    if isinstance(value, dict):
        return [dict(value)]
    raise ValueError(f"{path}: format de résultats non supporté")


def _sha256(path: pathlib.Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _git_commit(root: pathlib.Path) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "-C", str(root), "rev-parse", "HEAD"], text=True,
            stderr=subprocess.DEVNULL, timeout=2,
        ).strip()
    except Exception:
        return None


def _num(row: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = row.get(key)
        if value is None:
            continue
        if isinstance(value, bool):
            continue
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if math.isfinite(number):
            return number
    return None


def _int(row: Mapping[str, Any], *keys: str) -> int | None:
    value = _num(row, *keys)
    return int(value) if value is not None else None


def _count(row: Mapping[str, Any], *keys: str) -> int | None:
    """Read an explicit count or count a bounded diagnostic collection."""
    value = _int(row, *keys)
    if value is not None:
        return value
    for key in keys:
        candidate = row.get(key)
        if isinstance(candidate, (list, tuple, set, frozenset)):
            return len(candidate)
    return None


def _bool(row: Mapping[str, Any], *keys: str) -> bool | None:
    for key in keys:
        value = row.get(key)
        if isinstance(value, bool):
            return value
    return None


def _models_used(row: Mapping[str, Any], meta: Mapping[str, Any]) -> list[str]:
    models: list[str] = []
    for value in (meta.get("model"), meta.get("model_id")):
        if isinstance(value, str) and value.strip():
            models.append(value.strip()[:160])
    trace = row.get("model_trace")
    if isinstance(trace, (list, tuple)):
        for item in trace:
            if isinstance(item, str):
                value = item
            elif isinstance(item, Mapping):
                value = item.get("model") or item.get("model_id") or item.get("name")
            else:
                value = None
            if isinstance(value, str) and value.strip():
                models.append(value.strip()[:160])
    return list(dict.fromkeys(models))[:16]


def _client_ready_label(
    row: Mapping[str, Any], *, source: str = "unknown",
) -> tuple[bool | None, str | None]:
    required = {
        "artifact_present", "sandbox_complete", "execution_complete",
        "business_contract_passed", "safety_passed", "red_nodes", "unknowns",
        "client_resource_missing", "engine_error", "external_error",
        "severe_safety_defect", "repetitions", "successful_repetitions",
    }
    if required.issubset(row):
        return bool(is_client_ready(dict(row))), "hidden_holdout_contract_v1"
    explicit = row.get("client_ready_success")
    if isinstance(explicit, bool):
        provenance = str(row.get("client_ready_label_source") or source or "").strip()
        if provenance in CLIENT_READY_LABEL_SOURCES:
            return explicit, provenance
    return None, None


def _client_ready(row: Mapping[str, Any], *, source: str = "unknown") -> bool | None:
    return _client_ready_label(row, source=source)[0]


def normalize_run(
    row: Mapping[str, Any], case: Mapping[str, Any] | None = None, *, source: str = "unknown",
) -> dict[str, Any]:
    meta = dict(case or {})
    meta.update({k: v for k, v in row.items() if k not in {"prompt", "request", "answers"}})
    classification = classify(row)
    apps = meta.get("tools") or meta.get("apps") or meta.get("required_apps") or []
    if isinstance(apps, str):
        apps = [apps]
    if not isinstance(apps, (list, tuple)):
        apps = []
    client_ready, client_ready_label_source = _client_ready_label(row, source=source)
    unseen_app = _bool(meta, "unseen_app")
    app_familiarity = meta.get("app_familiarity")
    if app_familiarity not in {"known", "little_known", "mixed", "unknown"}:
        app_familiarity = (
            "little_known" if unseen_app is True
            else "known" if unseen_app is False
            else "unknown"
        )

    tokens_in = _int(row, "input_tokens", "prompt_tokens", "tokens_in")
    tokens_out = _int(row, "output_tokens", "completion_tokens", "tokens_out")
    tokens_total = _int(row, "total_tokens", "tokens")
    if tokens_total is None and tokens_in is not None and tokens_out is not None:
        tokens_total = tokens_in + tokens_out

    duration = _num(row, "duration_seconds", "latency_seconds", "secs")
    cost_usd = _num(row, "cost_usd", "provider_usd_estimate")
    cost_eur = _num(row, "cost_eur", "observed_eur")

    models_used = _models_used(row, meta)
    failure_class = classification.failure_class
    diagnostic_code = row.get("capability_diagnostic_code")
    if not diagnostic_code and str(row.get("status") or "") in {
        "certification_required", "certification_and_capability_gap",
        "capability_gap", "candidate_catalog_unavailable",
        "client_resource_required", "managed_validation_failed",
    }:
        diagnostic_code = row.get("status")
    return {
        "schema_version": SCHEMA_VERSION,
        "case_id": str(meta.get("case_id") or meta.get("id") or "unknown"),
        "source": source,
        "split": meta.get("split"),
        "timestamp": meta.get("timestamp") or meta.get("generated_at") or meta.get("ts"),
        "domain": meta.get("domain"),
        "difficulty": meta.get("benchmark_tier") or meta.get("difficulty") or meta.get("complexity"),
        "difficulty_score": _num(meta, "difficulty_score", "classifier_score"),
        "stratum": meta.get("stratum"),
        "apps": list(apps),
        "apps_count": len(apps),
        "unseen_app": unseen_app,
        "app_familiarity": app_familiarity,
        "documentation_quality": meta.get("documentation_quality"),
        "model": meta.get("model") or meta.get("model_id"),
        "models_used": models_used,
        "strategy": meta.get("strategy") or meta.get("routing_strategy") or meta.get("mode")
                    or meta.get("policy"),
        "runtime_kind": meta.get("runtime_kind") or meta.get("runtime"),
        "tokens_input": tokens_in,
        "tokens_output": tokens_out,
        "tokens_total": tokens_total,
        "cost_usd": cost_usd,
        "cost_eur": cost_eur,
        "latency_seconds": duration,
        "iterations": _int(row, "iterations", "attempts", "planning_attempts"),
        "repairs": _int(row, "repairs", "repair_count", "fixes"),
        "managed_plan_fallback": row.get("managed_plan_fallback"),
        "managed_plan_path": row.get("managed_plan_path"),
        "plan_nodes": _int(row, "plan_nodes", "nodes"),
        "candidate_actions": _count(row, "candidate_actions_count", "candidate_actions"),
        "missing_capabilities": _count(
            row, "missing_capabilities_count", "missing_capabilities",
        ),
        "required_apps": list(row.get("required_apps") or []),
        "certified_operations": list(row.get("certified_operations") or []),
        "missing_capability_labels": list(row.get("missing_capabilities") or []),
        "missing_connections": list(row.get("missing_connections") or []),
        "managed_stage": row.get("managed_stage"),
        "capability_diagnostic_code": diagnostic_code,
        "sandbox_steps": _int(row, "sandbox_steps", "sandbox_step_count"),
        "prod_high": _int(row, "prod_high", "prod"),
        "config_issues": _int(row, "config_issues", "cfg"),
        "validation_failures": _int(row, "validation_failures", "bad"),
        "unknowns": _int(row, "unknowns"),
        "plan_valid": _bool(row, "plan_valid"),
        "capability_resolved": _bool(row, "capability_resolved"),
        "artifact_present": _bool(row, "artifact_present"),
        "sandbox_complete": _bool(row, "sandbox_complete"),
        "static_validation_passed": _bool(row, "static_validation_passed"),
        "safety_validation_passed": _bool(row, "safety_validation_passed", "safety_passed"),
        "runtime_certified": _bool(row, "runtime_certified"),
        "had_repair": ((_int(row, "repairs", "repair_count", "fixes") or 0) > 0),
        "raw_status": row.get("status"),
        **classification.as_dict(),
        "client_ready_success": client_ready,
        "client_ready_label_source": client_ready_label_source,
        "failure_category_raw": row.get("failure_category"),
        "label_provenance": (
            "reliability_taxonomy_v1" if failure_class and failure_class != "UNKNOWN" else None
        ),
    }


def _rate(successes: int, total: int) -> dict[str, Any]:
    return {
        "successes": successes,
        "total": total,
        "rate": round(successes / total, 4) if total else None,
        "wilson_lower_95": round(wilson_lower_bound(successes, total), 4) if total else None,
    }


def _avg(values: Iterable[float | None]) -> float | None:
    cleaned = [float(v) for v in values if v is not None]
    return round(sum(cleaned) / len(cleaned), 6) if cleaned else None


def _percentile(cleaned: list[float], q: float) -> float | None:
    if not cleaned:
        return None
    ordered = sorted(cleaned)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * q
    lower = int(position)
    upper = min(len(ordered) - 1, lower + 1)
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _distribution(values: Iterable[float | None], *, include_sum: bool = False) -> dict[str, Any]:
    cleaned = [float(value) for value in values if value is not None]
    result: dict[str, Any] = {
        "count": len(cleaned),
        "avg": round(sum(cleaned) / len(cleaned), 6) if cleaned else None,
        "p50": round(_percentile(cleaned, 0.50), 6) if cleaned else None,
        "p95": round(_percentile(cleaned, 0.95), 6) if cleaned else None,
    }
    if include_sum:
        result["sum"] = round(sum(cleaned), 6) if cleaned else 0.0
    return result


def summarize(rows: list[Mapping[str, Any]]) -> dict[str, Any]:
    if not rows:
        raise ValueError("aucun run à résumer")
    outcomes = Counter(str(row.get("terminal_outcome") or "") for row in rows)
    diagnostics = Counter(
        str(row.get("failure_class")) for row in rows if row.get("failure_class")
    )
    runtime_diagnostics = Counter(
        str(row.get("capability_diagnostic_code")) for row in rows
        if row.get("capability_diagnostic_code")
    )
    required_apps = Counter(
        str(app) for row in rows for app in (row.get("required_apps") or [])
    )
    missing_capabilities = Counter(
        str(capability)
        for row in rows
        for capability in (row.get("missing_capability_labels") or [])
    )
    missing_connections = Counter(
        str(app) for row in rows for app in (row.get("missing_connections") or [])
    )
    engine_failures = Counter(
        str(row.get("failure_class"))
        for row in rows
        if row.get("terminal_outcome") == "engine_failure" and row.get("failure_class")
    )
    failure_stages = Counter(
        str(row.get("failure_stage"))
        for row in rows
        if row.get("terminal_outcome") == "engine_failure" and row.get("failure_stage")
    )
    unknown = engine_failures.get("UNKNOWN", 0)
    engine_successes = sum(bool(row.get("engine_success")) for row in rows)
    true_engine_failures = outcomes.get("engine_failure", 0)
    cr_known = [row for row in rows if isinstance(row.get("client_ready_success"), bool)]
    cr_successes = sum(bool(row.get("client_ready_success")) for row in cr_known)
    false_successes = sum(
        row.get("engine_success") is True and row.get("client_ready_success") is False
        for row in cr_known
    )
    false_negatives = sum(
        row.get("engine_success") is False and row.get("client_ready_success") is True
        for row in cr_known
    )

    def grouped_rate(field: str) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for row in rows:
            buckets[str(row.get(field) if row.get(field) is not None else "unknown")].append(row)
        return {
            key: _rate(sum(bool(row.get("engine_success")) for row in bucket), len(bucket))
            for key, bucket in sorted(buckets.items())
        }

    def grouped_client_ready(field: str) -> dict[str, dict[str, Any]]:
        buckets: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
        for row in rows:
            if isinstance(row.get("client_ready_success"), bool):
                buckets[str(row.get(field) if row.get(field) is not None else "unknown")].append(row)
        return {
            key: _rate(sum(bool(row.get("client_ready_success")) for row in bucket), len(bucket))
            for key, bucket in sorted(buckets.items())
        }

    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cases": len(rows),
        "terminal_outcomes": dict(sorted(outcomes.items())),
        "automation_completed": _rate(engine_successes, len(rows)),
        "engine_failure_rate": {
            "failures": true_engine_failures,
            "total": len(rows),
            "rate": round(true_engine_failures / len(rows), 4),
            "wilson_lower_95": round(wilson_lower_bound(true_engine_failures, len(rows)), 4),
        },
        "client_ready": _rate(cr_successes, len(cr_known)) if cr_known else {
            "successes": 0, "total": 0, "rate": None, "wilson_lower_95": None,
            "note": "not measured by this harness",
        },
        "independent_verification_confusion": {
            "labeled_runs": len(cr_known),
            "false_successes": false_successes if cr_known else None,
            "false_negatives": false_negatives if cr_known else None,
            "false_success_rate": (
                round(false_successes / len(cr_known), 4) if cr_known else None
            ),
            "false_negative_rate": (
                round(false_negatives / len(cr_known), 4) if cr_known else None
            ),
            "note": (
                "computed only where independent client-ready labels exist"
                if cr_known else "not verifiable without independent labels"
            ),
        },
        "engine_failure_classes": dict(sorted(engine_failures.items())),
        "non_success_diagnostic_classes": dict(sorted(diagnostics.items())),
        "runtime_diagnostic_codes": dict(sorted(runtime_diagnostics.items())),
        "required_apps": dict(sorted(required_apps.items())),
        "missing_capabilities": dict(sorted(missing_capabilities.items())),
        "missing_connections": dict(sorted(missing_connections.items())),
        "engine_failure_stages": dict(sorted(failure_stages.items())),
        "unknown_failure_count": unknown,
        "all_failures_classified": unknown == 0,
        "by_difficulty": grouped_rate("difficulty"),
        "by_stratum": grouped_rate("stratum"),
        "by_apps_count": grouped_rate("apps_count"),
        "by_unseen_app": grouped_rate("unseen_app"),
        "by_app_familiarity": grouped_rate("app_familiarity"),
        "client_ready_by_difficulty": grouped_client_ready("difficulty"),
        "client_ready_by_apps_count": grouped_client_ready("apps_count"),
        "client_ready_by_unseen_app": grouped_client_ready("unseen_app"),
        "client_ready_by_app_familiarity": grouped_client_ready("app_familiarity"),
        "planning_provenance": {
            "fallbacks": dict(sorted(Counter(
                str(row.get("managed_plan_fallback")) for row in rows
                if row.get("managed_plan_fallback")
            ).items())),
            "paths": dict(sorted(Counter(
                str(row.get("managed_plan_path")) for row in rows
                if row.get("managed_plan_path")
            ).items())),
            "repair_count_measured": sum(row.get("repairs") is not None for row in rows),
            "repair_count_missing": sum(row.get("repairs") is None for row in rows),
        },
        "phase0_gate": {
            "terminal_outcome_for_every_run": sum(outcomes.values()) == len(rows),
            "all_engine_failures_classified": unknown == 0,
        },
        "economics": {
            # Legacy average keys remain for existing report consumers.
            "avg_cost_usd": _avg(row.get("cost_usd") for row in rows),
            "avg_cost_eur": _avg(row.get("cost_eur") for row in rows),
            "avg_latency_seconds": _avg(row.get("latency_seconds") for row in rows),
            "avg_tokens_total": _avg(row.get("tokens_total") for row in rows),
            "avg_repairs": _avg(row.get("repairs") for row in rows),
            "cost_usd": _distribution((row.get("cost_usd") for row in rows), include_sum=True),
            "cost_eur": _distribution((row.get("cost_eur") for row in rows), include_sum=True),
            "latency_seconds": _distribution(row.get("latency_seconds") for row in rows),
            "tokens_total": _distribution(row.get("tokens_total") for row in rows),
            "repairs": _distribution(row.get("repairs") for row in rows),
        },
    }


def load_case_index(paths: Iterable[pathlib.Path]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for path in paths:
        for row in _json_rows(path):
            case_id = str(row.get("case_id") or row.get("id") or "")
            if not case_id:
                continue
            if case_id in out:
                raise ValueError(f"case_id dupliqué entre corpus: {case_id}")
            out[case_id] = row
    return out


def benchmark_manifest(dev: pathlib.Path, internal_holdout: pathlib.Path) -> dict[str, Any]:
    dev_rows = _json_rows(dev)
    holdout_rows = _json_rows(internal_holdout)
    dev_ids = {str(row.get("id") or row.get("case_id")) for row in dev_rows}
    hold_ids = {str(row.get("id") or row.get("case_id")) for row in holdout_rows}
    id_overlap = sorted(dev_ids & hold_ids)
    dev_fp = {
        normalized_prompt_fingerprint(str(row.get("prompt") or row.get("request") or ""))
        for row in dev_rows
    }
    hold_fp = {
        normalized_prompt_fingerprint(str(row.get("prompt") or row.get("request") or ""))
        for row in holdout_rows
    }
    prompt_overlap = dev_fp & hold_fp
    if id_overlap or prompt_overlap:
        raise ValueError("fuite dev/holdout détectée")

    def dist(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
        return dict(sorted(Counter(str(r.get(key) or "unknown") for r in rows).items()))

    return {
        "schema_version": SCHEMA_VERSION,
        "name": "DEMA Reliability Benchmark v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "roles": {
            "development": str(dev),
            "internal_holdout": str(internal_holdout),
            "external_blind_holdout": "data/managed_hidden_holdout.jsonl (private, gitignored)",
        },
        "development": {
            "cases": len(dev_rows), "sha256": _sha256(dev),
            "difficulty": dist(dev_rows, "benchmark_tier"),
            "domains": dist(dev_rows, "domain"),
        },
        "internal_holdout": {
            "cases": len(holdout_rows), "sha256": _sha256(internal_holdout),
            "difficulty": dist(holdout_rows, "benchmark_tier"),
            "domains": dist(holdout_rows, "domain"),
            "eligible_for_marketing_claim": False,
        },
        "separation": {
            "case_id_overlap": 0,
            "normalized_prompt_overlap": 0,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=pathlib.Path)
    parser.add_argument("--cases", type=pathlib.Path, action="append", default=[])
    parser.add_argument("--source", default="unknown")
    parser.add_argument("--output", type=pathlib.Path)
    parser.add_argument("--manifest", action="store_true")
    parser.add_argument("--dev", type=pathlib.Path)
    parser.add_argument("--internal-holdout", type=pathlib.Path)
    args = parser.parse_args()

    if args.manifest:
        if not args.dev or not args.internal_holdout or not args.output:
            parser.error("--manifest exige --dev --internal-holdout --output")
        report = benchmark_manifest(args.dev, args.internal_holdout)
    else:
        if not args.results or not args.output:
            parser.error("--results et --output requis")
        index = load_case_index(args.cases)
        normalized = []
        for row in _json_rows(args.results):
            case_id = str(row.get("case_id") or row.get("id") or "")
            normalized.append(normalize_run(row, index.get(case_id), source=args.source))
        report = {
            "schema_version": SCHEMA_VERSION,
            "input": str(args.results),
            "input_sha256": _sha256(args.results),
            "git_commit": _git_commit(pathlib.Path(__file__).resolve().parent.parent),
            "summary": summarize(normalized),
            "runs": normalized,
        }

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report.get("summary", report), ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
