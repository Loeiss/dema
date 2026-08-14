"""Small, explicit semantic contracts for managed read actions.

Provider schemas prove that an API endpoint can be called.  They do not prove
that its response can serve the business step the planner selected.  This
module adds a deliberately conservative second check: shape, collection versus
object semantics, identity fields where the action promises an entity list and
the fact that pagination was bounded.  It never retains values from a tenant.
"""
from __future__ import annotations

from collections.abc import Mapping
import re
from typing import Any


class SemanticContractError(ValueError):
    """Raised when a provider response cannot fulfil a reviewed read contract."""


_FIELD = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,63}$")
_COLLECTION_WORDS = frozenset({"list", "search", "find", "browse", "enumerate"})
_ENTITY_FIELDS = {
    "channel": ("id", "name"),
    "contact": ("id",),
    "company": ("id",),
    "deal": ("id",),
    "issue": ("id",),
    "team": ("id", "name"),
    "project": ("id", "name"),
    "repository": ("id", "name"),
    "file": ("id", "name"),
    "folder": ("id", "name"),
    "page": ("id",),
    "database": ("id",),
    "record": ("id",),
    "task": ("id",),
    "thread": ("id",),
    "message": ("id",),
}
_PAGINATION_FIELDS = frozenset({
    "first", "limit", "maxrecords", "max_results", "maxresults", "page_size",
    "pagesize", "per_page", "perpage", "top",
})


def _tokens(value: str) -> set[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(value or "").lower())
    return set(re.findall(r"[a-z0-9]+", text))


def normalize_read_semantic_contract(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate persisted metadata-only semantic requirements.

    The contract deliberately contains only field *names* and booleans.  It may
    safely live in the reviewed action manifest and can never encode a customer
    value, a resource id or a secret.
    """
    if value in (None, {}):
        return {}
    if not isinstance(value, Mapping):
        raise SemanticContractError("contrat sémantique invalide")
    allowed = {"version", "mode", "entity_fields", "pagination_bounded"}
    if set(value) - allowed or value.get("version") != 1:
        raise SemanticContractError("contrat sémantique invalide")
    mode = str(value.get("mode") or "")
    if mode not in {"collection", "object", "any"}:
        raise SemanticContractError("mode sémantique invalide")
    fields = value.get("entity_fields") or []
    if (not isinstance(fields, (list, tuple)) or len(fields) > 8
            or any(not isinstance(item, str) or not _FIELD.fullmatch(item) for item in fields)
            or len(set(fields)) != len(fields)):
        raise SemanticContractError("champs sémantiques invalides")
    paginated = value.get("pagination_bounded")
    if not isinstance(paginated, bool):
        raise SemanticContractError("pagination sémantique invalide")
    return {
        "version": 1, "mode": mode, "entity_fields": list(fields),
        "pagination_bounded": paginated,
    }


def derive_read_semantic_contract(
    provider_action: str, inputs: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
) -> dict[str, Any]:
    """Derive a conservative contract from a reviewed provider action schema."""
    tokens = _tokens(provider_action)
    collection = bool(tokens & _COLLECTION_WORDS)
    # A candidate action name is not enough to promise a concrete field layout:
    # providers frequently wrap the same entity differently.  Field requirements
    # are therefore added only by a reviewed, explicit ``semantic_contract`` in
    # the managed catalogue.  The inferred contract still proves that the shape
    # (collection/object) and the bounded pagination are usable.
    entity_fields: tuple[str, ...] = ()
    normalized_inputs = {
        re.sub(r"[^a-z0-9]+", "", str(row.get("name") or "").lower())
        for row in inputs if isinstance(row, Mapping)
    }
    return normalize_read_semantic_contract({
        "version": 1,
        "mode": "collection" if collection else "object",
        "entity_fields": list(entity_fields),
        "pagination_bounded": bool(normalized_inputs & _PAGINATION_FIELDS),
    })


def _collection(value: Any) -> list[Any] | None:
    if isinstance(value, list):
        return value
    if not isinstance(value, Mapping):
        return None
    # Provider adapters vary between ``items``, ``results``, ``data`` and a
    # domain name such as ``channels``.  A single direct collection is enough;
    # several candidates are deliberately ambiguous and fail closed.
    rows = [child for child in value.values() if isinstance(child, list)]
    return rows[0] if len(rows) == 1 else None


def validate_read_semantics(output: Any, contract: Mapping[str, Any] | None) -> dict[str, Any]:
    """Validate a runtime response without returning any response values."""
    normalized = normalize_read_semantic_contract(contract)
    if not normalized:
        return {"semantic_status": "not_required", "semantic_score": 0}
    mode = normalized["mode"]
    rows = _collection(output) if mode == "collection" else None
    if mode == "collection" and rows is None:
        raise SemanticContractError("sortie métier attendue sous forme de liste")
    if mode == "object" and output is not None and not isinstance(output, Mapping):
        raise SemanticContractError("sortie métier attendue sous forme d'objet")
    # Empty results are a valid, useful proof for a bounded query.  Identity
    # checks only apply when an entity was actually returned.
    if rows:
        first = rows[0]
        fields = tuple(normalized["entity_fields"])
        if fields:
            if not isinstance(first, Mapping) or any(field not in first for field in fields):
                raise SemanticContractError("champs métier essentiels absents")
    return {
        "semantic_status": "valid_non_empty" if output not in (None, "", [], {}) else "valid_empty",
        "semantic_score": 100 if output not in (None, "", [], {}) else 80,
    }
