#!/usr/bin/env python3
"""Exercise the 30-case development corpus through the real Fluxo runtime.

Unlike ``planner_candidate_benchmark``, this harness uses the same capability
selection, bounded read certification, resource discovery, recursive planning,
strict compilation and sandbox executor as the main product journey. Provider
reads are real and writes are captured. Reports contain statuses and counts
only; prompts, account identifiers, resource identifiers and outputs are never
serialized.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import pathlib
import sys
import tempfile
import uuid
from typing import Any

try:
    from .action_candidate_planner import (
        CandidateCatalogError,
        capability_review_status,
        detects_pure_compute_request,
    )
    from .managed_planner import parse_missing_values, planner_prompt
    from .planner_candidate_benchmark import BenchmarkCase, WORKFLOWS
    from .vertical_called_contacts import (
        called_contacts_planner_instruction,
        detects_called_contacts_vertical,
    )
    from .vertical_email_journal import (
        detects_email_journal_vertical,
        email_journal_planner_instruction,
    )
except ImportError:  # pragma: no cover - direct script execution
    from action_candidate_planner import (
        CandidateCatalogError,
        capability_review_status,
        detects_pure_compute_request,
    )
    from managed_planner import parse_missing_values, planner_prompt
    from planner_candidate_benchmark import BenchmarkCase, WORKFLOWS
    from vertical_called_contacts import (
        called_contacts_planner_instruction,
        detects_called_contacts_vertical,
    )
    from vertical_email_journal import (
        detects_email_journal_vertical,
        email_journal_planner_instruction,
    )


ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE = ROOT / "site"


def _load_dotenv(path: pathlib.Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.strip() and not raw.lstrip().startswith("#") and "=" in raw:
            key, value = raw.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _write_private(path: pathlib.Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _safe_failure(server: Any, exc: Exception) -> str:
    """Classify a failure without retaining its potentially sensitive text."""
    try:
        return str(server._safe_managed_failure_category(exc))
    except Exception:  # pragma: no cover - defensive report boundary
        return "unknown"


def _sandbox_counts(result: dict[str, Any]) -> dict[str, int]:
    rows = ((result.get("sandbox") or {}).get("steps") or [])
    return {
        "steps": len(rows),
        "reads_succeeded": sum(row.get("status") == "succeeded" for row in rows),
        "writes_captured": sum(row.get("status") == "captured" for row in rows),
        "steps_failed": sum(row.get("status") == "failed" for row in rows),
    }


def evaluate_case(server: Any, workspace_id: str, case: BenchmarkCase) -> dict[str, Any]:
    """Run one authored case through production-equivalent managed boundaries."""
    provider_id = "composio"
    ask, answers = case.request, case.answers
    request_text = f"{ask}\n{answers}"
    required_apps, _unsupported = server._managed_request_apps(request_text)
    try:
        shortlist = server._action_candidate_catalog().shortlist(ask, answers, limit=60)
    except CandidateCatalogError:
        shortlist = ()
    runtimes = server._certified_polyglot_runtimes()
    pure_compute = detects_pure_compute_request(
        ask, answers, external_apps_present=bool(required_apps),
    )
    try:
        capabilities, certification = server._select_and_certify_managed_capabilities(
            workspace_id, request_text, ask, answers, provider_id, shortlist,
            runtimes, pure_compute,
        )
    except Exception as exc:  # noqa: BLE001 - never expose provider/customer text
        return {"case_id": case.case_id, "stratum": case.stratum,
                "status": "capability_failed", "failure_category": _safe_failure(server, exc)}
    base = {
        "case_id": case.case_id,
        "stratum": case.stratum,
        "automatic_reads_attempted": int(certification.get("attempted") or 0),
        "automatic_reads_certified": int(certification.get("certified") or 0),
    }
    if capabilities["candidate_actions"]:
        return {
            **base, "status": capability_review_status(capabilities),
            "candidate_actions": len(capabilities["candidate_actions"]),
            "missing_capabilities": len(capabilities["missing_capabilities"]),
        }
    if capabilities["covered"] is not True:
        return {**base, "status": "no_exact_capability",
                "missing_capabilities": len(capabilities["missing_capabilities"])}

    prompt = planner_prompt(
        ask, answers, server._managed_action_catalog(), provider_id,
        polyglot_runtimes=runtimes, candidate_actions=[],
        validated_operations=capabilities["certified_operations"],
        validated_internal_capabilities=capabilities["internal_capabilities"],
    )
    if detects_called_contacts_vertical(request_text):
        prompt += "\n\n" + called_contacts_planner_instruction()
    elif detects_email_journal_vertical(request_text):
        prompt += "\n\n" + email_journal_planner_instruction()
    build_id = f"dev30-{case.case_id}-{uuid.uuid4().hex[:12]}"
    payload: dict[str, Any] | None = None
    prepared = None
    try:
        common_missing = server.common_vertical_missing_values(request_text)
        if common_missing:
            return {**base, "status": "needs_input", "missing_values": len(common_missing)}
        if server._complete_common_vertical_operations(request_text, provider_id):
            payload = {"applicable": True}
            prepared = server._prepare_managed_plan(
                provider_id, payload, build_id, request_text=request_text,
            )
        else:
            deterministic_read = server._deterministic_certified_read_plan(
                provider_id, capabilities["certified_operations"], build_id,
                request_text=request_text,
            )
            if deterministic_read is not None:
                payload, prepared = deterministic_read
        attempts = () if prepared is not None else server._managed_planning_attempts(
            prompt, request_text, answers, provider_id, build_id, cap=120,
            validated_operations=capabilities["certified_operations"],
            validated_internal_capabilities=capabilities["internal_capabilities"],
            workspace_id=workspace_id,
        )
        deferred_missing: tuple[dict[str, str], ...] = ()
        deferred_candidates = 0
        for attempted, candidate_plan, _issue in attempts:
            if attempted.get("applicable") is not True:
                if attempted.get("missing_values"):
                    deferred_missing = parse_missing_values(attempted)
                    continue
                if attempted.get("candidate_actions"):
                    deferred_candidates = len(attempted["candidate_actions"])
                    continue
                continue
            if candidate_plan is not None:
                payload, prepared = attempted, candidate_plan
                break
        if payload is None or prepared is None:
            if deferred_missing:
                return {**base, "status": "needs_input",
                        "missing_values": len(deferred_missing)}
            if deferred_candidates:
                return {**base, "status": "certification_required",
                        "candidate_actions": deferred_candidates}
            return {**base, "status": "plan_invalid"}
        result = server._compile_and_sandbox_managed_plan(
            workspace_id, provider_id, payload, build_id,
            required_apps=required_apps, request_text=request_text,
            prepared=prepared, persist=False,
        )
        if result is None:
            return {**base, "status": "plan_not_applicable"}
        return {**base, "status": "passed", **_sandbox_counts(result)}
    except Exception as exc:  # noqa: BLE001 - metadata-only report
        return {**base, "status": "sandbox_failed",
                "failure_category": _safe_failure(server, exc)}


def run(workspace_id: str, workflows: tuple[BenchmarkCase, ...] = WORKFLOWS) -> dict[str, Any]:
    """Execute a bounded development campaign without persisting provider values."""
    if not workspace_id or len(workspace_id) > 120:
        raise ValueError("workspace invalide")
    if (not 1 <= len(workflows) <= 30
            or len({row.case_id for row in workflows}) != len(workflows)):
        raise ValueError("dev30 invalide")
    if str(SITE) not in sys.path:
        sys.path.insert(0, str(SITE))
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import server
    rows = [evaluate_case(server, workspace_id, case) for case in workflows]
    counts: dict[str, int] = {}
    for row in rows:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "evaluation_role": (
            "authored_development_campaign" if len(workflows) == 30
            else "authored_development_replay"
        ),
        "eligible_as_holdout": False,
        "mode": "real_reads_captured_writes",
        "customer_outputs_persisted": False,
        "account_ids_persisted": False,
        "summary": {
            "cases": len(rows),
            "passed": counts.get("passed", 0),
            "status_counts": counts,
            "automatic_reads_attempted": sum(
                int(row.get("automatic_reads_attempted") or 0) for row in rows
            ),
            "automatic_reads_certified": sum(
                int(row.get("automatic_reads_certified") or 0) for row in rows
            ),
            "steps": sum(int(row.get("steps") or 0) for row in rows),
            "reads_succeeded": sum(int(row.get("reads_succeeded") or 0) for row in rows),
            "writes_captured": sum(int(row.get("writes_captured") or 0) for row in rows),
        },
        "results": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--case", action="append", dest="case_ids")
    args = parser.parse_args()
    _load_dotenv(ROOT / ".env")
    selected = WORKFLOWS
    if args.case_ids:
        requested = tuple(dict.fromkeys(str(value) for value in args.case_ids))
        selected = tuple(row for row in WORKFLOWS if row.case_id in requested)
        if len(selected) != len(requested):
            raise SystemExit("cas dev30 inconnu")
    report = run(args.workspace_id, selected)
    _write_private(args.output, report)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report["summary"]["passed"] == report["summary"]["cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
