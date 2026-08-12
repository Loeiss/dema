"""Deterministic, credential-free primitives executed inside Fluxo."""
from __future__ import annotations

import math
from typing import Any, Mapping


class PrimitiveError(ValueError):
    """Raised when a control primitive crosses a bounded contract."""


PRIMITIVES = frozenset({"data.aggregate", "data.paginate", "flow.wait", "flow.subworkflow"})


def validate_primitive(operation: str, inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one model-authored primitive before it enters the IR."""
    name = str(operation)
    if name not in PRIMITIVES or not isinstance(inputs, Mapping):
        raise PrimitiveError("primitive non certifiée")
    value = dict(inputs)
    allowed = {
        "data.aggregate": {"items", "function", "field"},
        "data.paginate": {"items", "page_size", "page_number"},
        "flow.wait": {"seconds"},
        "flow.subworkflow": {"automation_id", "payload"},
    }[name]
    if set(value) - allowed:
        raise PrimitiveError("arguments primitive hors contrat")
    required = {
        "data.aggregate": {"items", "function"},
        "data.paginate": {"items", "page_size"},
        "flow.wait": {"seconds"},
        "flow.subworkflow": {"automation_id", "payload"},
    }[name]
    if not required <= set(value):
        raise PrimitiveError("arguments primitive manquants")
    if name == "data.aggregate" and value.get("function") not in {
        "count", "sum", "average", "min", "max",
    }:
        raise PrimitiveError("agrégation non certifiée")
    if name == "data.paginate":
        size, page = value.get("page_size"), value.get("page_number", 1)
        if (not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= 1_000
                or not isinstance(page, int) or isinstance(page, bool) or not 1 <= page <= 1_000_000):
            raise PrimitiveError("pagination invalide")
    if name == "flow.wait":
        seconds = value.get("seconds")
        if not isinstance(seconds, int) or isinstance(seconds, bool) or not 1 <= seconds <= 2_592_000:
            raise PrimitiveError("attente invalide")
    if name == "flow.subworkflow":
        identifier = str(value.get("automation_id") or "")
        if not identifier or len(identifier) > 128:
            raise PrimitiveError("sous-workflow invalide")
    return value


def execute_instant_primitive(operation: str, inputs: Mapping[str, Any]) -> Any:
    """Execute only instant data primitives; durable controls fail closed."""
    value = validate_primitive(operation, inputs)
    if operation in {"flow.wait", "flow.subworkflow"}:
        raise PrimitiveError("primitive durable requise")
    items = value["items"]
    if not isinstance(items, (list, tuple)) or len(items) > 10_000:
        raise PrimitiveError("collection primitive invalide")
    if operation == "data.paginate":
        size, page = value["page_size"], value.get("page_number", 1)
        start = (page - 1) * size
        return {
            "items": list(items[start:start + size]),
            "page_number": page,
            "has_more": start + size < len(items),
        }
    field = value.get("field")
    numbers = []
    for item in items:
        candidate = item.get(field) if field is not None and isinstance(item, Mapping) else item
        if value["function"] != "count":
            if not isinstance(candidate, (int, float)) or isinstance(candidate, bool) \
                    or not math.isfinite(float(candidate)):
                raise PrimitiveError("valeur agrégée invalide")
            numbers.append(float(candidate))
    function = value["function"]
    if function == "count": return {"value": len(items)}
    if not numbers: raise PrimitiveError("agrégation vide")
    if function == "sum": result = sum(numbers)
    elif function == "average": result = sum(numbers) / len(numbers)
    elif function == "min": result = min(numbers)
    else: result = max(numbers)
    return {"value": result}

