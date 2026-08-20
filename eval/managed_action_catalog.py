"""Reviewed action contracts for managed OAuth providers.

The catalog is an operator-owned trust boundary. Provider discovery can help an
operator author a contract, but it can never make an action executable by
itself. This keeps generated workflows from turning an arbitrary provider tool
into an authorised side effect.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import pathlib
import re
import stat
from typing import Any, Iterable, Mapping

try:
    from .automation_ir import Effect
    from .semantic_contracts import SemanticContractError, normalize_read_semantic_contract
except ImportError:  # pragma: no cover
    from automation_ir import Effect
    from semantic_contracts import SemanticContractError, normalize_read_semantic_contract


class ManagedCatalogError(ValueError):
    """Raised when an action certificate is absent or malformed."""


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,180}$")
_VERSION = re.compile(r"^(?:\d+(?:\.\d+){1,3}(?:-[0-9A-Za-z.-]+)?|\d{8}_\d{2})$")
_PROVIDERS = {"composio", "oomol", "pipedream"}
_DELIVERY_SEMANTICS = {"none", "idempotent", "at_most_once"}
_SCHEMA_HASH = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True)
class ManagedActionContract:
    """Exact provider action and reviewed input/effect contract."""

    provider: str
    operation: str
    app: str
    component_key: str
    component_version: str
    provider_action: str
    provider_version: str
    effect: Effect
    allowed_inputs: frozenset[str]
    required_inputs: frozenset[str]
    required_any_of: tuple[frozenset[str], ...] = ()
    idempotent: bool = False
    delivery_semantics: str = "none"
    semantic_contract: Mapping[str, Any] | None = None
    schema_hash: str = ""

    def __post_init__(self) -> None:
        provider = str(self.provider).lower()
        if provider not in _PROVIDERS:
            raise ManagedCatalogError("provider non supporté")
        for name in ("operation", "app", "component_key", "provider_action"):
            if not _ID.fullmatch(str(getattr(self, name))):
                raise ManagedCatalogError(f"{name} invalide")
        if not _VERSION.fullmatch(str(self.component_version)):
            raise ManagedCatalogError("component_version non épinglée")
        if not str(self.provider_version).strip() or str(self.provider_version).lower() == "latest":
            raise ManagedCatalogError("provider_version non épinglée")
        object.__setattr__(self, "provider", provider)
        object.__setattr__(self, "effect", Effect(self.effect))
        allowed = frozenset(str(value) for value in self.allowed_inputs)
        required = frozenset(str(value) for value in self.required_inputs)
        if not required <= allowed or any(not _ID.fullmatch(value) for value in allowed):
            raise ManagedCatalogError("contrat d'inputs invalide")
        object.__setattr__(self, "allowed_inputs", allowed)
        object.__setattr__(self, "required_inputs", required)
        alternatives = tuple(frozenset(str(value) for value in group)
                             for group in self.required_any_of)
        if any(not group or not group <= allowed for group in alternatives):
            raise ManagedCatalogError("alternatives d'inputs invalides")
        object.__setattr__(self, "required_any_of", alternatives)
        semantics = str(self.delivery_semantics or "none").strip().lower()
        if self.idempotent:
            if semantics not in {"none", "idempotent"}:
                raise ManagedCatalogError("sémantique de livraison contradictoire")
            semantics = "idempotent"
        if semantics not in _DELIVERY_SEMANTICS:
            raise ManagedCatalogError("sémantique de livraison invalide")
        if self.effect is not Effect.WRITE and semantics != "none":
            raise ManagedCatalogError("sémantique de livraison réservée aux écritures")
        object.__setattr__(self, "delivery_semantics", semantics)
        schema_hash = str(self.schema_hash or "").lower()
        if schema_hash and not _SCHEMA_HASH.fullmatch(schema_hash):
            raise ManagedCatalogError("empreinte de schéma invalide")
        object.__setattr__(self, "schema_hash", schema_hash)
        try:
            semantic = normalize_read_semantic_contract(self.semantic_contract)
        except SemanticContractError as exc:
            raise ManagedCatalogError("contrat sémantique invalide") from exc
        if semantic and self.effect is not Effect.READ:
            raise ManagedCatalogError("contrat sémantique réservé aux lectures")
        object.__setattr__(self, "semantic_contract", semantic)

    @property
    def write_delivery_semantics(self) -> str:
        """Return the reviewed retry contract for a write action."""
        return self.delivery_semantics

    def validate_inputs(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        """Detach JSON values and reject unknown or missing arguments."""
        unknown = set(inputs) - self.allowed_inputs
        missing = self.required_inputs - set(inputs)
        if unknown or missing:
            raise ManagedCatalogError("arguments hors contrat")
        if self.required_any_of and not any(group <= set(inputs) for group in self.required_any_of):
            raise ManagedCatalogError("une alternative d'arguments est requise")
        try:
            return json.loads(json.dumps(dict(inputs), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ManagedCatalogError("arguments non JSON") from exc


class ManagedActionCatalog:
    """Immutable lookup table keyed by provider and portable component."""

    def __init__(self, contracts: Iterable[ManagedActionContract] = ()) -> None:
        indexed: dict[tuple[str, str, str], ManagedActionContract] = {}
        for contract in contracts:
            key = (contract.provider, contract.component_key, contract.component_version)
            if key in indexed:
                raise ManagedCatalogError("contrat dupliqué")
            indexed[key] = contract
        self._contracts = indexed

    def require(self, provider: str, component_key: str, component_version: str) -> ManagedActionContract:
        """Return an exact reviewed contract or fail closed."""
        try:
            return self._contracts[(str(provider), str(component_key), str(component_version))]
        except KeyError as exc:
            raise ManagedCatalogError("action managée non certifiée") from exc

    def __len__(self) -> int:
        return len(self._contracts)

    def contracts(self, provider: str | None = None) -> tuple[ManagedActionContract, ...]:
        """Return reviewed contracts in deterministic order."""
        provider_id = str(provider or "").strip().lower()
        rows = [contract for contract in self._contracts.values()
                if not provider_id or contract.provider == provider_id]
        return tuple(sorted(rows, key=lambda item: (
            item.provider, item.operation, item.component_key, item.component_version,
        )))

    def require_operation(self, provider: str, operation: str) -> ManagedActionContract:
        """Resolve one portable operation without exposing provider tool slugs."""
        matches = [contract for contract in self.contracts(provider)
                   if contract.operation == str(operation)]
        if len(matches) != 1:
            raise ManagedCatalogError("opération managée absente ou ambiguë")
        return matches[0]

    @classmethod
    def from_file(cls, path: str | pathlib.Path) -> "ManagedActionCatalog":
        """Load a private operator-reviewed JSON manifest.

        Production manifests may contain business topology, so group/world
        readable files and symlinks are rejected.
        """
        target = pathlib.Path(path)
        if target.is_symlink() or not target.is_file():
            raise ManagedCatalogError("manifeste invalide")
        mode = stat.S_IMODE(target.stat().st_mode)
        if mode & 0o077:
            raise ManagedCatalogError("manifeste doit être en mode 0600")
        raw = json.loads(target.read_text(encoding="utf-8"))
        # Contracts are promoted on demand, not materialized eagerly, but the
        # global catalog must eventually accommodate the long tail.
        if not isinstance(raw, list) or len(raw) > 50_000:
            raise ManagedCatalogError("manifeste invalide")
        contracts = []
        for row in raw:
            if not isinstance(row, Mapping):
                raise ManagedCatalogError("entrée de manifeste invalide")
            contracts.append(ManagedActionContract(
                provider=row.get("provider", ""), operation=row.get("operation", ""),
                app=row.get("app", ""), component_key=row.get("component_key", ""),
                component_version=row.get("component_version", ""),
                provider_action=row.get("provider_action", ""),
                provider_version=row.get("provider_version", ""),
                effect=Effect(row.get("effect", "")),
                allowed_inputs=frozenset(row.get("allowed_inputs") or ()),
                required_inputs=frozenset(row.get("required_inputs") or ()),
                required_any_of=tuple(
                    frozenset(group) for group in (row.get("required_any_of") or ())
                ),
                idempotent=row.get("idempotent") is True,
                delivery_semantics=row.get("delivery_semantics") or "none",
                semantic_contract=row.get("semantic_contract"),
                schema_hash=row.get("schema_hash") or "",
            ))
        return cls(contracts)
