"""Strict application manifests built on top of certified automation graphs.

This is intentionally not a general code generator. A model may describe
tables and views using this bounded schema; it cannot emit SQL, HTML, routes,
secrets or executable backend code. Runtime publication remains a separate
capability gate.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any, Mapping

try:
    from .automation_ir import AutomationIR, Effect, StepKind
except ImportError:  # pragma: no cover
    from automation_ir import AutomationIR, Effect, StepKind


class MiniSoftwareError(ValueError):
    """Raised when a generated application crosses its declarative boundary."""


_ID = re.compile(r"^[a-z][a-z0-9_]{0,62}$")
_TYPES = {"string", "number", "boolean", "datetime"}
_VIEWS = {"table", "metric", "bar_chart", "line_chart"}
_AGGREGATIONS = {"count", "sum", "average", "minimum", "maximum"}


def _identifier(value: Any, label: str) -> str:
    normalized = str(value or "")
    if not _ID.fullmatch(normalized):
        raise MiniSoftwareError(f"{label} invalide")
    return normalized


@dataclass(frozen=True)
class AppColumn:
    key: str
    label: str
    value_type: str

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AppColumn":
        if not isinstance(value, Mapping) or set(value) != {"key", "label", "type"}:
            raise MiniSoftwareError("colonne invalide")
        label = str(value["label"] or "").strip()
        value_type = str(value["type"] or "")
        if not label or len(label) > 80 or value_type not in _TYPES:
            raise MiniSoftwareError("colonne invalide")
        return cls(_identifier(value["key"], "clé colonne"), label, value_type)

    def to_dict(self) -> dict[str, str]:
        return {"key": self.key, "label": self.label, "type": self.value_type}


@dataclass(frozen=True)
class AppTable:
    table_id: str
    label: str
    source_step: str
    source_path: tuple[str, ...]
    primary_key: str
    columns: tuple[AppColumn, ...]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AppTable":
        allowed = {"table_id", "label", "source_step", "source_path", "primary_key", "columns"}
        if not isinstance(value, Mapping) or set(value) != allowed:
            raise MiniSoftwareError("table invalide")
        label = str(value["label"] or "").strip()
        path = value["source_path"]
        rows = value["columns"]
        if (not label or len(label) > 100 or not isinstance(path, list) or len(path) > 10
                or any(not _ID.fullmatch(str(part)) for part in path)
                or not isinstance(rows, list) or not 1 <= len(rows) <= 40):
            raise MiniSoftwareError("table invalide")
        columns = tuple(AppColumn.from_dict(row) for row in rows)
        keys = [column.key for column in columns]
        primary = _identifier(value["primary_key"], "clé primaire")
        if len(set(keys)) != len(keys) or primary not in keys:
            raise MiniSoftwareError("colonnes ou clé primaire invalides")
        return cls(
            _identifier(value["table_id"], "table_id"), label,
            str(value["source_step"] or ""), tuple(str(part) for part in path),
            primary, columns,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "table_id": self.table_id, "label": self.label,
            "source_step": self.source_step, "source_path": list(self.source_path),
            "primary_key": self.primary_key,
            "columns": [column.to_dict() for column in self.columns],
        }


@dataclass(frozen=True)
class AppView:
    view_id: str
    label: str
    view_type: str
    table_id: str
    fields: tuple[str, ...]
    aggregation: str | None = None

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "AppView":
        allowed = {"view_id", "label", "type", "table_id", "fields", "aggregation"}
        if not isinstance(value, Mapping) or set(value) - allowed \
                or not {"view_id", "label", "type", "table_id", "fields"} <= set(value):
            raise MiniSoftwareError("vue invalide")
        label = str(value["label"] or "").strip()
        kind = str(value["type"] or "")
        fields = value["fields"]
        aggregation = str(value.get("aggregation") or "") or None
        if (not label or len(label) > 100 or kind not in _VIEWS
                or not isinstance(fields, list) or not 1 <= len(fields) <= 20
                or any(not _ID.fullmatch(str(field)) for field in fields)
                or aggregation not in _AGGREGATIONS | {None}):
            raise MiniSoftwareError("vue invalide")
        if kind == "table" and aggregation is not None:
            raise MiniSoftwareError("agrégation interdite sur une table")
        if kind != "table" and aggregation is None:
            raise MiniSoftwareError("agrégation requise")
        return cls(
            _identifier(value["view_id"], "view_id"), label, kind,
            _identifier(value["table_id"], "table_id"),
            tuple(str(field) for field in fields), aggregation,
        )

    def to_dict(self) -> dict[str, Any]:
        result = {"view_id": self.view_id, "label": self.label, "type": self.view_type,
                  "table_id": self.table_id, "fields": list(self.fields)}
        if self.aggregation is not None:
            result["aggregation"] = self.aggregation
        return result


@dataclass(frozen=True)
class MiniSoftwareSpec:
    name: str
    tables: tuple[AppTable, ...]
    views: tuple[AppView, ...]

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "MiniSoftwareSpec":
        if not isinstance(value, Mapping) or set(value) != {"name", "tables", "views"}:
            raise MiniSoftwareError("manifeste invalide")
        name = str(value["name"] or "").strip()
        table_rows, view_rows = value["tables"], value["views"]
        if (not name or len(name) > 120 or not isinstance(table_rows, list)
                or not 1 <= len(table_rows) <= 8 or not isinstance(view_rows, list)
                or not 1 <= len(view_rows) <= 20):
            raise MiniSoftwareError("manifeste invalide")
        tables = tuple(AppTable.from_dict(row) for row in table_rows)
        views = tuple(AppView.from_dict(row) for row in view_rows)
        indexed = {table.table_id: table for table in tables}
        if len(indexed) != len(tables) or len({view.view_id for view in views}) != len(views):
            raise MiniSoftwareError("identifiants dupliqués")
        for view in views:
            table = indexed.get(view.table_id)
            columns = {column.key for column in table.columns} if table else set()
            if table is None or not set(view.fields) <= columns:
                raise MiniSoftwareError("vue hors schéma")
        return cls(name, tables, views)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "tables": [table.to_dict() for table in self.tables],
                "views": [view.to_dict() for view in self.views]}


def compile_mini_software(spec: MiniSoftwareSpec, automation: AutomationIR) -> dict[str, Any]:
    """Bind a declarative app to safe read outputs of one immutable graph."""
    if not isinstance(spec, MiniSoftwareSpec):
        raise MiniSoftwareError("types de compilation invalides")
    if not isinstance(automation, AutomationIR):
        # The standalone server imports eval modules both as top-level modules
        # and through ``eval``. Rebuild across that boundary through the strict
        # parser instead of trusting duck typing.
        try:
            automation = AutomationIR.from_dict(automation.to_dict())
        except (AttributeError, TypeError, ValueError) as exc:
            raise MiniSoftwareError("types de compilation invalides") from exc
    steps = {step.step_id: step for step in automation.steps}
    for table in spec.tables:
        source = steps.get(table.source_step)
        if source is None or source.effect is not Effect.READ:
            raise MiniSoftwareError("source de données non certifiée")
    return {
        "schema_version": 1, "name": spec.name, "build_id": automation.build_id,
        "tables": [table.to_dict() for table in spec.tables],
        "views": [view.to_dict() for view in spec.views],
        "roles": {"owner": ["read", "configure"], "member": ["read"]},
        # Publication is fail-closed until a private data projection/store is wired.
        "runtime_ready": False,
    }


def compile_projected_mini_software(
    spec: MiniSoftwareSpec, automation: AutomationIR,
) -> dict[str, Any]:
    """Compile a generated app only from deterministic table projections."""
    steps = {step.step_id: step for step in automation.steps}
    for table in spec.tables:
        source = steps.get(table.source_step)
        if (source is None or source.kind is not StepKind.CONTROL
                or source.operation != "data.project_table"
                or table.source_path != ("rows",)):
            raise MiniSoftwareError("projection de table non certifiée")
        projected = source.inputs.get("columns")
        expected = [
            {"key": column.key, "type": column.value_type}
            for column in table.columns
        ]
        actual = [
            {"key": row.get("key"), "type": row.get("type")}
            for row in projected
        ] if isinstance(projected, (list, tuple)) else []
        if actual != expected:
            raise MiniSoftwareError("schéma de projection incohérent")
    return compile_mini_software(spec, automation)
