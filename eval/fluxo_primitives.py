"""Deterministic, credential-free primitives executed inside Fluxo."""
from __future__ import annotations

import math
import re
from datetime import datetime
from typing import Any, Mapping


class PrimitiveError(ValueError):
    """Raised when a control primitive crosses a bounded contract."""


PRIMITIVES = frozenset({
    "data.aggregate", "data.paginate", "data.project_table",
    "flow.wait", "flow.subworkflow",
})
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_TABLE_TYPES = {"string", "number", "boolean", "datetime"}


def validate_primitive(operation: str, inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one model-authored primitive before it enters the IR."""
    name = str(operation)
    if name not in PRIMITIVES or not isinstance(inputs, Mapping):
        raise PrimitiveError("primitive non certifiée")
    value = dict(inputs)
    allowed = {
        "data.aggregate": {"items", "function", "field"},
        "data.paginate": {"items", "page_size", "page_number"},
        "data.project_table": {"items", "columns", "max_rows"},
        "flow.wait": {"seconds"},
        "flow.subworkflow": {"automation_id", "payload"},
    }[name]
    if set(value) - allowed:
        raise PrimitiveError("arguments primitive hors contrat")
    required = {
        "data.aggregate": {"items", "function"},
        "data.paginate": {"items", "page_size"},
        "data.project_table": {"items", "columns"},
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
    if name == "data.project_table":
        columns = value.get("columns")
        maximum = value.get("max_rows", 1_000)
        # Certified IR deep-freezes lists as tuples.  Accept both representations
        # here, then detach only the closed column schema for execution.
        if (not isinstance(columns, (list, tuple)) or not 1 <= len(columns) <= 40
                or not isinstance(maximum, int) or isinstance(maximum, bool)
                or not 1 <= maximum <= 1_000):
            raise PrimitiveError("projection de table invalide")
        seen: set[str] = set()
        normalized_columns = []
        for column in columns:
            if not isinstance(column, Mapping) or set(column) != {"key", "path", "type"}:
                raise PrimitiveError("colonne de projection invalide")
            key, path, value_type = column.get("key"), column.get("path"), column.get("type")
            if isinstance(path, str):
                path = path.split(".")
            if (not isinstance(key, str) or not _FIELD.fullmatch(key) or key in seen
                    or not isinstance(path, (list, tuple)) or not 1 <= len(path) <= 10
                    or any(not isinstance(part, str) or not _FIELD.fullmatch(part) for part in path)
                    or value_type not in _TABLE_TYPES):
                raise PrimitiveError("colonne de projection invalide")
            seen.add(key)
            normalized_columns.append({"key": key, "path": list(path), "type": value_type})
        value["columns"] = normalized_columns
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
    if operation == "data.project_table":
        columns = value["columns"]
        maximum = value.get("max_rows", 1_000)
        if len(items) > maximum or any(not isinstance(item, Mapping) for item in items):
            raise PrimitiveError("lignes de projection invalides")
        rows = []
        for item in items:
            row = {}
            for column in columns:
                current: Any = item
                for part in column["path"]:
                    if not isinstance(current, Mapping) or part not in current:
                        raise PrimitiveError("chemin de projection absent")
                    current = current[part]
                kind = column["type"]
                if kind == "number" and isinstance(current, str):
                    try:
                        converted = float(current.strip())
                    except ValueError as exc:
                        raise PrimitiveError("type de projection invalide") from exc
                    if not math.isfinite(converted):
                        raise PrimitiveError("type de projection invalide")
                    current = converted
                if kind == "datetime" and isinstance(current, str):
                    try:
                        datetime.fromisoformat(current.replace("Z", "+00:00"))
                    except ValueError as exc:
                        raise PrimitiveError("type de projection invalide") from exc
                valid = current is None or (
                    (kind == "string" and isinstance(current, str))
                    or (kind == "number" and isinstance(current, (int, float))
                        and not isinstance(current, bool) and math.isfinite(float(current)))
                    or (kind == "boolean" and isinstance(current, bool))
                    or (kind == "datetime" and isinstance(current, str))
                )
                if not valid:
                    raise PrimitiveError("type de projection invalide")
                row[column["key"]] = current
            rows.append(row)
        return {"rows": rows}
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
