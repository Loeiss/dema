"""Reviewed Pipedream action contracts for Fluxo's first production slice.

The registry is intentionally code-owned and tiny.  Discovery may tell an
operator that a newer component exists, but it never grants execution rights.
Only the exact component versions and property shapes below can cross the
provider boundary.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
from typing import Any, Mapping

try:
    from .automation_ir import Effect
except ImportError:  # pragma: no cover - legacy flat imports
    from automation_ir import Effect


class ActionCatalogError(ValueError):
    """Raised when a logical operation does not match a reviewed contract."""


_OPERATION_RE = re.compile(r"^[a-z][a-z0-9_.-]{2,99}$")
_PROP_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,99}$")


@dataclass(frozen=True)
class ActionContract:
    """One exact provider action reviewed for a bounded business operation."""

    operation: str
    app: str
    app_prop: str
    component_key: str
    component_version: str
    effect: Effect
    allowed_props: frozenset[str]
    required_props: frozenset[str]
    destructive_hint: bool

    def __post_init__(self) -> None:
        if not _OPERATION_RE.fullmatch(self.operation):
            raise ActionCatalogError("operation invalide")
        if not _OPERATION_RE.fullmatch(self.app):
            raise ActionCatalogError("app invalide")
        if not _PROP_RE.fullmatch(self.app_prop):
            raise ActionCatalogError("app_prop invalide")
        if not self.component_key or not self.component_version:
            raise ActionCatalogError("composant non versionne")
        object.__setattr__(self, "effect", Effect(self.effect))
        allowed = frozenset(str(value) for value in self.allowed_props)
        required = frozenset(str(value) for value in self.required_props)
        if not all(_PROP_RE.fullmatch(value) or value == "_dynamic_props_id"
                   for value in allowed | required):
            raise ActionCatalogError("propriete invalide")
        if not required <= allowed:
            raise ActionCatalogError("proprietes requises hors contrat")
        object.__setattr__(self, "allowed_props", allowed)
        object.__setattr__(self, "required_props", required)

    @property
    def action_contract(self) -> tuple[str, str]:
        """Return the exact component certificate used by the runtime router."""
        return self.component_key, self.component_version

    def validate_provider_inputs(self, inputs: Mapping[str, Any]) -> dict[str, Any]:
        """Detach JSON input and reject every undeclared/missing provider prop."""
        if not isinstance(inputs, Mapping):
            raise ActionCatalogError("inputs doit etre un objet")
        unknown = set(inputs) - self.allowed_props
        missing = self.required_props - set(inputs)
        if unknown:
            raise ActionCatalogError("propriete provider non autorisee")
        if missing:
            raise ActionCatalogError("propriete provider requise absente")
        try:
            detached = json.loads(json.dumps(dict(inputs), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ActionCatalogError("inputs provider non JSON") from exc
        return detached


_CONTRACTS = (
    ActionContract(
        operation="hubspot.search_called_contacts",
        app="hubspot",
        app_prop="hubspot",
        component_key="hubspot-search-crm",
        component_version="1.1.11",
        effect=Effect.READ,
        allowed_props=frozenset({
            "objectType", "exactMatch", "createIfNotFound", "offset",
            "searchProperty", "searchValue", "additionalProperties",
            "_dynamic_props_id",
        }),
        required_props=frozenset({
            "objectType", "exactMatch", "createIfNotFound", "offset",
            "searchProperty", "searchValue", "_dynamic_props_id",
        }),
        destructive_hint=False,
    ),
    ActionContract(
        operation="google_sheets.upsert_called_contact",
        app="google_sheets",
        app_prop="googleSheets",
        component_key="google_sheets-upsert-row",
        component_version="0.1.20",
        effect=Effect.WRITE,
        allowed_props=frozenset({
            "drive", "sheetId", "worksheetId", "insert", "column", "value", "updates",
        }),
        required_props=frozenset({
            "sheetId", "worksheetId", "insert", "column", "value", "updates",
        }),
        destructive_hint=True,
    ),
    ActionContract(
        operation="gmail.send_called_contacts_summary",
        app="gmail",
        app_prop="gmail",
        component_key="gmail-send-email",
        component_version="0.3.2",
        effect=Effect.WRITE,
        allowed_props=frozenset({"to", "subject", "body", "bodyType", "fromName"}),
        required_props=frozenset({"to", "subject", "body", "bodyType"}),
        destructive_hint=False,
    ),
)

ACTION_CATALOG = {contract.operation: contract for contract in _CONTRACTS}


def action_contract(operation: str) -> ActionContract:
    """Return one reviewed operation or fail closed."""
    try:
        return ACTION_CATALOG[str(operation)]
    except KeyError as exc:
        raise ActionCatalogError("operation Pipedream non certifiee") from exc


def action_contracts_by_effect(effect: Effect | str) -> frozenset[tuple[str, str]]:
    """Return exact certificates for the requested audited effect."""
    normalized = Effect(effect)
    return frozenset(
        contract.action_contract for contract in _CONTRACTS
        if contract.effect is normalized
    )


def public_catalog() -> list[dict[str, str]]:
    """Expose names and effects only, never provider props or account handles."""
    return [
        {
            "operation": contract.operation,
            "app": contract.app,
            "effect": contract.effect.value,
        }
        for contract in _CONTRACTS
    ]
