"""Deterministic, value-preserving repairs for managed Fluxo graphs.

Only classes with a mechanically provable correction belong here.  The module
never calls a model, changes business values, removes conditions or widens an
external effect.  Unknown classes fail closed and remain visible to operators.
"""
from __future__ import annotations

import hashlib
from typing import Any, Mapping

try:
    from .automation_ir import AutomationIR
except ImportError:  # pragma: no cover
    from automation_ir import AutomationIR


class ManagedRepairError(ValueError):
    """Raised when a graph has no deterministic, safety-preserving repair."""


def _references(value: Any) -> set[str]:
    result: set[str] = set()
    if isinstance(value, Mapping):
        if set(value) == {"$ref"} and isinstance(value["$ref"], Mapping):
            target = str(value["$ref"].get("step") or "")
            if target and target != "$trigger":
                result.add(target)
        else:
            for child in value.values():
                result.update(_references(child))
    elif isinstance(value, (list, tuple)):
        for child in value:
            result.update(_references(child))
    return result


def repair_missing_reference_dependency(
    automation: AutomationIR, context: Mapping[str, Any],
) -> AutomationIR:
    """Add only omitted DAG edges already implied by typed output references."""
    category = str(context.get("error_category") or context.get("repair_class") or "")
    step_id = str(context.get("step_id") or "")
    if category not in {"missing_step_output", "invalid_output_reference", "dataflow"}:
        raise ManagedRepairError("classe non déterministe")
    known = {step.step_id for step in automation.steps}
    if step_id not in known:
        raise ManagedRepairError("étape fautive absente")
    payload = automation.to_dict()
    changed = False
    for step in payload["steps"]:
        if step["step_id"] != step_id:
            continue
        referenced = set()
        for field in ("inputs", "condition", "foreach"):
            referenced.update(_references(step.get(field)))
        if not referenced <= known:
            raise ManagedRepairError("référence vers une étape inconnue")
        missing = referenced - set(step.get("depends_on") or ())
        if missing:
            step["depends_on"] = sorted(set(step.get("depends_on") or ()) | missing)
            changed = True
    if not changed:
        raise ManagedRepairError("aucune arête réparable")
    fingerprint = hashlib.sha256(
        f"{automation.build_id}:{step_id}:{category}".encode()
    ).hexdigest()[:10]
    payload["build_id"] = f"repair-{fingerprint}"
    try:
        return AutomationIR.from_dict(payload)
    except (TypeError, ValueError) as exc:
        raise ManagedRepairError("réparation structurelle invalide") from exc
