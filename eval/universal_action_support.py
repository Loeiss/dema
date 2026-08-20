#!/usr/bin/env python3
"""Credential-independent readiness map for the complete action catalog."""
from __future__ import annotations

import argparse
from collections import Counter
import json
import pathlib
import stat
import tempfile
from typing import Any, Iterable, Mapping

try:
    from .action_candidate_planner import CandidateAction, CandidateActionCatalog
    from .action_certification import _raw_candidate, automatic_operation
    from .certification_sandbox import generated_behavioral_sandbox, run_sandbox_certification
    from .managed_action_catalog import ManagedActionCatalog
    from .action_catalog_sync import classify_effect
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateAction, CandidateActionCatalog
    from action_certification import _raw_candidate, automatic_operation
    from certification_sandbox import generated_behavioral_sandbox, run_sandbox_certification
    from managed_action_catalog import ManagedActionCatalog
    from action_catalog_sync import classify_effect


class UniversalSupportError(RuntimeError):
    """The readiness map cannot be derived safely."""


def _private_payload(path: pathlib.Path) -> Mapping[str, Any]:
    if path.is_symlink() or not path.is_file() or stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise UniversalSupportError("catalogue privé 0600 requis")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, Mapping) or not isinstance(payload.get("candidates"), list):
        raise UniversalSupportError("catalogue candidat invalide")
    return payload


def support_state(candidate: CandidateAction) -> dict[str, Any]:
    """Return three independent states; no state is execution authority."""
    sandbox = (
        "ready" if candidate.synthetic_sandbox_eligible
        else "effect_classification_required" if candidate.effect == "unknown"
        else "schema_required"
    )
    return {
        "candidate_id": candidate.key,
        "sandbox_certification": sandbox,
        "credential_connection": candidate.connection_route,
        "production_activation": "exact_proof_and_tenant_connection_required",
        "effect": candidate.effect,
    }


def coverage_report(candidates: Iterable[CandidateAction]) -> dict[str, Any]:
    rows = tuple(candidates)
    states = [support_state(row) for row in rows]
    return {
        "total_actions": len(rows),
        "total_apps": len({row.app for row in rows}),
        "sandbox_ready": sum(row["sandbox_certification"] == "ready" for row in states),
        "effect_classification_required": sum(
            row["sandbox_certification"] == "effect_classification_required" for row in states
        ),
        "managed_oauth_actions": sum(
            row["credential_connection"] == "managed_oauth" for row in states
        ),
        "hosted_customer_credentials_actions": sum(
            row["credential_connection"] == "hosted_customer_credentials" for row in states
        ),
        "customer_auth_configuration_required_actions": sum(
            row["credential_connection"] == "customer_auth_configuration_required"
            for row in states
        ),
        "effects": dict(sorted(Counter(row.effect for row in rows).items())),
        "policy": {
            "sandbox_requires_customer_key": False,
            "production_requires_tenant_connection": True,
            "destructive_requires_explicit_activation": True,
        },
    }


def upgrade_effect_taxonomy(payload: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, int]]:
    """Reclassify every non-reviewed inference with conservative v2 verbs."""
    detached = json.loads(json.dumps(payload))
    rows = detached.get("candidates")
    if not isinstance(rows, list):
        raise UniversalSupportError("catalogue candidat invalide")
    changed = Counter()
    for row in rows:
        if not isinstance(row, dict) or row.get("effect_source") == "reviewed_contract":
            continue
        names = {
            str(field.get("name") or "") for field in (row.get("inputs") or ())
            if isinstance(field, Mapping)
        }
        effect, strict = classify_effect(str(row.get("action") or ""), names)
        if effect == "unknown" or effect == row.get("effect"):
            continue
        previous = str(row.get("effect") or "unknown")
        row["effect"] = effect
        row["effect_source"] = "conservative_inference_v2"
        row["sandbox_read_eligible"] = effect == "read" and strict
        row["status"] = (
            "read_sandbox_candidate" if effect == "read" and strict
            else "quarantined_read_ambiguous" if effect == "read"
            else "quarantined_write" if effect == "write"
            else "quarantined_destructive"
        )
        changed[f"{previous}_to_{effect}"] += 1
    detached["effect_taxonomy_version"] = "2.0"
    return detached, dict(sorted(changed.items()))


def write_private_payload(path: pathlib.Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        import os
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            handle.write("\n")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            pathlib.Path(temporary).unlink()
        except FileNotFoundError:
            pass


def generated_effect_proof(
    candidate: CandidateAction, raw_candidate: Mapping[str, Any],
) -> dict[str, Any]:
    """Exercise one generated write/destructive sandbox with no customer key."""
    registry, factory = generated_behavioral_sandbox(candidate, raw_candidate)
    evidence = run_sandbox_certification(
        candidate, registry=registry, session_factory=factory,
    )
    return {
        **evidence,
        "provider_semantics_verified": False,
        "proof_scope": "fluxo_control_plane",
        "production_activation": "live_schema_and_tenant_connection_required",
        "execution_authority": False,
    }


def certify_generated_effect_readiness(
    *, candidate_id: str, candidates_path: pathlib.Path,
    managed_path: pathlib.Path, certification_store: Any,
) -> dict[str, Any]:
    """Register an on-demand synthetic proof without granting execution."""
    catalog = CandidateActionCatalog.from_file(candidates_path)
    candidate = catalog.require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    evidence = generated_effect_proof(candidate, raw)
    operation = automatic_operation(
        candidate_id=candidate_id, candidates_path=candidates_path,
        managed=ManagedActionCatalog.from_file(managed_path),
    )
    certification_store.register_sandbox_readiness(
        candidate, operation=operation,
        proof_environment=str(evidence["proof_environment"]),
        replay_verified=evidence["replay_verified"] is True,
        target_ownership_verified=evidence["target_ownership_verified"] is True,
        cleanup_verified=evidence["cleanup_verified"] is True,
    )
    return {**evidence, "operation": operation}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--candidates", type=pathlib.Path, required=True)
    parser.add_argument("--output", type=pathlib.Path)
    parser.add_argument("--upgraded-candidates", type=pathlib.Path)
    args = parser.parse_args()
    payload = _private_payload(args.candidates)
    if args.upgraded_candidates:
        upgraded, changes = upgrade_effect_taxonomy(payload)
        write_private_payload(args.upgraded_candidates, upgraded)
        payload = upgraded
        candidate_path = args.upgraded_candidates
    else:
        changes = {}
        candidate_path = args.candidates
    catalog = CandidateActionCatalog.from_file(candidate_path)
    report = coverage_report(catalog.rows())
    report["catalog_generated_at"] = payload.get("generated_at")
    report["effect_taxonomy_upgrades"] = changes
    encoded = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if args.output:
        args.output.write_text(encoded, encoding="utf-8")
        args.output.chmod(0o600)
    else:
        print(encoded, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
