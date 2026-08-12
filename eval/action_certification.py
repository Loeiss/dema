#!/usr/bin/env python3
"""Certify one explicitly requested read action against a tenant test account.

Writes are intentionally excluded: they require a reviewed idempotency/delivery
contract and a disposable destination fixture.  This command never prints or
persists provider outputs; on success it atomically adds only the exact metadata
contract to the private managed manifest.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import tempfile
from typing import Any, Mapping

try:
    from .action_candidate_planner import CandidateActionCatalog
    from .automation_ir import Effect
    from .managed_action_catalog import ManagedActionCatalog, ManagedActionContract
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateActionCatalog
    from automation_ir import Effect
    from managed_action_catalog import ManagedActionCatalog, ManagedActionContract


ROOT = pathlib.Path(__file__).resolve().parent.parent


class ActionCertificationError(RuntimeError):
    """Raised when a candidate cannot cross the reviewed read boundary."""


def _private_json(path: pathlib.Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ActionCertificationError("fichier privé 0600 requis")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ActionCertificationError("JSON privé invalide") from exc


def _raw_candidate(path: pathlib.Path, candidate_id: str) -> Mapping[str, Any]:
    payload = _private_json(path)
    rows = payload.get("candidates") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise ActionCertificationError("catalogue candidat invalide")
    matches = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        key = f"{row.get('provider')}:{row.get('app')}:{row.get('action')}@{row.get('version')}"
        if key == candidate_id:
            matches.append(row)
    if len(matches) != 1:
        raise ActionCertificationError("candidate exact absent ou ambigu")
    return matches[0]


def certify_read(
    *, workspace_id: str, candidate_id: str, operation: str,
    inputs: Mapping[str, Any], candidates_path: pathlib.Path,
    managed_path: pathlib.Path, provider_factory: Any,
) -> dict[str, Any]:
    """Execute one exact sandbox read and atomically promote its metadata contract."""
    catalog = CandidateActionCatalog.from_file(candidates_path)
    candidate = catalog.require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    if (candidate.provider != "composio" or candidate.effect != "read"
            or not candidate.sandbox_read_eligible):
        raise ActionCertificationError("seules les lectures sandbox éligibles sont certifiables")
    fields = raw.get("inputs")
    if not isinstance(fields, list):
        raise ActionCertificationError("schéma candidat invalide")
    allowed = frozenset(str(field.get("name") or "") for field in fields if isinstance(field, Mapping))
    required = frozenset(str(field.get("name") or "") for field in fields
                         if isinstance(field, Mapping) and field.get("required") is True)
    if set(inputs) - allowed or required - set(inputs):
        raise ActionCertificationError("fixture hors schéma candidat")
    contract = ManagedActionContract(
        provider="composio", operation=operation, app=candidate.app,
        component_key=operation, component_version="1.0.0",
        provider_action=candidate.action, provider_version=candidate.version,
        effect=Effect.READ, allowed_inputs=allowed, required_inputs=required,
    )
    existing = ManagedActionCatalog.from_file(managed_path)
    if any(row.operation == operation or row.provider_action == candidate.action
           for row in existing.contracts("composio")):
        raise ActionCertificationError("contrat déjà présent ou opération occupée")
    provider = provider_factory(ManagedActionCatalog((*existing.contracts(), contract)))
    inspector = getattr(provider, "inspect_candidate_read", None)
    if not callable(inspector):
        raise ActionCertificationError("preuve live du contrat fournisseur absente")
    try:
        live = inspector(candidate.app, candidate.action, candidate.version)
    except Exception as exc:  # noqa: BLE001 - provider details remain private
        raise ActionCertificationError("contrat fournisseur live non certifiable") from exc
    if (
        not isinstance(live, Mapping)
        or str(live.get("schema_hash") or "") != str(raw.get("schema_hash") or "")
        or {str(field.get("name") or "") for field in live.get("inputs") or ()} != allowed
    ):
        raise ActionCertificationError("dérive du contrat fournisseur détectée")
    accounts = [row for row in provider.list_accounts(workspace_id, candidate.app)
                if row.get("healthy") is True]
    if len(accounts) != 1:
        raise ActionCertificationError("un compte de test sain et non ambigu est requis")
    output = provider.execute_action(
        workspace_id, contract.component_key, contract.component_version,
        str(accounts[0]["id"]), inputs,
    )
    output_type = "object" if isinstance(output, Mapping) else "array" if isinstance(output, list) else type(output).__name__
    rows = [
        {
            "provider": row.provider, "operation": row.operation, "app": row.app,
            "component_key": row.component_key, "component_version": row.component_version,
            "provider_action": row.provider_action, "provider_version": row.provider_version,
            "effect": row.effect.value, "allowed_inputs": sorted(row.allowed_inputs),
            "required_inputs": sorted(row.required_inputs),
            "required_any_of": [sorted(group) for group in row.required_any_of],
            "idempotent": row.idempotent, "delivery_semantics": row.delivery_semantics,
        }
        for row in (*existing.contracts(), contract)
    ]
    descriptor, temporary = tempfile.mkstemp(prefix=f".{managed_path.name}.", dir=managed_path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(temporary, managed_path)
        managed_path.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"certified": True, "operation": operation, "effect": "read",
            "output_shape": output_type}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--candidate-id", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--fixture", type=pathlib.Path, required=True)
    parser.add_argument("--candidates", type=pathlib.Path,
                        default=ROOT / "data/managed_action_candidates.json")
    parser.add_argument("--managed", type=pathlib.Path, required=True)
    parser.add_argument(
        "--certification-db", type=pathlib.Path,
        help="File tenant queue DB to close after the real read succeeds",
    )
    parser.add_argument("--approve-read-only", action="store_true")
    args = parser.parse_args()
    if not args.approve_read_only:
        raise SystemExit("--approve-read-only requis")
    fixture = _private_json(args.fixture)
    if not isinstance(fixture, Mapping):
        raise SystemExit("fixture invalide")
    import sys
    sys.path.insert(0, str(ROOT / "site"))
    from integrations.composio import ComposioProvider
    queue = None
    if args.certification_db is not None:
        from action_certification_store import ActionCertificationStore
        queue = ActionCertificationStore({
            "FLUXO_ACTION_CERTIFICATION_DB": str(args.certification_db),
        })
        queued = queue.list(args.workspace_id, candidate_ids={args.candidate_id})
        if len(queued) != 1 or queued[0]["state"] not in {
            "needs_read_fixture", "certification_failed",
        }:
            raise SystemExit("demande de certification absente de la file tenant")
    result = certify_read(
        workspace_id=args.workspace_id, candidate_id=args.candidate_id,
        operation=args.operation, inputs=fixture,
        candidates_path=args.candidates, managed_path=args.managed,
        provider_factory=lambda catalog: ComposioProvider.from_env(catalog=catalog),
    )
    if queue is not None:
        queue.finish(
            args.workspace_id, args.candidate_id, certified=True,
            operation=args.operation, output_shape=result["output_shape"],
        )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
