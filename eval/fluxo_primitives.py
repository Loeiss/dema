"""Deterministic, credential-free primitives executed inside Fluxo."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import datetime
from typing import Any


class PrimitiveError(ValueError):
    """Raised when a control primitive crosses a bounded contract."""


PRIMITIVES = frozenset({
    "data.aggregate", "data.filter", "data.paginate", "data.project_table",
    "flow.wait", "flow.subworkflow",
})
_FIELD = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_SOURCE_PATH_SEGMENT = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,62}$")
_UNSAFE_OBJECT_KEYS = frozenset({"__proto__", "constructor", "prototype"})
_TABLE_TYPES = {"string", "number", "boolean", "datetime"}
_FILTER_OPERATORS = {
    "equals", "not_equals", "in", "exists", "lt", "lte", "gt", "gte",
}
_FILTER_MAX_CONDITIONS = 20
_FILTER_MAX_IN_VALUES = 100
_FILTER_MAX_STRING_LENGTH = 4_096


def _normalize_source_path(path: Any, error: str) -> list[str]:
    """Return one bounded provider-data path without accepting expressions."""
    if isinstance(path, str):
        path = path.split(".")
    if (not isinstance(path, (list, tuple)) or not 1 <= len(path) <= 10
            or any(
                not isinstance(part, str)
                or not _SOURCE_PATH_SEGMENT.fullmatch(part)
                or part in _UNSAFE_OBJECT_KEYS
                for part in path
            )):
        raise PrimitiveError(error)
    return list(path)


def _filter_scalar_kind(value: Any) -> str | None:
    """Classify the only literal types accepted by deterministic filters."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, str):
        return "string" if len(value) <= _FILTER_MAX_STRING_LENGTH else None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return "number" if math.isfinite(float(value)) else None
        except OverflowError:
            return None
    return None


def _resolve_filter_path(item: Mapping[str, Any], path: list[str]) -> tuple[bool, Any]:
    """Resolve a validated path while distinguishing absence from a null value."""
    current: Any = item
    for part in path:
        if not isinstance(current, Mapping):
            raise PrimitiveError("type de chemin de filtre invalide")
        if part not in current:
            return False, None
        current = current[part]
    return True, current


def _filter_condition_passes(item: Mapping[str, Any], condition: Mapping[str, Any]) -> bool:
    """Evaluate one already-validated filter condition with no coercion."""
    present, candidate = _resolve_filter_path(item, condition["path"])
    operator = condition["operator"]
    if operator == "exists":
        return present
    if not present:
        raise PrimitiveError("chemin de filtre absent")

    expected = condition["value"]
    candidate_kind = _filter_scalar_kind(candidate)
    if candidate_kind is None:
        raise PrimitiveError("type de filtre invalide")
    if operator == "in":
        expected_kind = _filter_scalar_kind(expected[0])
        if candidate_kind != expected_kind:
            raise PrimitiveError("types de filtre incompatibles")
        return any(candidate == option for option in expected)
    expected_kind = _filter_scalar_kind(expected)
    if candidate_kind != expected_kind:
        raise PrimitiveError("types de filtre incompatibles")
    if operator == "equals":
        return candidate == expected
    if operator == "not_equals":
        return candidate != expected
    if candidate_kind != "number":
        raise PrimitiveError("comparaison de filtre invalide")
    if operator == "lt":
        return candidate < expected
    if operator == "lte":
        return candidate <= expected
    if operator == "gt":
        return candidate > expected
    return candidate >= expected


def validate_primitive(operation: str, inputs: Mapping[str, Any]) -> dict[str, Any]:
    """Validate one model-authored primitive before it enters the IR."""
    name = str(operation)
    if name not in PRIMITIVES or not isinstance(inputs, Mapping):
        raise PrimitiveError("primitive non certifiée")
    value = dict(inputs)
    allowed = {
        "data.aggregate": {"items", "function", "field"},
        "data.filter": {"items", "conditions", "combinator", "max_items"},
        "data.paginate": {"items", "page_size", "page_number"},
        "data.project_table": {"items", "columns", "max_rows"},
        "flow.wait": {"seconds"},
        "flow.subworkflow": {"automation_id", "payload"},
    }[name]
    if set(value) - allowed:
        raise PrimitiveError("arguments primitive hors contrat")
    required = {
        "data.aggregate": {"items", "function"},
        "data.filter": {"items", "conditions"},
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
    if name == "data.filter":
        conditions = value.get("conditions")
        combinator = value.get("combinator", "and")
        maximum = value.get("max_items", 1_000)
        if (not isinstance(conditions, (list, tuple))
                or not 1 <= len(conditions) <= _FILTER_MAX_CONDITIONS
                or not isinstance(combinator, str) or combinator not in {"and", "or"}
                or not isinstance(maximum, int) or isinstance(maximum, bool)
                or not 1 <= maximum <= 10_000):
            raise PrimitiveError("filtre invalide")
        normalized_conditions = []
        for condition in conditions:
            if not isinstance(condition, Mapping):
                raise PrimitiveError("condition de filtre invalide")
            operator = condition.get("operator")
            expected_keys = {"path", "operator"} if operator == "exists" else {
                "path", "operator", "value",
            }
            if (set(condition) != expected_keys or not isinstance(operator, str)
                    or operator not in _FILTER_OPERATORS):
                raise PrimitiveError("condition de filtre invalide")
            path = _normalize_source_path(
                condition.get("path"), "chemin de filtre invalide",
            )
            normalized: dict[str, Any] = {"path": path, "operator": operator}
            if operator != "exists":
                expected = condition.get("value")
                if operator == "in":
                    if (not isinstance(expected, (list, tuple))
                            or not 1 <= len(expected) <= _FILTER_MAX_IN_VALUES):
                        raise PrimitiveError("valeur de filtre invalide")
                    kinds = {_filter_scalar_kind(item) for item in expected}
                    if None in kinds or len(kinds) != 1:
                        raise PrimitiveError("valeur de filtre invalide")
                    normalized["value"] = list(expected)
                else:
                    kind = _filter_scalar_kind(expected)
                    if kind is None or (operator in {"lt", "lte", "gt", "gte"}
                                        and kind != "number"):
                        raise PrimitiveError("valeur de filtre invalide")
                    normalized["value"] = expected
            normalized_conditions.append(normalized)
        value["conditions"] = normalized_conditions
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
            if (not isinstance(key, str) or not _FIELD.fullmatch(key)
                    or key in _UNSAFE_OBJECT_KEYS or key in seen
                    or value_type not in _TABLE_TYPES):
                raise PrimitiveError("colonne de projection invalide")
            path = _normalize_source_path(path, "colonne de projection invalide")
            seen.add(key)
            normalized_columns.append({"key": key, "path": path, "type": value_type})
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
    if operation == "data.filter":
        maximum = value.get("max_items", 1_000)
        if len(items) > maximum or any(not isinstance(item, Mapping) for item in items):
            raise PrimitiveError("collection de filtre invalide")
        filtered = []
        for item in items:
            # Evaluate every condition before applying the combinator.  Short-circuiting
            # could otherwise hide an invalid path or type behind an earlier match.
            results = tuple(
                _filter_condition_passes(item, condition)
                for condition in value["conditions"]
            )
            if (all(results) if value.get("combinator", "and") == "and"
                    else any(results)):
                filtered.append(item)
        return {"items": filtered}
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
