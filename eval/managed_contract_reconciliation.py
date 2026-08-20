"""Reconcile certified Composio contracts without repeating business effects.

Certification is global and schema-bound.  A provider toolkit version may be
advanced only when the old and new live definitions have the same complete
input/output schema hash and effect.  Once that proof exists, later tenants and
later version labels with the same schema can reuse it; provider execution still
revalidates the exact live schema immediately before every action.
"""
from __future__ import annotations

from dataclasses import replace
import json
import os
import pathlib
import stat
import tempfile
from typing import Any, Iterable, Mapping

try:
    from .action_candidate_planner import CandidateAction, CandidateCatalogError
    from .managed_action_catalog import (ManagedActionCatalog, ManagedActionContract,
                                         ManagedCatalogError)
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateAction, CandidateCatalogError
    from managed_action_catalog import (ManagedActionCatalog, ManagedActionContract,
                                        ManagedCatalogError)


class ManagedContractReconciliationError(RuntimeError):
    """A version migration could not prove exact compatibility."""


def _canonical_app(value: str) -> str:
    return {
        "google_drive": "googledrive",
        "google_sheets": "googlesheets",
    }.get(str(value).lower(), str(value).lower())


def _private_candidate_rows(path: pathlib.Path) -> tuple[tuple[CandidateAction, Mapping[str, Any]], ...]:
    source = pathlib.Path(path)
    if source.is_symlink() or not source.is_file() \
            or stat.S_IMODE(source.stat().st_mode) & 0o077:
        raise ManagedContractReconciliationError("catalogue candidat privé 0600 requis")
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManagedContractReconciliationError("catalogue candidat invalide") from exc
    raw_rows = payload.get("candidates") if isinstance(payload, Mapping) else None
    if not isinstance(raw_rows, list) or len(raw_rows) > 50_000:
        raise ManagedContractReconciliationError("catalogue candidat invalide")
    rows: list[tuple[CandidateAction, Mapping[str, Any]]] = []
    try:
        for raw in raw_rows:
            if isinstance(raw, Mapping):
                rows.append((CandidateAction.from_mapping(raw), raw))
    except CandidateCatalogError as exc:
        raise ManagedContractReconciliationError("catalogue candidat invalide") from exc
    return tuple(rows)


def _candidate_index(
    rows: Iterable[tuple[CandidateAction, Mapping[str, Any]]],
) -> dict[tuple[str, str, str], tuple[CandidateAction, Mapping[str, Any]]]:
    result: dict[tuple[str, str, str], tuple[CandidateAction, Mapping[str, Any]]] = {}
    for candidate, raw in rows:
        key = (
            candidate.provider.lower(), _canonical_app(candidate.app),
            candidate.action.upper(),
        )
        # The snapshot is latest-only. Fail closed if a malformed snapshot ever
        # contains multiple versions for one action instead of picking one.
        if key in result and result[key][0].version != candidate.version:
            raise ManagedContractReconciliationError("version candidate ambiguë")
        result[key] = (candidate, raw)
    return result


def _metadata_matches_contract(
    metadata: Mapping[str, Any], contract: ManagedActionContract, *, version: str,
    require_strict_read: bool = False,
) -> bool:
    inputs = tuple(metadata.get("inputs") or ())
    live_names = {
        str(field.get("name") or "") for field in inputs if isinstance(field, Mapping)
    }
    live_required = {
        str(field.get("name") or "") for field in inputs
        if isinstance(field, Mapping) and field.get("required") is True
    }
    return (
        str(metadata.get("action") or "").upper() == contract.provider_action.upper()
        and _canonical_app(str(metadata.get("app") or "")) == _canonical_app(contract.app)
        and str(metadata.get("version") or "") == str(version)
        and str(metadata.get("effect") or "") == contract.effect.value
        and (not require_strict_read or contract.effect.value != "read"
             or metadata.get("strict_read") is True)
        and contract.allowed_inputs <= live_names
        and live_required <= contract.required_inputs
    )


def _row(contract: ManagedActionContract) -> dict[str, Any]:
    return {
        "provider": contract.provider,
        "operation": contract.operation,
        "app": contract.app,
        "component_key": contract.component_key,
        "component_version": contract.component_version,
        "provider_action": contract.provider_action,
        "provider_version": contract.provider_version,
        "effect": contract.effect.value,
        "allowed_inputs": sorted(contract.allowed_inputs),
        "required_inputs": sorted(contract.required_inputs),
        "required_any_of": [sorted(group) for group in contract.required_any_of],
        "idempotent": contract.idempotent,
        "delivery_semantics": contract.delivery_semantics,
        "semantic_contract": contract.semantic_contract,
        "schema_hash": contract.schema_hash,
    }


def persist_catalog(path: pathlib.Path, contracts: Iterable[ManagedActionContract]) -> None:
    """Atomically persist a complete private managed catalog."""
    target = pathlib.Path(path)
    if target.is_symlink() or not target.is_file() \
            or stat.S_IMODE(target.stat().st_mode) & 0o077:
        raise ManagedContractReconciliationError("manifeste privé 0600 requis")
    catalog = ManagedActionCatalog(tuple(contracts))
    descriptor, temporary = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump([_row(row) for row in catalog.contracts()], handle,
                      ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
        target.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def reuse_global_proof(
    *, candidate: CandidateAction, candidates_path: pathlib.Path,
    managed_path: pathlib.Path, certification_store: Any,
) -> ManagedActionContract | None:
    """Materialize a globally proven schema under its current version label."""
    proof = certification_store.global_proof(candidate)
    if proof is None or not candidate.schema_hash \
            or str(proof.get("schema_hash") or "") != candidate.schema_hash \
            or str(proof.get("state") or "") not in {
                "certified_read", "certified_write", "schema_bound_write",
            }:
        return None
    rows = _candidate_index(_private_candidate_rows(candidates_path))
    indexed = rows.get((
        candidate.provider.lower(), _canonical_app(candidate.app), candidate.action.upper(),
    ))
    if indexed is None or indexed[0].version != candidate.version \
            or indexed[0].schema_hash != candidate.schema_hash:
        return None
    managed = ManagedActionCatalog.from_file(managed_path)
    operation = str(proof.get("certified_operation") or "")
    try:
        source = managed.require_operation(candidate.provider, operation)
    except ManagedCatalogError:
        return None
    if (
        source.provider_action.upper() != candidate.action.upper()
        or _canonical_app(source.app) != _canonical_app(candidate.app)
        or source.effect.value != candidate.effect
        or source.schema_hash != candidate.schema_hash
    ):
        return None
    if source.provider_version == candidate.version:
        return source
    promoted = replace(source, provider_version=candidate.version)
    contracts = [
        promoted if row.provider == source.provider
        and row.component_key == source.component_key
        and row.component_version == source.component_version else row
        for row in managed.contracts()
    ]
    persist_catalog(managed_path, contracts)
    return promoted


def reconcile_managed_versions(
    *, candidates_path: pathlib.Path, managed_path: pathlib.Path,
    provider_factory: Any, certification_store: Any | None = None,
    apply: bool = False, maximum: int = 500,
) -> dict[str, Any]:
    """Prove and optionally apply exact schema-equivalent version migrations."""
    if not 1 <= int(maximum) <= 500:
        raise ManagedContractReconciliationError("limite de réconciliation invalide")
    candidates = _candidate_index(_private_candidate_rows(candidates_path))
    managed = ManagedActionCatalog.from_file(managed_path)
    provider = provider_factory(managed)
    inspector = getattr(provider, "inspect_candidate_schema", None)
    if not callable(inspector):
        inspector = provider.inspect_candidate_action
    replacements: dict[tuple[str, str, str], ManagedActionContract] = {}
    proven: list[tuple[CandidateAction, ManagedActionContract]] = []
    summary = {
        "checked": 0, "compatible": 0, "updated": 0, "already_current": 0,
        "missing_candidate": 0, "incompatible": 0, "unavailable": 0,
        "operations": [], "missing_candidate_operations": [],
        "incompatible_operations": [], "unavailable_operations": [],
        "current_unavailable_operations": [], "previous_unavailable_operations": [],
        "safe_read_forward": 0, "safe_read_forward_operations": [],
    }
    for contract in managed.contracts("composio")[:int(maximum)]:
        indexed = candidates.get((
            contract.provider, _canonical_app(contract.app),
            contract.provider_action.upper(),
        ))
        if indexed is None:
            summary["missing_candidate"] += 1
            summary["missing_candidate_operations"].append(contract.operation)
            continue
        candidate, raw = indexed
        summary["checked"] += 1
        if candidate.effect != contract.effect.value or not candidate.schema_hash:
            summary["incompatible"] += 1
            summary["incompatible_operations"].append(contract.operation)
            continue
        try:
            current = inspector(
                contract.app, contract.provider_action, candidate.version,
                expected_effect=contract.effect.value,
            )
        except Exception:  # noqa: BLE001 - aggregate only, provider detail stays private
            summary["unavailable"] += 1
            summary["unavailable_operations"].append(contract.operation)
            summary["current_unavailable_operations"].append(contract.operation)
            continue
        raw_hash = str(raw.get("schema_hash") or "")
        if (not _metadata_matches_contract(current, contract, version=candidate.version)
                or str(current.get("schema_hash") or "") != raw_hash):
            summary["incompatible"] += 1
            summary["incompatible_operations"].append(contract.operation)
            continue
        if contract.schema_hash:
            old_hash = contract.schema_hash
        elif contract.provider_version == candidate.version:
            old_hash = raw_hash
        else:
            try:
                previous = inspector(
                    contract.app, contract.provider_action, contract.provider_version,
                    expected_effect=contract.effect.value,
                )
            except Exception:  # noqa: BLE001 - aggregate only
                if contract.effect.value == "read":
                    # The previous provider version may have been retired from
                    # the metadata API. Advancing an already reviewed exact read
                    # remains fail-closed: the current full schema is pinned and
                    # every execution validates it before a side-effect-free call.
                    old_hash = raw_hash
                    summary["safe_read_forward"] += 1
                    summary["safe_read_forward_operations"].append(contract.operation)
                else:
                    summary["unavailable"] += 1
                    summary["unavailable_operations"].append(contract.operation)
                    summary["previous_unavailable_operations"].append(contract.operation)
                    continue
            else:
                if not _metadata_matches_contract(
                    previous, contract, version=contract.provider_version,
                ):
                    summary["incompatible"] += 1
                    summary["incompatible_operations"].append(contract.operation)
                    continue
                old_hash = str(previous.get("schema_hash") or "")
        if not old_hash or old_hash != raw_hash:
            summary["incompatible"] += 1
            summary["incompatible_operations"].append(contract.operation)
            continue
        if contract.effect.value == "write" \
                and contract.delivery_semantics not in {"idempotent", "at_most_once"}:
            summary["incompatible"] += 1
            summary["incompatible_operations"].append(contract.operation)
            continue
        updated = replace(
            contract, provider_version=candidate.version, schema_hash=raw_hash,
        )
        summary["compatible"] += 1
        if contract.provider_version == candidate.version and contract.schema_hash == raw_hash:
            summary["already_current"] += 1
        else:
            summary["operations"].append(contract.operation)
            replacements[(
                contract.provider, contract.component_key, contract.component_version,
            )] = updated
        proven.append((candidate, updated))
    if apply and (replacements or proven):
        contracts = [
            replacements.get((row.provider, row.component_key, row.component_version), row)
            for row in managed.contracts()
        ]
        if replacements:
            persist_catalog(managed_path, contracts)
            summary["updated"] = len(replacements)
        if certification_store is not None:
            for candidate, contract in proven:
                if contract.effect.value == "read":
                    certification_store.register_global_proof(
                        candidate, operation=contract.operation, output_shape="object",
                        proof_environment="schema_only",
                    )
                else:
                    certification_store.register_global_proof(
                        candidate, operation=contract.operation,
                        delivery_semantics=contract.delivery_semantics,
                        schema_bound=True, proof_environment="schema_only",
                    )
    for key in (
        "operations", "missing_candidate_operations",
        "incompatible_operations", "unavailable_operations",
        "current_unavailable_operations", "previous_unavailable_operations",
        "safe_read_forward_operations",
    ):
        summary[key] = sorted(summary[key])
    return summary
