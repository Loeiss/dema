"""Versioned implementation manifest for the full Fluxo reliability program.

The manifest separates *code exists* from *empirical gate passed*.  This matters
because shipping seven modules at once must never turn an unrun paid baseline, an
unseen-app diagnostic, or a shadow ML model into a 97–98% reliability claim.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1
PROGRAM_VERSION = "reliability-program-v1"

PHASES: tuple[dict[str, Any], ...] = (
    {
        "id": "P0_RELIABILITY",
        "title": "Reliability Benchmark v1 + failure taxonomy",
        "mode": "diagnostic",
        "files": ["eval/reliability_taxonomy.py", "eval/reliability_benchmark.py"],
        "tests": ["tests/test_reliability_taxonomy.py", "tests/test_reliability_benchmark.py"],
        "empirical_gate": "normalized baseline with terminal outcomes, UNKNOWN inspected, dev/holdout sealed",
    },
    {
        "id": "P0_PAID_BASELINE",
        "title": "Authenticated budget-controlled paid baseline",
        "mode": "operator_only",
        "files": ["eval/benchmark_session.py", "eval/campaign.py", "tools/fluxo_dev.py", "fluxo-dev"],
        "tests": ["tests/test_benchmark_session.py", "tests/test_campaign_auth.py", "tests/test_fluxo_dev.py"],
        "empirical_gate": "frozen pilot rerun with real provider spend and interpretable rows",
    },
    {
        "id": "P1_UNSEEN_APPS",
        "title": "Leak-resistant unseen-app generalization benchmark",
        "mode": "diagnostic_private_holdout",
        "files": ["eval/unseen_app_benchmark.py"],
        "tests": ["tests/test_unseen_app_benchmark.py"],
        "empirical_gate": "private unseen pool committed before failures are inspected; generic fixes only",
    },
    {
        "id": "P2_VERIFIER",
        "title": "Calibrated client-ready verifier",
        "mode": "shadow_first",
        "files": ["eval/ml_core.py", "eval/client_ready_verifier.py"],
        "tests": ["tests/test_ml_core_reliability.py", "tests/test_client_ready_verifier.py"],
        "empirical_gate": "independent labels, disjoint calibration/evaluation, calibration + false-ready gate",
    },
    {
        "id": "P2_LEARNED_ROUTING",
        "title": "Cost-aware learned routing",
        "mode": "shadow_first_deterministic_fallback",
        "files": ["eval/ml_core.py", "eval/learned_routing.py", "eval/model_routing.py"],
        "tests": ["tests/test_learned_routing.py", "tests/test_model_routing.py"],
        "empirical_gate": "regret <= heuristic on independent client-ready-comparable validation cases",
    },
    {
        "id": "P2_ACTIVE_LEARNING",
        "title": "Budgeted frontier active learning",
        "mode": "offline_selection",
        "files": ["eval/active_learning.py"],
        "tests": ["tests/test_active_learning.py"],
        "empirical_gate": "validated teacher artifacts improve dev and confirm on holdout vs random sampling",
    },
    {
        "id": "P3_DISTILLATION",
        "title": "Narrow validated distillation pilot",
        "mode": "dataset_and_shadow_gate_only",
        "files": ["eval/distillation_pilot.py"],
        "tests": ["tests/test_distillation_pilot.py"],
        "empirical_gate": "license-reviewed student matches quality gate on held-out split at lower cost/latency",
    },
)


def _sha256(path: pathlib.Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def implementation_manifest(root: pathlib.Path) -> dict[str, Any]:
    root = root.resolve()
    phases = []
    for phase in PHASES:
        files = []
        missing = []
        for relative in phase["files"]:
            path = root / relative
            if not path.is_file():
                missing.append(relative)
                continue
            files.append({"path": relative, "sha256": _sha256(path)})
        tests = []
        missing_tests = []
        for relative in phase["tests"]:
            path = root / relative
            if not path.is_file():
                missing_tests.append(relative)
                continue
            tests.append({"path": relative, "sha256": _sha256(path)})
        phases.append({
            "id": phase["id"],
            "title": phase["title"],
            "mode": phase["mode"],
            "files": files,
            "tests": tests,
            "implementation_complete": not missing and not missing_tests,
            "missing_files": missing,
            "missing_tests": missing_tests,
            "empirical_gate": phase["empirical_gate"],
            "empirical_gate_passed": False,
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "program_version": PROGRAM_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "phases": phases,
        "implementation_complete": all(row["implementation_complete"] for row in phases),
        "empirical_validation_complete": False,
        "codex_review_required": True,
        "production_authority_changed": False,
        "global_97_98_claim_allowed": False,
        "claim_reason": (
            "Code completeness is not outcome evidence. Paid baseline, unseen-app holdout, "
            "verifier/router shadow gates and external blind reliability evidence remain required."
        ),
    }


def apply_empirical_evidence(
    manifest: Mapping[str, Any], evidence: Mapping[str, Mapping[str, Any]],
) -> dict[str, Any]:
    """Overlay explicit gate evidence without allowing a missing report to pass a phase."""
    out = json.loads(json.dumps(manifest))
    for phase in out.get("phases", []):
        proof = evidence.get(str(phase.get("id")))
        if not isinstance(proof, Mapping):
            continue
        phase["empirical_gate_passed"] = proof.get("passed") is True
        phase["evidence_ref"] = str(proof.get("evidence_ref") or "")[:240]
        phase["reviewed_by"] = str(proof.get("reviewed_by") or "")[:120]
    out["empirical_validation_complete"] = bool(out.get("phases")) and all(
        phase.get("empirical_gate_passed") is True for phase in out["phases"]
    )
    # Even all internal phases passing does not prove the global 97–98 marketing gate;
    # that remains owned by a sealed external blind holdout.
    out["global_97_98_claim_allowed"] = False
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parent.parent)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--evidence", type=pathlib.Path)
    args = parser.parse_args()
    manifest = implementation_manifest(args.root)
    if args.evidence:
        raw = json.loads(args.evidence.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise SystemExit("evidence JSON doit être un objet")
        manifest = apply_empirical_evidence(manifest, raw)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps({
        "implementation_complete": manifest["implementation_complete"],
        "empirical_validation_complete": manifest["empirical_validation_complete"],
        "global_97_98_claim_allowed": manifest["global_97_98_claim_allowed"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
