"""Controlled promotion of one managed OAuth write action.

Writes cannot be "sandboxed" generically: sending a message or inserting a
row has an external effect.  This module is therefore deliberately not part of
the normal planner loop.  It requires an operator-declared disposable
destination, performs exactly one real effect, replays the exact same graph
through an idempotency ledger, and only then persists the metadata-only action
contract.
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import tempfile
from typing import Any, Mapping

try:
    from .action_candidate_planner import CandidateActionCatalog, CandidateCatalogError
    from .action_certification import (ActionCertificationError, _raw_candidate,
                                       automatic_operation)
    from .automation_ir import AutomationIR, AutomationStep, Effect, StepKind
    from .certification_sandbox import (CertificationSandboxRegistry,
                                        run_sandbox_certification)
    from .managed_action_catalog import (ManagedActionCatalog, ManagedActionContract,
                                         ManagedCatalogError)
    from .managed_executor import ExecutionMode, ManagedGraphExecutor
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateActionCatalog, CandidateCatalogError
    from action_certification import ActionCertificationError, _raw_candidate, automatic_operation
    from automation_ir import AutomationIR, AutomationStep, Effect, StepKind
    from certification_sandbox import CertificationSandboxRegistry, run_sandbox_certification
    from managed_action_catalog import ManagedActionCatalog, ManagedActionContract, ManagedCatalogError
    from managed_executor import ExecutionMode, ManagedGraphExecutor


class WriteCertificationError(RuntimeError):
    """A controlled real-effect certification did not prove safe delivery."""


_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,80}$")
_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,80}$")


class _MemoryLedger:
    """One-process proof that the replay cannot call the provider twice."""

    def __init__(self) -> None:
        self._states: dict[tuple[str, str], str] = {}
        self._reservations: dict[str, tuple[str, str]] = {}

    def prepare(self, automation_id: str, key: str) -> str | None:
        pair = (str(automation_id), str(key))
        if pair in self._states:
            return None
        reservation = hashlib.sha256(
            f"{pair[0]}:{pair[1]}".encode("utf-8")
        ).hexdigest()
        self._states[pair] = "pending"
        self._reservations[reservation] = pair
        return reservation

    def settle(self, automation_id: str, reservation: str, *, succeeded: bool) -> None:
        pair = self._reservations.get(str(reservation))
        if pair is None or pair[0] != str(automation_id):
            raise WriteCertificationError("ledger de certification invalide")
        self._states[pair] = "sent" if succeeded else "failed"

    def status(self, automation_id: str, key: str) -> str | None:
        return self._states.get((str(automation_id), str(key)))


class _CountingProvider:
    """Delegate that counts calls without retaining inputs or provider outputs."""

    def __init__(self, provider: Any) -> None:
        self._provider = provider
        self.write_calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    def execute_action(self, *args: Any, **kwargs: Any) -> Any:
        self.write_calls += 1
        return self._provider.execute_action(*args, **kwargs)


def _destination(value: Mapping[str, Any]) -> dict[str, str]:
    """Validate operator metadata without accepting a resource identifier."""
    if not isinstance(value, Mapping) or set(value) != {"label", "input", "disposable", "authorized"}:
        raise WriteCertificationError("destination de test invalide")
    label, input_name = str(value.get("label") or ""), str(value.get("input") or "")
    if not _LABEL.fullmatch(label) or not _FIELD.fullmatch(input_name):
        raise WriteCertificationError("destination de test invalide")
    if value.get("disposable") is not True or value.get("authorized") is not True:
        raise WriteCertificationError("destination de test non autorisée")
    return {"label": label, "input": input_name}


def _write_contract(candidate: Any, raw: Mapping[str, Any], operation: str, semantics: str) -> ManagedActionContract:
    fields = raw.get("inputs")
    if not isinstance(fields, list):
        raise WriteCertificationError("schéma candidat invalide")
    allowed = frozenset(
        str(field.get("name") or "") for field in fields if isinstance(field, Mapping)
    )
    required = frozenset(
        str(field.get("name") or "") for field in fields
        if isinstance(field, Mapping) and field.get("required") is True
    )
    if not allowed or "" in allowed or not required <= allowed:
        raise WriteCertificationError("schéma candidat invalide")
    return ManagedActionContract(
        provider="composio", operation=operation, app=candidate.app,
        component_key=operation, component_version="1.0.0",
        provider_action=candidate.action, provider_version=candidate.version,
        effect=Effect.WRITE, allowed_inputs=allowed, required_inputs=required,
        idempotent=semantics == "idempotent", delivery_semantics=semantics,
        schema_hash=str(raw.get("schema_hash") or ""),
    )


def _validate_live_write(provider: Any, candidate: Any, raw: Mapping[str, Any]) -> None:
    inspector = getattr(provider, "inspect_candidate_action", None)
    if not callable(inspector):
        raise WriteCertificationError("preuve live du contrat d'écriture absente")
    try:
        live = inspector(
            candidate.app, candidate.action, candidate.version, expected_effect="write",
        )
    except Exception as exc:  # noqa: BLE001 - provider details remain private
        raise WriteCertificationError("contrat d'écriture live non certifiable") from exc
    expected_inputs = raw.get("inputs") or []
    if (
        not isinstance(live, Mapping)
        or str(live.get("app") or "") != str(candidate.app)
        or str(live.get("action") or "") != str(candidate.action)
        or str(live.get("version") or "") != str(candidate.version)
        or str(live.get("effect") or "") != "write"
        or str(live.get("schema_hash") or "") != str(raw.get("schema_hash") or "")
        or {str(field.get("name") or "") for field in live.get("inputs") or ()}
           != {str(field.get("name") or "") for field in expected_inputs if isinstance(field, Mapping)}
    ):
        raise WriteCertificationError("dérive du contrat d'écriture détectée")


def _persist_contract(path: pathlib.Path, catalog: ManagedActionCatalog, contract: ManagedActionContract) -> None:
    rows = [
        {
            "provider": row.provider, "operation": row.operation, "app": row.app,
            "component_key": row.component_key, "component_version": row.component_version,
            "provider_action": row.provider_action, "provider_version": row.provider_version,
            "effect": row.effect.value, "allowed_inputs": sorted(row.allowed_inputs),
            "required_inputs": sorted(row.required_inputs),
            "required_any_of": [sorted(group) for group in row.required_any_of],
            "idempotent": row.idempotent, "delivery_semantics": row.delivery_semantics,
            "semantic_contract": row.semantic_contract,
            "schema_hash": row.schema_hash,
        }
        for row in (*catalog.contracts(), contract)
    ]
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def certify_schema_bound_write(
    *, candidate_id: str, candidates_path: pathlib.Path,
    managed_path: pathlib.Path, provider_factory: Any,
    certification_store: Any | None = None,
) -> dict[str, Any]:
    """Promote one exact non-destructive write without performing its effect.

    The official live provider schema, action identity and conservative write
    classification are pinned globally. Production delivery remains at-most-once
    and provider execution revalidates the same schema immediately before the
    user's explicitly activated effect. Unknown and destructive actions cannot
    enter this path.
    """
    catalog = CandidateActionCatalog.from_file(candidates_path)
    candidate = catalog.require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    if candidate.provider != "composio" or candidate.effect != "write" \
            or not candidate.schema_hash:
        raise WriteCertificationError("écriture candidate non éligible")
    existing = ManagedActionCatalog.from_file(managed_path)
    present = next((
        row for row in existing.contracts("composio")
        if row.app == candidate.app
        and row.provider_action.upper() == candidate.action.upper()
        and row.provider_version == candidate.version
        and row.schema_hash == candidate.schema_hash
    ), None)
    if present is not None:
        return {
            "certified": True, "operation": present.operation,
            "effect": "write", "delivery_semantics": present.delivery_semantics,
            "proof": "schema_bound",
        }
    try:
        operation = automatic_operation(
            candidate_id=candidate_id, candidates_path=candidates_path,
            managed=existing,
        )
        contract = _write_contract(candidate, raw, operation, "at_most_once")
    except (ActionCertificationError, ManagedCatalogError) as exc:
        raise WriteCertificationError("contrat d'écriture local invalide") from exc
    provider = provider_factory(ManagedActionCatalog((*existing.contracts(), contract)))
    _validate_live_write(provider, candidate, raw)
    _persist_contract(managed_path, existing, contract)
    if certification_store is not None:
        certification_store.register_global_proof(
            candidate, operation=operation, delivery_semantics="at_most_once",
            schema_bound=True,
        )
    return {
        "certified": True, "operation": operation, "effect": "write",
        "delivery_semantics": "at_most_once", "proof": "schema_bound",
    }


def certify_sandboxed_action(
    *, candidate_id: str, candidates_path: pathlib.Path,
    managed_path: pathlib.Path, sandbox_registry: CertificationSandboxRegistry,
    sandbox_session_factory: Any, certification_store: Any | None = None,
) -> dict[str, Any]:
    """Certify a write or observe a destructive action in an isolated sandbox.

    Official provider sandboxes are selected ahead of behavioral sandboxes by
    the registry.  Both routes must prove exact schema parity, ownership of a
    disposable fixture, the expected state transition, replay safety and
    cleanup.  Destructive evidence never creates production execution authority.
    """
    candidates = CandidateActionCatalog.from_file(candidates_path)
    candidate = candidates.require(candidate_id)
    if candidate.provider != "composio" or candidate.effect not in {"write", "destructive"}:
        raise WriteCertificationError("action sandbox non éligible")
    raw = _raw_candidate(candidates_path, candidate_id)
    if str(raw.get("schema_hash") or "") != candidate.schema_hash:
        raise WriteCertificationError("empreinte candidate incohérente")
    existing = ManagedActionCatalog.from_file(managed_path)
    try:
        operation = automatic_operation(
            candidate_id=candidate_id, candidates_path=candidates_path, managed=existing,
        )
        evidence = run_sandbox_certification(
            candidate, registry=sandbox_registry,
            session_factory=sandbox_session_factory,
        )
    except (ActionCertificationError, ManagedCatalogError, RuntimeError) as exc:
        raise WriteCertificationError("preuve de sandbox invalide") from exc

    if candidate.effect == "write":
        if any(
            row.provider_action.upper() == candidate.action.upper()
            for row in existing.contracts("composio")
        ):
            raise WriteCertificationError("contrat déjà présent")
        contract = _write_contract(candidate, raw, operation, "at_most_once")
        _persist_contract(managed_path, existing, contract)
    if certification_store is not None:
        certification_store.register_global_proof(
            candidate, operation=operation,
            delivery_semantics="at_most_once" if candidate.effect == "write" else None,
            replay_verified=True,
            proof_environment=str(evidence["proof_environment"]),
            target_ownership_verified=True, cleanup_verified=True,
        )
    return {
        "certified": True,
        "operation": operation,
        "effect": candidate.effect,
        "proof_environment": evidence["proof_environment"],
        "target_ownership_verified": True,
        "cleanup_verified": True,
        "replay_verified": True,
        "execution_authority": candidate.effect != "destructive",
    }


def certify_write(
    *, workspace_id: str, candidate_id: str, inputs: Mapping[str, Any],
    destination: Mapping[str, Any], delivery_semantics: str,
    candidates_path: pathlib.Path, managed_path: pathlib.Path, provider_factory: Any,
    certification_store: Any | None = None,
) -> dict[str, Any]:
    """Make one authorised fixture write, replay safely, then promote its contract.

    The caller owns the test destination and supplies its real value in
    ``inputs``.  That value is used only in memory for the two runs and is never
    returned, logged, queued, or written to the manifest.
    """
    semantics = str(delivery_semantics or "").strip().lower()
    if semantics not in {"idempotent", "at_most_once"}:
        raise WriteCertificationError("sémantique de livraison invalide")
    fixture = _destination(destination)
    catalog = CandidateActionCatalog.from_file(candidates_path)
    candidate = catalog.require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    if candidate.provider != "composio" or candidate.effect != "write":
        raise WriteCertificationError("seules les écritures candidates sont certifiables")
    if fixture["input"] not in inputs:
        raise WriteCertificationError("la destination de test n'est pas ciblée par l'écriture")
    existing = ManagedActionCatalog.from_file(managed_path)
    if any(row.provider_action == candidate.action or row.operation == candidate.key for row in existing.contracts("composio")):
        raise WriteCertificationError("contrat déjà présent")
    try:
        operation = automatic_operation(
            candidate_id=candidate_id, candidates_path=candidates_path, managed=existing,
        )
        contract = _write_contract(candidate, raw, operation, semantics)
    except (ActionCertificationError, ManagedCatalogError) as exc:
        raise WriteCertificationError("contrat d'écriture local invalide") from exc
    if set(inputs) - contract.allowed_inputs or contract.required_inputs - set(inputs):
        raise WriteCertificationError("fixture hors schéma candidat")
    provider = provider_factory(ManagedActionCatalog((*existing.contracts(), contract)))
    _validate_live_write(provider, candidate, raw)
    accounts = [row for row in provider.list_accounts(workspace_id, candidate.app)
                if row.get("healthy") is True]
    if len(accounts) != 1:
        raise WriteCertificationError("un compte de test sain et non ambigu est requis")
    account_ref = str(accounts[0].get("id") or "")
    if not account_ref:
        raise WriteCertificationError("compte de test invalide")
    marker = hashlib.sha256(candidate.key.encode("utf-8")).hexdigest()[:20]
    automation = AutomationIR(
        build_id=f"write-cert-{marker}",
        steps=(AutomationStep(
            step_id="fixture_write", kind=StepKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, provider="composio", component_key=contract.component_key,
            component_version=contract.component_version, account_ref=account_ref,
            inputs=contract.validate_inputs(inputs),
            idempotency_key=f"fixture-{marker}",
        ),),
    )
    counted = _CountingProvider(provider)
    ledger = _MemoryLedger()
    executor = ManagedGraphExecutor(
        {"composio": counted}, workspace_id=workspace_id,
        automation_id=automation.build_id, mode=ExecutionMode.PRODUCTION, ledger=ledger,
    )
    first = executor.execute(automation)
    second = executor.execute(automation)
    if first.status != "succeeded" or second.status != "succeeded" or counted.write_calls != 1:
        raise WriteCertificationError("écriture de test ou rejeu anti-doublon non prouvé")
    _persist_contract(managed_path, existing, contract)
    if certification_store is not None:
        certification_store.finish_write(
            workspace_id, candidate_id, operation=operation, delivery_semantics=semantics,
        )
    return {
        "certified": True, "operation": operation, "effect": "write",
        "delivery_semantics": semantics, "fixture_label": fixture["label"],
        "replay_provider_writes": 0,
    }
