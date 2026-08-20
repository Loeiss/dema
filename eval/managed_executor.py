"""Deterministic graph execution with dataflow and side-effect gates.

Raw outputs live only for the duration of one run. Public results contain
status/type metadata, while writes require an idempotency reservation before a
provider is called. An ambiguous write is never retried automatically.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
import json
import re
from typing import Any, Callable, Mapping, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

try:
    from .automation_ir import AutomationIR, AutomationStep, Effect, StepKind
    from .fluxo_primitives import (PrimitiveError, execute_instant_primitive,
                                   validate_primitive)
except ImportError:  # pragma: no cover
    from automation_ir import AutomationIR, AutomationStep, Effect, StepKind
    from fluxo_primitives import PrimitiveError, execute_instant_primitive, validate_primitive


class ManagedExecutionError(RuntimeError):
    """Secret-free managed graph failure."""

    def __init__(self, category: str):
        self.category = str(category)[:80]
        super().__init__(self.category)


_PROVIDER_ERROR_CATEGORIES = {
    "account_required": "missing_credential",
    "account_not_owned": "client_permission_denied",
    "ambiguous_account": "client_resource",
    "auth": "provider_auth",
    "execution_failed": "external_dependency",
    "input_contract": "runtime_input_contract",
    "network": "network",
    "provider_unavailable": "provider_unavailable",
    "rate_limit": "provider_rate_limit",
    "runtime_not_certified": "configuration",
    "sandbox_provider_error": "runtime_error",
    "tool_contract_changed": "provider_contract",
    "trigger_contract_changed": "provider_contract",
}


def provider_error_category(error: Exception) -> str:
    """Map provider exceptions to a closed lifecycle taxonomy."""
    raw = str(getattr(error, "category", "") or "").strip().lower()
    if not raw:
        message = str(error).strip().lower()
        raw = message if message in _PROVIDER_ERROR_CATEGORIES else ""
    return _PROVIDER_ERROR_CATEGORIES.get(raw, "provider_error")


class ExecutionMode(str, Enum):
    SANDBOX = "sandbox"
    PRODUCTION = "production"


class ActionProvider(Protocol):
    def effect_for_action(self, component_key: str, component_version: str) -> str | None: ...
    def action_is_idempotent(self, component_key: str, component_version: str) -> bool: ...
    def action_delivery_semantics(self, component_key: str, component_version: str) -> str | None: ...
    def execute_action(self, workspace_id: str, component_key: str, component_version: str,
                       account_ref: str | None, inputs: Mapping[str, Any]) -> Any: ...
    def effect_for_code(self, runtime: str, runtime_version: str) -> str | None: ...
    def execute_code(self, workspace_id: str, runtime: str, runtime_version: str,
                     source: str, inputs: Mapping[str, Any]) -> Any: ...


class IdempotencyLedger(Protocol):
    def prepare(self, automation_id: str, key: str) -> str | None: ...
    def settle(self, automation_id: str, reservation: str, *, succeeded: bool) -> None: ...
    def status(self, automation_id: str, key: str) -> str | None: ...


@dataclass(frozen=True)
class ManagedStepResult:
    step_id: str
    status: str
    error_category: str | None = None
    output_type: str | None = None
    iterations: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id, "status": self.status,
            "error_category": self.error_category, "output_type": self.output_type,
            "iterations": self.iterations,
        }


@dataclass(frozen=True)
class ManagedRunResult:
    build_id: str
    status: str
    steps: tuple[ManagedStepResult, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {"build_id": self.build_id, "status": self.status,
                "steps": [item.to_dict() for item in self.steps]}


_PATH_KEY = re.compile(r"^[A-Za-z0-9_.:-]{1,120}$")
_TIME_OPERATIONS = {
    "current_year", "today", "now_iso", "start_of_year", "start_of_month",
    "days_ago",
}


def _path(value: Any, outputs: Mapping[str, Any]) -> Any:
    if not isinstance(value, Mapping) or set(value) != {"$ref"}:
        raise ManagedExecutionError("invalid_output_reference")
    ref = value["$ref"]
    if not isinstance(ref, Mapping) or set(ref) - {"step", "path"} or "step" not in ref:
        raise ManagedExecutionError("invalid_output_reference")
    step_id = str(ref["step"])
    if step_id not in outputs:
        raise ManagedExecutionError("missing_step_output")
    current = outputs[step_id]
    parts = ref.get("path") or []
    if not isinstance(parts, (list, tuple)) or len(parts) > 20:
        raise ManagedExecutionError("invalid_output_reference")
    for part in parts:
        if isinstance(current, Mapping) and isinstance(part, str) and _PATH_KEY.fullmatch(part):
            if part not in current:
                raise ManagedExecutionError("missing_output_path")
            current = current[part]
        elif isinstance(current, (list, tuple)) and isinstance(part, int) \
                and not isinstance(part, bool) and 0 <= part < len(current):
            current = current[part]
        else:
            raise ManagedExecutionError("missing_output_path")
    return current


def _resolve_time(value: Any, now: datetime) -> Any:
    """Resolve one closed temporal reference from the run's immutable clock."""
    if not isinstance(value, Mapping) or set(value) - {"op", "timezone", "days"}:
        raise ManagedExecutionError("invalid_time_reference")
    operation = str(value.get("op") or "")
    if operation not in _TIME_OPERATIONS:
        raise ManagedExecutionError("invalid_time_reference")
    zone_name = str(value.get("timezone") or "UTC")
    if not 1 <= len(zone_name) <= 64:
        raise ManagedExecutionError("invalid_time_reference")
    try:
        zone = ZoneInfo(zone_name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ManagedExecutionError("invalid_time_reference") from exc
    instant = now if now.tzinfo is not None else now.replace(tzinfo=timezone.utc)
    local = instant.astimezone(zone)
    if operation == "current_year":
        if set(value) - {"op", "timezone"}:
            raise ManagedExecutionError("invalid_time_reference")
        return local.year
    if operation == "today":
        if set(value) - {"op", "timezone"}:
            raise ManagedExecutionError("invalid_time_reference")
        return local.date().isoformat()
    if operation == "now_iso":
        if set(value) - {"op", "timezone"}:
            raise ManagedExecutionError("invalid_time_reference")
        return local.isoformat()
    if operation == "start_of_year":
        if set(value) - {"op", "timezone"}:
            raise ManagedExecutionError("invalid_time_reference")
        return local.date().replace(month=1, day=1).isoformat()
    if operation == "start_of_month":
        if set(value) - {"op", "timezone"}:
            raise ManagedExecutionError("invalid_time_reference")
        return local.date().replace(day=1).isoformat()
    days = value.get("days")
    if (set(value) - {"op", "timezone", "days"} or not isinstance(days, int)
            or isinstance(days, bool) or not 0 <= days <= 3_650):
        raise ManagedExecutionError("invalid_time_reference")
    return (local.date() - timedelta(days=days)).isoformat()


def resolve_value(
    value: Any, outputs: Mapping[str, Any], item: Any = None, *, now: datetime | None = None,
) -> Any:
    """Resolve typed output/item/time references without evaluating expressions."""
    run_now = now or datetime.now(timezone.utc)
    if isinstance(value, Mapping):
        if set(value) == {"$ref"}:
            return _path(value, outputs)
        if set(value) == {"$item"}:
            selector = value["$item"]
            if selector is True:
                return item
            if not isinstance(selector, Mapping) or set(selector) != {"path"}:
                raise ManagedExecutionError("invalid_item_reference")
            parts = selector["path"]
            if not isinstance(parts, (list, tuple)) or len(parts) > 20:
                raise ManagedExecutionError("invalid_item_reference")
            current = item
            for part in parts:
                if isinstance(current, Mapping) and isinstance(part, str) \
                        and _PATH_KEY.fullmatch(part) and part in current:
                    current = current[part]
                elif isinstance(current, (list, tuple)) and isinstance(part, int) \
                        and not isinstance(part, bool) and 0 <= part < len(current):
                    current = current[part]
                else:
                    raise ManagedExecutionError("missing_item_path")
            return current
        if "$time" in value:
            if set(value) != {"$time"}:
                raise ManagedExecutionError("invalid_time_reference")
            return _resolve_time(value["$time"], run_now)
        return {
            str(key): resolve_value(child, outputs, item, now=run_now)
            for key, child in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [resolve_value(child, outputs, item, now=run_now) for child in value]
    return value


def _condition_passes(
    condition: Mapping[str, Any] | None, outputs: Mapping[str, Any], *, now: datetime,
) -> bool:
    if condition is None:
        return True
    if set(condition) != {"left", "op", "right"}:
        raise ManagedExecutionError("invalid_condition")
    left = resolve_value(condition["left"], outputs, now=now)
    right = resolve_value(condition["right"], outputs, now=now)
    op = condition["op"]
    if op == "eq": return left == right
    if op == "ne": return left != right
    if op == "exists": return left is not None
    if op == "contains": return isinstance(left, (str, list, tuple, dict)) and right in left
    if op == "gt": return isinstance(left, (int, float)) and isinstance(right, (int, float)) and left > right
    raise ManagedExecutionError("invalid_condition")


class ManagedGraphExecutor:
    """Execute an IR graph using certified providers and deterministic dataflow."""

    def __init__(self, providers: Mapping[str, ActionProvider], *, workspace_id: str,
                 automation_id: str, mode: ExecutionMode = ExecutionMode.SANDBOX,
                 ledger: IdempotencyLedger | None = None,
                 output_sink: Callable[[str, Any], None] | None = None,
                 clock: Callable[[], datetime] | None = None,
                 sandbox_read_outputs: Mapping[str, Any] | None = None):
        self.providers = dict(providers)
        self.workspace_id = str(workspace_id)
        self.automation_id = str(automation_id)
        self.mode = ExecutionMode(mode)
        self.ledger = ledger
        self.output_sink = output_sink
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        # Operator-owned benchmark fixtures may replace READ outputs in sandbox
        # mode.  The provider contract is still checked, but no customer API is
        # contacted.  Production mode deliberately ignores this test-only input.
        self.sandbox_read_outputs = {
            str(step_id): json.loads(json.dumps(value, allow_nan=False))
            for step_id, value in (sandbox_read_outputs or {}).items()
        }

    def execute(
        self, automation: AutomationIR, *, trigger_payload: Mapping[str, Any] | None = None,
    ) -> ManagedRunResult:
        if trigger_payload is not None and not isinstance(trigger_payload, Mapping):
            raise ManagedExecutionError("invalid_trigger_payload")
        # ``$trigger`` is an in-memory pseudo-output. It is never serialized in
        # public run telemetry and remains available to typed ``$ref`` mappings.
        outputs: dict[str, Any] = (
            {"$trigger": json.loads(json.dumps(dict(trigger_payload), allow_nan=False))}
            if trigger_payload is not None else {}
        )
        states: dict[str, str] = {}
        results: list[ManagedStepResult] = []
        run_now = self.clock()
        if not isinstance(run_now, datetime):
            raise ManagedExecutionError("invalid_runtime_clock")
        pending = {step.step_id: step for step in automation.steps}
        ordered: list[AutomationStep] = []
        resolved: set[str] = set()
        while pending:
            ready = [step for step in automation.steps
                     if step.step_id in pending and set(step.depends_on) <= resolved]
            if not ready:  # AutomationIR already rejects cycles.
                raise ManagedExecutionError("invalid_dependency_graph")
            for step in ready:
                ordered.append(step)
                resolved.add(step.step_id)
                del pending[step.step_id]
        for step in ordered:
            if any(states.get(dep) not in {"succeeded", "captured", "skipped_condition"}
                   for dep in step.depends_on):
                states[step.step_id] = "skipped"
                results.append(ManagedStepResult(step.step_id, "skipped", "dependency_failed"))
                continue
            try:
                if not _condition_passes(step.condition, outputs, now=run_now):
                    states[step.step_id] = "skipped_condition"
                    outputs[step.step_id] = None
                    results.append(ManagedStepResult(step.step_id, "skipped_condition"))
                    continue
                items = [None]
                if step.foreach is not None:
                    if set(step.foreach) != {"items", "max_items"}:
                        raise ManagedExecutionError("invalid_foreach")
                    resolved = resolve_value(step.foreach["items"], outputs, now=run_now)
                    maximum = step.foreach["max_items"]
                    if not isinstance(resolved, list) or not isinstance(maximum, int) \
                            or isinstance(maximum, bool) or not 1 <= maximum <= 1000 \
                            or len(resolved) > maximum:
                        raise ManagedExecutionError("foreach_limit")
                    items = resolved
                step_outputs = [self._execute_once(
                    step, resolve_value(step.inputs, outputs, item, now=run_now),
                )
                                for item in items]
                output = step_outputs if step.foreach is not None else step_outputs[0]
                outputs[step.step_id] = output
                if self.output_sink is not None and self.mode is ExecutionMode.PRODUCTION \
                        and step.effect is Effect.READ:
                    self.output_sink(step.step_id, output)
                status = "captured" if step.effect is not Effect.READ and self.mode is ExecutionMode.SANDBOX else "succeeded"
                states[step.step_id] = status
                results.append(ManagedStepResult(step.step_id, status, output_type=type(output).__name__, iterations=len(items)))
            except ManagedExecutionError as exc:
                states[step.step_id] = "failed"
                results.append(ManagedStepResult(step.step_id, "failed", exc.category))
            except Exception as exc:  # noqa: BLE001 - provider text never crosses boundary
                states[step.step_id] = "failed"
                results.append(ManagedStepResult(
                    step.step_id, "failed", provider_error_category(exc),
                ))
        return ManagedRunResult(automation.build_id,
                                "succeeded" if all(state in {"succeeded", "captured", "skipped_condition"} for state in states.values()) else "failed",
                                tuple(results))

    def _execute_once(self, step: AutomationStep, inputs: Mapping[str, Any]) -> Any:
        if step.kind is StepKind.CONTROL:
            try:
                validated = validate_primitive(str(step.operation), inputs)
                if step.operation in {"flow.wait", "flow.subworkflow"}:
                    if self.mode is ExecutionMode.SANDBOX:
                        return {"captured": True, "primitive": step.operation}
                    raise ManagedExecutionError("durable_control_required")
                return execute_instant_primitive(str(step.operation), validated)
            except PrimitiveError as exc:
                raise ManagedExecutionError("invalid_control_primitive") from exc
        provider = self.providers.get(step.provider)
        if provider is None:
            raise ManagedExecutionError("provider_unavailable")
        if step.kind is StepKind.CODE:
            if step.effect is not Effect.READ:
                raise ManagedExecutionError("code_side_effect_blocked")
            resolver = getattr(provider, "effect_for_code", None)
            if resolver is None or resolver(step.runtime, step.runtime_version) != Effect.READ.value:
                raise ManagedExecutionError("runtime_not_certified")
            executor = getattr(provider, "execute_code", None)
            if executor is None:
                raise ManagedExecutionError("runtime_not_certified")
            if (self.mode is ExecutionMode.SANDBOX
                    and step.step_id in self.sandbox_read_outputs):
                return self.sandbox_read_outputs[step.step_id]
            return executor(
                self.workspace_id, step.runtime, step.runtime_version,
                step.source, inputs,
            )
        if step.kind is not StepKind.INTEGRATION_ACTION:
            raise ManagedExecutionError("runtime_not_certified")
        if provider.effect_for_action(step.component_key, step.component_version) != step.effect.value:
            raise ManagedExecutionError("effect_not_certified")
        if step.effect is Effect.DESTRUCTIVE:
            raise ManagedExecutionError("destructive_action_blocked")
        if (self.mode is ExecutionMode.SANDBOX and step.effect is Effect.READ
                and step.step_id in self.sandbox_read_outputs):
            return self.sandbox_read_outputs[step.step_id]
        if self.mode is ExecutionMode.SANDBOX and step.effect is not Effect.READ:
            return {"captured": True, "effect": step.effect.value}
        reservation = None
        if step.effect is Effect.WRITE:
            semantics_reader = getattr(provider, "action_delivery_semantics", None)
            semantics = semantics_reader(step.component_key, step.component_version) \
                if semantics_reader else (
                    "idempotent" if provider.action_is_idempotent(
                        step.component_key, step.component_version,
                    ) else None
                )
            if not step.idempotency_key or semantics not in {"idempotent", "at_most_once"}:
                raise ManagedExecutionError("write_delivery_not_certified")
            if self.ledger is None:
                raise ManagedExecutionError("idempotency_ledger_required")
            fingerprint = hashlib.sha256(json.dumps(
                inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                allow_nan=False,
            ).encode("utf-8")).hexdigest()
            reservation = self.ledger.prepare(
                self.automation_id, f"{step.step_id}:{step.idempotency_key}:{fingerprint}",
            )
            if reservation is None:
                status_reader = getattr(self.ledger, "status", None)
                prior = status_reader(
                    self.automation_id, f"{step.step_id}:{step.idempotency_key}:{fingerprint}",
                ) if status_reader else "sent"
                if prior != "sent":
                    raise ManagedExecutionError("ambiguous_prior_write")
                return {"deduplicated": True}
        try:
            output = provider.execute_action(self.workspace_id, step.component_key,
                                             step.component_version, step.account_ref, inputs)
        except Exception:
            if reservation is not None:
                self.ledger.settle(self.automation_id, reservation, succeeded=False)
            raise
        if reservation is not None:
            self.ledger.settle(self.automation_id, reservation, succeeded=True)
        return output
