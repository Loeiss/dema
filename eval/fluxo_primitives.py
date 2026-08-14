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
    "data.aggregate", "data.deduplicate", "data.filter", "data.gmail_draft_candidates",
    "data.gmail_journal_rows", "data.paginate", "data.project_table",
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
_DEDUP_MAX_KEYS = 5


def _gmail_nested_mapping(value: Any, *, depth: int = 0) -> Mapping[str, Any]:
    """Find one Gmail object through known provider envelope keys only."""
    if depth > 7 or not isinstance(value, Mapping):
        return {}
    if any(key in value for key in (
        "messageId", "threadId", "payload", "emailAddress", "labelIds",
    )):
        return value
    for key in ("message", "profile", "data", "response", "result", "thread"):
        nested = _gmail_nested_mapping(value.get(key), depth=depth + 1)
        if nested:
            return nested
    return value


def _gmail_nested_rows(value: Any, *, depth: int = 0) -> list[Any]:
    """Extract bounded Gmail rows without traversing arbitrary response fields."""
    if depth > 7:
        return []
    if isinstance(value, (list, tuple)):
        return list(value[:100])
    if not isinstance(value, Mapping):
        return []
    for key in ("messages", "threads", "items", "results"):
        rows = value.get(key)
        if isinstance(rows, (list, tuple)):
            return list(rows[:100])
    for key in ("data", "response", "result", "thread"):
        rows = _gmail_nested_rows(value.get(key), depth=depth + 1)
        if rows:
            return rows
    return []


def _gmail_header(message: Mapping[str, Any], name: str) -> str:
    """Read one bounded header from either normalized or raw Gmail shapes."""
    payload = message.get("payload")
    headers = payload.get("headers") if isinstance(payload, Mapping) else None
    wanted = name.casefold()
    if isinstance(headers, (list, tuple)):
        for row in headers[:100]:
            if (isinstance(row, Mapping)
                    and str(row.get("name") or "").casefold() == wanted):
                return str(row.get("value") or "")[:4_096]
    aliases = {
        "from": ("sender", "from", "from_"),
        "to": ("to", "recipient"),
        "subject": ("subject",),
    }.get(wanted, (wanted,))
    for key in aliases:
        if key in message:
            return str(message.get(key) or "")[:4_096]
    return ""


def _gmail_journal_rows(messages: Any) -> dict[str, Any]:
    """Project verbose Gmail fetch envelopes into the journal business schema."""
    if messages is None:
        messages = []
    if not isinstance(messages, (list, tuple)) or len(messages) > 100:
        raise PrimitiveError("messages Gmail invalides")
    headers = [
        "message_id", "timestamp", "sender", "recipient", "subject", "preview", "labels",
    ]
    rows = []
    for envelope in messages:
        message = _gmail_nested_mapping(envelope)
        identifier = str(message.get("messageId") or message.get("id") or "").strip()
        if not identifier:
            continue
        preview = message.get("preview")
        preview = preview.get("body") if isinstance(preview, Mapping) else preview
        labels = message.get("labelIds")
        rows.append({
            "message_id": identifier[:320],
            "timestamp": str(message.get("messageTimestamp") or "")[:160],
            "sender": _gmail_header(message, "from")[:320],
            "recipient": _gmail_header(message, "to")[:320],
            "subject": _gmail_header(message, "subject")[:500],
            "preview": str(preview or message.get("snippet") or "")[:1_000],
            "labels": ",".join(str(item)[:80] for item in labels[:20])
            if isinstance(labels, (list, tuple)) else "",
        })
    return {
        "headers": headers,
        "rows": rows,
        "sheet_rows": [[row[key] for key in headers] for row in rows],
        "count": len(rows),
    }


def _gmail_draft_candidates(profile: Any, threads: Any) -> dict[str, Any]:
    """Build bounded draft metadata from fetched threads without forwarding bodies."""
    if not isinstance(threads, (list, tuple)) or len(threads) > 20:
        raise PrimitiveError("fils Gmail invalides")
    profile_row = _gmail_nested_mapping(profile)
    own = str(profile_row.get("emailAddress") or profile_row.get("email") or "").casefold()
    drafts = []
    for envelope in threads:
        messages = _gmail_nested_rows(envelope)
        if not messages:
            continue
        first = _gmail_nested_mapping(messages[0])
        last = _gmail_nested_mapping(messages[-1])
        sender = _gmail_header(last, "from")
        if own and own in sender.casefold():
            continue
        recipient = sender
        if "<" in sender and ">" in sender:
            recipient = sender.rsplit("<", 1)[1].split(">", 1)[0]
        recipient = recipient.strip()
        if "@" not in recipient:
            continue
        subject = _gmail_header(first, "subject").strip() or "Votre précédent message"
        if not subject.casefold().startswith("re:"):
            subject = f"Re: {subject}"
        thread_id = str(
            last.get("threadId") or last.get("thread_id") or last.get("id") or ""
        ).strip()
        if not thread_id:
            continue
        drafts.append({
            "thread_id": thread_id[:320],
            "recipient_email": recipient[:320],
            "subject": subject[:240],
            "body": (
                "Bonjour,\n\nJe me permets de revenir vers vous concernant notre précédent "
                "échange.\n\nBien cordialement,"
            ),
        })
    return {"drafts": drafts[:20], "count": len(drafts[:20])}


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
        return present is condition.get("value", True)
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
        "data.deduplicate": {"items", "key_paths", "keep", "normalize", "max_items"},
        "data.filter": {"items", "conditions", "combinator", "max_items"},
        "data.gmail_draft_candidates": {"profile", "threads"},
        "data.gmail_journal_rows": {"messages"},
        "data.paginate": {"items", "page_size", "page_number"},
        "data.project_table": {"items", "columns", "max_rows"},
        "flow.wait": {"seconds"},
        "flow.subworkflow": {"automation_id", "payload"},
    }[name]
    if set(value) - allowed:
        raise PrimitiveError("arguments primitive hors contrat")
    required = {
        "data.aggregate": {"items", "function"},
        "data.deduplicate": {"items", "key_paths"},
        "data.filter": {"items", "conditions"},
        "data.gmail_draft_candidates": {"profile", "threads"},
        "data.gmail_journal_rows": {"messages"},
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
    if name == "data.deduplicate":
        paths = value.get("key_paths")
        keep = value.get("keep", "first")
        normalize = value.get("normalize", "exact")
        maximum = value.get("max_items", 1_000)
        if (not isinstance(paths, (list, tuple))
                or not 1 <= len(paths) <= _DEDUP_MAX_KEYS
                or keep not in {"first", "last"}
                or normalize not in {"exact", "casefold_trim"}
                or not isinstance(maximum, int) or isinstance(maximum, bool)
                or not 1 <= maximum <= 10_000):
            raise PrimitiveError("déduplication invalide")
        normalized_paths = []
        for path in paths:
            normalized = _normalize_source_path(path, "clé de déduplication invalide")
            if normalized in normalized_paths:
                raise PrimitiveError("clé de déduplication dupliquée")
            normalized_paths.append(normalized)
        value["key_paths"] = normalized_paths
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
            if operator == "exists":
                expected_keys = {"path", "operator"}
                if "value" in condition:
                    expected_keys.add("value")
            else:
                expected_keys = {"path", "operator", "value"}
            if (set(condition) != expected_keys or not isinstance(operator, str)
                    or operator not in _FILTER_OPERATORS):
                raise PrimitiveError("condition de filtre invalide")
            path = _normalize_source_path(
                condition.get("path"), "chemin de filtre invalide",
            )
            normalized: dict[str, Any] = {"path": path, "operator": operator}
            if operator == "exists":
                expected = condition.get("value", True)
                if not isinstance(expected, bool):
                    raise PrimitiveError("valeur de filtre invalide")
                normalized["value"] = expected
            else:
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
    if operation == "data.gmail_journal_rows":
        return _gmail_journal_rows(value["messages"])
    if operation == "data.gmail_draft_candidates":
        return _gmail_draft_candidates(value["profile"], value["threads"])
    items = value["items"]
    if not isinstance(items, (list, tuple)) or len(items) > 10_000:
        raise PrimitiveError("collection primitive invalide")
    if operation == "data.deduplicate":
        maximum = value.get("max_items", 1_000)
        if len(items) > maximum or any(not isinstance(item, Mapping) for item in items):
            raise PrimitiveError("collection de déduplication invalide")

        def identity(item: Mapping[str, Any]) -> tuple[tuple[str, Any], ...]:
            parts: list[tuple[str, Any]] = []
            for path in value["key_paths"]:
                present, candidate = _resolve_filter_path(item, path)
                kind = _filter_scalar_kind(candidate) if present else None
                if not present or kind not in {"string", "number", "boolean"}:
                    raise PrimitiveError("clé de déduplication absente ou invalide")
                if value.get("normalize", "exact") == "casefold_trim":
                    if not isinstance(candidate, str):
                        raise PrimitiveError("normalisation de déduplication invalide")
                    candidate = candidate.strip().casefold()
                    if not candidate:
                        raise PrimitiveError("clé de déduplication vide")
                parts.append((kind, candidate))
            return tuple(parts)

        keyed = [(identity(item), item) for item in items]
        selected: dict[tuple[tuple[str, Any], ...], Mapping[str, Any]] = {}
        order: list[tuple[tuple[str, Any], ...]] = []
        for key, item in keyed:
            if key not in selected:
                order.append(key)
                selected[key] = item
            elif value.get("keep", "first") == "last":
                selected[key] = item
        deduplicated = [selected[key] for key in order]
        return {
            "items": deduplicated,
            "input_count": len(items),
            "output_count": len(deduplicated),
            "duplicate_count": len(items) - len(deduplicated),
        }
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
