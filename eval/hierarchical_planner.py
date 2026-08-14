"""App-independent hierarchical planning for managed Fluxo automations.

The capability selector decides *what* exact reviewed operations are needed.
This module gives the graph planner a smaller job: first build a value-free DAG
of universal blocks, then bind values to that locked DAG.  Provider actions,
versions, accounts and effects remain owned by the server-side catalogs.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import json
import re
from typing import Any, Iterable, Mapping

try:
    from .automation_ir import AutomationTrigger, Effect, TriggerKind
    from .fluxo_primitives import PRIMITIVES
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
except ImportError:  # pragma: no cover
    from automation_ir import AutomationTrigger, Effect, TriggerKind
    from fluxo_primitives import PRIMITIVES
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError


class HierarchicalPlannerError(ValueError):
    """Raised when an untrusted hierarchy changes the closed capability plan."""


class UniversalBlock(str, Enum):
    """Small app-independent vocabulary used to structure any automation."""

    DISCOVER = "discover"
    READ = "read"
    TRANSFORM = "transform"
    FILTER = "filter"
    AGGREGATE = "aggregate"
    WRITE = "write"
    NOTIFY = "notify"
    WAIT = "wait"
    SUBWORKFLOW = "subworkflow"


_STEP_ID = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,79}$")
_NOTIFY = re.compile(r"(?:send|email|mail|message|notify|notification|draft|post|publish)", re.I)
_DISCOVER = re.compile(r"(?:find|list|search|browse|enumerate|lookup|resolve)", re.I)


def operation_block(operation: str, effect: Effect | str | None = None) -> UniversalBlock:
    """Classify an exact operation into a universal block deterministically."""
    value = str(operation or "")
    if value == "data.filter":
        return UniversalBlock.FILTER
    if value in {"data.aggregate", "data.paginate"}:
        return UniversalBlock.AGGREGATE
    if value in {"data.deduplicate", "data.project_table", "data.gmail_draft_candidates",
                 "data.gmail_journal_rows", "compute.transform"}:
        return UniversalBlock.TRANSFORM
    if value == "flow.wait":
        return UniversalBlock.WAIT
    if value == "flow.subworkflow":
        return UniversalBlock.SUBWORKFLOW
    try:
        normalized_effect = Effect(effect) if effect is not None else Effect.READ
    except ValueError as exc:
        raise HierarchicalPlannerError("effet de bloc invalide") from exc
    if normalized_effect is Effect.DESTRUCTIVE:
        return UniversalBlock.WRITE
    if normalized_effect is Effect.WRITE:
        return UniversalBlock.NOTIFY if _NOTIFY.search(value) else UniversalBlock.WRITE
    return UniversalBlock.DISCOVER if _DISCOVER.search(value) else UniversalBlock.READ


@dataclass(frozen=True)
class HierarchicalStep:
    """Value-free step whose operation and dependencies are already locked."""

    step_id: str
    block: UniversalBlock
    operation: str
    objective: str
    depends_on: tuple[str, ...] = ()

    @classmethod
    def from_mapping(
        cls,
        payload: Mapping[str, Any],
        *,
        allowed_operations: Mapping[str, UniversalBlock],
    ) -> "HierarchicalStep":
        if not isinstance(payload, Mapping) or set(payload) != {
            "step_id", "block", "operation", "objective", "depends_on",
        }:
            raise HierarchicalPlannerError("bloc hiérarchique invalide")
        step_id = str(payload.get("step_id") or "")
        operation = str(payload.get("operation") or "")
        objective = " ".join(str(payload.get("objective") or "").split())
        dependencies = payload.get("depends_on")
        if (not _STEP_ID.fullmatch(step_id) or operation not in allowed_operations
                or not objective or len(objective) > 240
                or not isinstance(dependencies, list) or len(dependencies) > 29
                or any(not isinstance(value, str) or not _STEP_ID.fullmatch(value)
                       for value in dependencies)):
            raise HierarchicalPlannerError("bloc hiérarchique invalide")
        try:
            block = UniversalBlock(payload.get("block"))
        except ValueError as exc:
            raise HierarchicalPlannerError("type de bloc inconnu") from exc
        if block is not allowed_operations[operation]:
            raise HierarchicalPlannerError("type de bloc incompatible avec l'opération")
        return cls(
            step_id=step_id, block=block, operation=operation,
            objective=objective, depends_on=tuple(dependencies),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id, "block": self.block.value,
            "operation": self.operation, "objective": self.objective,
            "depends_on": list(self.depends_on),
        }


@dataclass(frozen=True)
class HierarchicalPlan:
    """Validated value-free DAG used as the immutable binding contract."""

    name: str
    trigger: AutomationTrigger
    steps: tuple[HierarchicalStep, ...]

    @classmethod
    def from_mapping(
        cls,
        payload: Mapping[str, Any],
        *,
        allowed_operations: Mapping[str, UniversalBlock],
    ) -> "HierarchicalPlan":
        if not isinstance(payload, Mapping) or set(payload) != {
            "applicable", "name", "trigger", "blocks",
        } or payload.get("applicable") is not True:
            raise HierarchicalPlannerError("plan hiérarchique invalide")
        name = " ".join(str(payload.get("name") or "").split())
        rows = payload.get("blocks")
        if not name or len(name) > 160 or not isinstance(rows, list) or not 1 <= len(rows) <= 30:
            raise HierarchicalPlannerError("plan hiérarchique invalide")
        try:
            trigger = AutomationTrigger.from_dict(payload.get("trigger") or {})
        except (TypeError, ValueError) as exc:
            raise HierarchicalPlannerError("déclencheur hiérarchique invalide") from exc
        if trigger.kind not in {TriggerKind.SCHEDULE, TriggerKind.EVENT}:
            raise HierarchicalPlannerError("déclencheur hiérarchique non durable")
        steps = tuple(
            HierarchicalStep.from_mapping(row, allowed_operations=allowed_operations)
            for row in rows
        )
        ids = [row.step_id for row in steps]
        if len(ids) != len(set(ids)):
            raise HierarchicalPlannerError("identifiants de blocs dupliqués")
        known: set[str] = set()
        for row in steps:
            if set(row.depends_on) - known or row.step_id in row.depends_on:
                raise HierarchicalPlannerError("dépendances de blocs invalides")
            known.add(row.step_id)
        return cls(name=name, trigger=trigger, steps=steps)

    def to_dict(self) -> dict[str, Any]:
        return {
            "applicable": True, "name": self.name,
            "trigger": self.trigger.to_dict(),
            "blocks": [row.to_dict() for row in self.steps],
        }


def allowed_hierarchy_operations(
    catalog: ManagedActionCatalog,
    provider: str,
    operations: Iterable[str],
    *,
    internal_capabilities: Iterable[str] = (),
) -> dict[str, UniversalBlock]:
    """Build the closed operation-to-block map from server-owned authorities."""
    result: dict[str, UniversalBlock] = {}
    for operation in dict.fromkeys(str(value) for value in operations):
        contract = catalog.require_operation(provider, operation)
        result[operation] = operation_block(operation, contract.effect)
    for operation in dict.fromkeys(str(value) for value in internal_capabilities):
        if operation != "compute.transform":
            raise HierarchicalPlannerError("capacité interne hiérarchique invalide")
        result[operation] = UniversalBlock.TRANSFORM
    for operation in sorted(PRIMITIVES):
        result[operation] = operation_block(operation)
    return result


def generic_discovery_operations(
    catalog: ManagedActionCatalog,
    provider: str,
    app: str,
    *,
    maximum: int = 6,
) -> tuple[str, ...]:
    """Select safe zero-input resource discovery reads for any certified app.

    This is derived exclusively from reviewed contracts.  It does not discover
    or execute an uncertified provider action and therefore grants no new
    authority when a connector is added to the candidate catalog.
    """
    if not isinstance(maximum, int) or isinstance(maximum, bool) or not 1 <= maximum <= 20:
        raise HierarchicalPlannerError("limite de découverte invalide")
    verbs = {"find", "list", "search", "browse", "enumerate", "lookup", "get"}
    preferred_objects = {
        "base", "bases", "channel", "channels", "database", "databases",
        "file", "files", "folder", "folders", "label", "labels", "page",
        "pages", "project", "projects", "repository", "repositories",
        "sheet", "sheets", "spreadsheet", "spreadsheets", "team", "teams",
        "user", "users", "workspace", "workspaces",
    }
    excluded_objects = {
        "activity", "audit", "comment", "comments", "content", "event",
        "events", "history", "message", "messages", "notification",
        "notifications", "record", "records", "task", "tasks",
    }
    scored: list[tuple[int, str]] = []
    for contract in catalog.contracts(provider):
        if (contract.app != str(app) or contract.effect is not Effect.READ
                or contract.required_inputs or contract.required_any_of):
            continue
        tokens = set(re.findall(r"[a-z0-9]+", contract.operation.casefold()))
        action_tokens = set(re.findall(r"[a-z0-9]+", contract.provider_action.casefold()))
        combined = tokens | action_tokens
        if not combined & verbs or not combined & preferred_objects:
            continue
        score = 20 * len(combined & preferred_objects)
        score += 8 * len(combined & {"find", "list", "search", "enumerate"})
        score -= 12 * len(combined & excluded_objects)
        # A generic ``get profile`` is useful account metadata but almost never
        # resolves a later resource identifier. Keep it below actual collections.
        score -= 10 if "profile" in combined else 0
        if score > 0:
            scored.append((score, contract.operation))
    return tuple(operation for _score, operation in sorted(
        scored, key=lambda row: (-row[0], row[1]),
    )[:maximum])


def hierarchy_prompt(
    request: str,
    answers: str,
    catalog: ManagedActionCatalog,
    provider: str,
    operations: Iterable[str],
    *,
    internal_capabilities: Iterable[str] = (),
) -> str:
    """Ask for a value-free DAG before any provider argument is generated."""
    allowed = allowed_hierarchy_operations(
        catalog, provider, operations,
        internal_capabilities=internal_capabilities,
    )
    contracts = []
    for operation, block in allowed.items():
        row: dict[str, Any] = {"operation": operation, "block": block.value}
        if operation not in PRIMITIVES and operation != "compute.transform":
            contract = catalog.require_operation(provider, operation)
            row.update({"application": contract.app, "effect": contract.effect.value})
        contracts.append(row)
    return (
        "Décompose cette automatisation en un DAG de BLOCS UNIVERSELS, sans configurer "
        "aucune valeur ni aucun identifiant. Retourne uniquement un JSON brut exact: "
        "{\"applicable\":true,\"name\":\"...\",\"trigger\":{\"kind\":\"schedule\","
        "\"config\":{\"interval_seconds\":1800}},\"blocks\":[{\"step_id\":\"s1\","
        "\"block\":\"read\",\"operation\":\"operation exacte\","
        "\"objective\":\"objectif métier court\",\"depends_on\":[]}]}. "
        "Chaque opération nécessaire apparaît exactement une fois par usage métier; une même "
        "opération peut donc être répétée avec un autre step_id si la demande l'exige. "
        "Les dépendances ne peuvent viser que des blocs précédents. N'invente et ne remplace "
        "aucune opération. Les blocs décrivent l'intention mais leur type doit être exactement "
        "celui fourni dans la liste. Ne fournis ni inputs, ni valeurs, ni code, ni credential. "
        "N'omets aucune application ou sortie explicitement demandée.\n\n"
        f"OPÉRATIONS ET BLOCS FERMÉS:\n{json.dumps(contracts, ensure_ascii=False)}\n\n"
        f"DEMANDE:\n{str(request)[:5000]}\n\nRÉPONSES CLIENT:\n{str(answers)[:5000]}"
    )


def binding_prompt(base_prompt: str, hierarchy: HierarchicalPlan) -> str:
    """Constrain the existing strict binder to an already validated DAG."""
    locked = [{
        "step_id": row.step_id, "operation": row.operation,
        "depends_on": list(row.depends_on), "objective": row.objective,
    } for row in hierarchy.steps]
    return (
        f"{base_prompt}\n\nPLAN HIÉRARCHIQUE VALIDÉ ET IMMUTABLE:\n"
        f"{json.dumps({'name': hierarchy.name, 'trigger': hierarchy.trigger.to_dict(), 'steps': locked}, ensure_ascii=False)}\n\n"
        "Tu fais maintenant uniquement le LIAGE DES VALEURS. Le JSON final doit garder "
        "exactement le name, le trigger, les step_id, les operation, leur ordre et depends_on "
        "ci-dessus. Ajoute seulement inputs, condition, foreach, idempotency_key et, pour "
        "compute.transform, les champs runtime/source autorisés. Une donnée d'un bloc antérieur "
        "doit être une référence $ref. Si une valeur métier réellement indéductible manque, "
        "retourne le format applicable=false prévu; ne modifie jamais le DAG pour la contourner."
    )


def validate_bound_hierarchy(payload: Mapping[str, Any], hierarchy: HierarchicalPlan) -> None:
    """Reject a bound graph that changed any structural decision."""
    if payload.get("applicable") is not True:
        return
    if str(payload.get("name") or "") != hierarchy.name:
        raise HierarchicalPlannerError("nom du DAG lié modifié")
    try:
        trigger = AutomationTrigger.from_dict(payload.get("trigger") or {})
    except (TypeError, ValueError) as exc:
        raise HierarchicalPlannerError("déclencheur du DAG lié invalide") from exc
    if trigger.to_dict() != hierarchy.trigger.to_dict():
        raise HierarchicalPlannerError("déclencheur du DAG lié modifié")
    rows = payload.get("steps")
    if not isinstance(rows, list) or len(rows) != len(hierarchy.steps):
        raise HierarchicalPlannerError("structure du DAG lié modifiée")
    actual = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise HierarchicalPlannerError("étape du DAG lié invalide")
        actual.append((
            str(row.get("step_id") or ""), str(row.get("operation") or ""),
            tuple(row.get("depends_on") or ()),
        ))
    expected = [(row.step_id, row.operation, row.depends_on) for row in hierarchy.steps]
    if actual != expected:
        raise HierarchicalPlannerError("structure du DAG lié modifiée")
