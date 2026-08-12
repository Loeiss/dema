"""Certified runtime preflight, compilation, execution and observation.

This module is the narrow bridge between provider-neutral planning and runtime
adapters.  A logical step is routed *before* a provider compiler is called.
The resulting provider-locked IR is then validated again before any provider
call, so a graph cannot be half-executed or silently moved to another runtime.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any, Mapping, Protocol

try:  # Package import in the app; flat import in legacy eval scripts.
    from .automation_ir import AutomationIR, AutomationStep, Effect
    from .execution_router import (
        ExecutionProvider,
        ExecutionResult,
        ExecutionRouter,
        ExecutionStatus,
    )
    from .lifecycle import ExecutionObservation, LifecycleMonitor, RecoveryDecision
    from .runtime_selector import (
        Runtime,
        RuntimeDecision,
        RuntimeRequest,
        RuntimeSelector,
        SelectionMode,
        TaskKind,
        request_from_ir_step,
    )
except ImportError:  # pragma: no cover - legacy flat imports
    from automation_ir import AutomationIR, AutomationStep, Effect
    from execution_router import ExecutionProvider, ExecutionResult, ExecutionRouter, ExecutionStatus
    from lifecycle import ExecutionObservation, LifecycleMonitor, RecoveryDecision
    from runtime_selector import (
        Runtime,
        RuntimeDecision,
        RuntimeRequest,
        RuntimeSelector,
        SelectionMode,
        TaskKind,
        request_from_ir_step,
    )


_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")


def _identifier(value: Any, path: str) -> str:
    text = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(text):
        raise ValueError(f"{path} must be a valid bounded identifier")
    return text


class _FrozenLogicalDict(dict):
    """JSON-shaped mapping a compiler can read but cannot mutate in place."""

    @staticmethod
    def _immutable(*_args: Any, **_kwargs: Any) -> None:
        raise TypeError("logical automation values are immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    __ior__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable


def _freeze_logical(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _FrozenLogicalDict({
            str(key): _freeze_logical(item) for key, item in value.items()
        })
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_logical(item) for item in value)
    return value


@dataclass(frozen=True)
class LogicalStep:
    """Provider-neutral step passed to runtime selection before compilation.

    ``component_key`` and ``component_version`` describe an optional exact
    Pipedream candidate certificate.  They do not lock the request to
    Pipedream: n8n may still win on certification and measured reliability and
    compile the same logical ``operation`` to a different provider component.
    Credentials are deliberately absent; ``account_ref`` is opaque.
    """

    step_id: str
    kind: TaskKind
    effect: Effect
    operation: str
    service: str | None = None
    inputs: Mapping[str, Any] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    account_ref: str | None = None
    component_key: str | None = None
    component_version: str | None = None
    condition: Mapping[str, Any] | None = None
    foreach: Mapping[str, Any] | None = None
    idempotency_key: str | None = None
    runtime: str | None = None
    runtime_version: str | None = None
    source: str | None = None

    def __post_init__(self) -> None:
        request = RuntimeRequest(
            step_id=self.step_id,
            kind=self.kind,
            effect=self.effect,
            service=self.service,
            component_key=self.component_key,
            component_version=self.component_version,
        )
        object.__setattr__(self, "step_id", request.step_id)
        object.__setattr__(self, "kind", request.kind)
        object.__setattr__(self, "effect", request.effect)
        object.__setattr__(self, "service", request.service)
        object.__setattr__(self, "component_key", request.component_key)
        object.__setattr__(self, "component_version", request.component_version)
        operation = str(self.operation or "").strip()
        if not operation or len(operation) > 200:
            raise ValueError("operation must be a non-empty bounded string")
        object.__setattr__(self, "operation", operation)
        if not isinstance(self.inputs, Mapping):
            raise ValueError("inputs must be a mapping")
        # AutomationStep performs the authoritative JSON and secret validation
        # after compilation. Deep immutability prevents an injected compiler
        # from rewriting the provider-neutral request before that validation;
        # a legitimate compiler may still build a transformed output mapping.
        object.__setattr__(self, "inputs", _freeze_logical(self.inputs))
        for field_name in ("condition", "foreach"):
            raw = getattr(self, field_name)
            if raw is not None:
                if not isinstance(raw, Mapping):
                    raise ValueError(f"{field_name} must be a mapping")
                object.__setattr__(self, field_name, _freeze_logical(raw))
        if self.idempotency_key is not None:
            key = str(self.idempotency_key).strip()
            if not key or len(key) > 500:
                raise ValueError("idempotency_key invalid")
            object.__setattr__(self, "idempotency_key", key)
        if not isinstance(self.depends_on, (list, tuple)):
            raise ValueError("depends_on must be an array")
        dependencies = tuple(
            _identifier(value, f"depends_on[{index}]")
            for index, value in enumerate(self.depends_on)
        )
        if len(dependencies) != len(set(dependencies)):
            raise ValueError("depends_on must not contain duplicates")
        if request.step_id in dependencies:
            raise ValueError("a logical step cannot depend on itself")
        object.__setattr__(self, "depends_on", dependencies)
        if self.account_ref is not None:
            object.__setattr__(
                self,
                "account_ref",
                _identifier(self.account_ref, "account_ref"),
            )
        if self.kind is TaskKind.CODE:
            for field_name in ("runtime", "runtime_version", "source"):
                value = str(getattr(self, field_name) or "").strip()
                if not value:
                    raise ValueError(f"{field_name} required for code")
                object.__setattr__(self, field_name, value)
            if self.component_key is not None or self.account_ref is not None:
                raise ValueError("code cannot carry an integration account/component")
        elif any(value is not None for value in (
            self.runtime, self.runtime_version, self.source,
        )):
            raise ValueError("runtime fields are reserved for code")
        if self.kind is TaskKind.CONTROL and (
            self.service is not None or self.component_key is not None
            or self.account_ref is not None or self.effect is not Effect.READ
        ):
            raise ValueError("control steps are credential-free Fluxo reads")

    def routing_request(self) -> RuntimeRequest:
        """Return the unlocked request consumed by the runtime selector."""
        return RuntimeRequest(
            step_id=self.step_id,
            kind=self.kind,
            effect=self.effect,
            service=self.service,
            component_key=self.component_key,
            component_version=self.component_version,
            required_runtime=None,
        )


@dataclass(frozen=True)
class LogicalAutomation:
    """Small provider-neutral dependency graph awaiting runtime compilation."""

    build_id: str
    steps: tuple[LogicalStep, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "build_id", _identifier(self.build_id, "build_id"))
        if not isinstance(self.steps, (list, tuple)) or not self.steps:
            raise ValueError("steps must be a non-empty array")
        steps = tuple(self.steps)
        if not all(isinstance(step, LogicalStep) for step in steps):
            raise ValueError("steps must contain LogicalStep values")
        ids = [step.step_id for step in steps]
        if len(ids) != len(set(ids)):
            raise ValueError("logical step ids must be unique")
        known = set(ids)
        dependencies = {step.step_id: set(step.depends_on) for step in steps}
        for step_id, required in dependencies.items():
            missing = required - known
            if missing:
                raise ValueError(
                    f"logical step {step_id!r} has unknown dependencies"
                )
        remaining = set(known)
        resolved: set[str] = set()
        while remaining:
            ready = {
                step_id for step_id in remaining
                if dependencies[step_id] <= resolved
            }
            if not ready:
                raise ValueError("logical step dependencies must be acyclic")
            resolved.update(ready)
            remaining -= ready
        object.__setattr__(self, "steps", steps)


class RuntimeCompiler(Protocol):
    """Pure adapter compiler selected only after runtime arbitration."""

    def compile_step(self, step: LogicalStep) -> AutomationStep:
        """Compile one logical step to strict, provider-locked IR."""


def _public_shape(value: Any) -> dict[str, Any]:
    """Describe output structure without field names, values or sample data."""
    if value is None:
        return {"type": "null"}
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, (int, float)):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if isinstance(value, Mapping):
        return {"type": "object"}
    if isinstance(value, (list, tuple, set, frozenset)):
        return {"type": "array"}
    return {"type": "opaque"}


@dataclass(frozen=True)
class RoutedExecution:
    """Internal outcome with a metadata-only public serializer.

    ``results`` remain available in-process for deterministic repair and test
    assertions.  They may contain sanitized business output, so ``to_dict``
    never exposes them and emits status/category/shape only.
    """

    decisions: tuple[RuntimeDecision, ...]
    results: tuple[ExecutionResult, ...]
    recovery: tuple[RecoveryDecision, ...]
    monitoring_ok: bool

    @property
    def succeeded(self) -> bool:
        """Whether every step executed successfully and monitoring stayed live."""
        return self.monitoring_ok and bool(self.results) and all(
            result.status is ExecutionStatus.SUCCEEDED for result in self.results
        )

    def to_dict(self) -> dict[str, Any]:
        """Return metadata-only build telemetry without business output/PII."""
        return {
            "succeeded": self.succeeded,
            "monitoring_ok": self.monitoring_ok,
            "decisions": [decision.to_dict() for decision in self.decisions],
            "results": [
                {
                    "status": result.status.value,
                    "error_category": result.error_category,
                    "shape": _public_shape(result.output),
                }
                for result in self.results
            ],
            "recovery": [decision.to_dict() for decision in self.recovery],
        }


class RuntimeOrchestrator:
    """Route logical steps, validate compiled IR, then execute safe reads."""

    def __init__(
        self,
        selector: RuntimeSelector,
        providers: Mapping[str, ExecutionProvider],
        *,
        workspace_id: str,
        automation_id: str,
        monitor: LifecycleMonitor | None = None,
        mode: str = "sandbox",
    ):
        if not isinstance(workspace_id, str) or not workspace_id.strip() \
                or len(workspace_id.strip()) > 200:
            raise ValueError("workspace_id must be a non-empty bounded string")
        if not isinstance(automation_id, str) or not automation_id.strip() \
                or len(automation_id.strip()) > 200:
            raise ValueError("automation_id must be a non-empty string")
        self._selector = selector
        self._providers = dict(providers)
        self._workspace_id = workspace_id.strip()
        self._automation_id = automation_id.strip()
        self._monitor = monitor
        self._mode = mode

    @staticmethod
    def _blocked_result(build_id: str, step, category: str, reason: str) -> ExecutionResult:
        return ExecutionResult(
            build_id=build_id,
            step_id=step.step_id,
            provider=step.provider,
            status=ExecutionStatus.FAILED,
            error_category=category,
            output={"reason": reason},
        )

    @staticmethod
    def _logical_result(
        build_id: str,
        step: LogicalStep,
        decision: RuntimeDecision,
        *,
        status: ExecutionStatus,
        category: str,
        reason: str,
    ) -> ExecutionResult:
        return ExecutionResult(
            build_id=build_id,
            step_id=step.step_id,
            provider=(
                decision.selected.value
                if decision.selected is not None
                else "runtime_router"
            ),
            status=status,
            error_category=category,
            output={"reason": reason},
        )

    @staticmethod
    def _precompile_failure(
        automation: LogicalAutomation,
        decisions: tuple[RuntimeDecision, ...],
        own_failures: Mapping[str, tuple[str, str]],
    ) -> RoutedExecution:
        """Fail the graph before compilation/provider execution, all-or-nothing."""
        by_step = {decision.step_id: decision for decision in decisions}
        results: list[ExecutionResult] = []
        for step in automation.steps:
            decision = by_step[step.step_id]
            failure = own_failures.get(step.step_id)
            if failure is None:
                results.append(RuntimeOrchestrator._logical_result(
                    automation.build_id,
                    step,
                    decision,
                    status=ExecutionStatus.SKIPPED,
                    category="graph_preflight_failed",
                    reason="another_step_failed_preflight",
                ))
            else:
                category, reason = failure
                results.append(RuntimeOrchestrator._logical_result(
                    automation.build_id,
                    step,
                    decision,
                    status=ExecutionStatus.FAILED,
                    category=category,
                    reason=reason,
                ))
        return RoutedExecution(
            decisions=decisions,
            results=tuple(results),
            recovery=(),
            monitoring_ok=True,
        )

    def _validate_compilation(
        self,
        logical: LogicalStep,
        selected: Runtime,
        compiled: AutomationStep,
    ) -> None:
        """Prove that a compiler did not change ownership or semantics."""
        if not isinstance(compiled, AutomationStep):
            raise TypeError("compiler must return an AutomationStep")
        if compiled.step_id != logical.step_id:
            raise ValueError("compiler changed step_id")
        if compiled.effect is not logical.effect:
            raise ValueError("compiler changed effect")
        if compiled.depends_on != logical.depends_on:
            raise ValueError("compiler changed dependencies")
        if compiled.provider.lower() != selected.value:
            raise ValueError("compiler returned another provider")
        # Account references are tenant-bound credential handles. A compiler
        # may legitimately reshape provider inputs, but it must never select a
        # different credential (or add one to a public action).
        if compiled.account_ref != logical.account_ref:
            raise ValueError("compiler changed account_ref")

        locked_request = request_from_ir_step(compiled)
        if locked_request.required_runtime is not selected:
            raise ValueError("compiled IR is locked to another runtime")
        if locked_request.kind is not logical.kind:
            raise ValueError("compiler changed task kind")
        if selected is Runtime.PIPEDREAM:
            if locked_request.action_contract != logical.routing_request().action_contract:
                raise ValueError("compiler changed exact Pipedream action contract")
        locked_decision = self._selector.select(
            locked_request,
            mode=SelectionMode.EXECUTION,
        )
        if not locked_decision.executable or locked_decision.selected is not selected:
            raise ValueError("compiled IR no longer satisfies runtime certification")

    def route_compile_execute(
        self,
        automation: LogicalAutomation,
        compilers: Mapping[Runtime | str, RuntimeCompiler],
    ) -> RoutedExecution:
        """Select runtime first, then compile and execute validated locked IR.

        Selection and compiler availability are checked for the whole graph
        before the first compiler is called.  Compilers are injected pure
        adapters; provider calls remain exclusively inside ``ExecutionRouter``.
        """
        if not isinstance(automation, LogicalAutomation):
            raise TypeError("automation must be a LogicalAutomation")
        normalized_compilers: dict[Runtime, RuntimeCompiler] = {}
        for key, compiler in compilers.items():
            runtime = Runtime(key)
            if runtime in normalized_compilers:
                raise ValueError(f"duplicate compiler for {runtime.value}")
            normalized_compilers[runtime] = compiler

        decisions = self._selector.select_many(
            (step.routing_request() for step in automation.steps),
            mode=SelectionMode.EXECUTION,
        )
        failures: dict[str, tuple[str, str]] = {}
        for decision in decisions:
            if not decision.executable or decision.selected is None:
                failures[decision.step_id] = (
                    "runtime_not_certified",
                    decision.reason,
                )
            elif decision.selected not in normalized_compilers:
                failures[decision.step_id] = (
                    "runtime_compiler_unavailable",
                    "compiler_adapter_missing",
                )
        if failures:
            return self._precompile_failure(automation, decisions, failures)

        compiled_steps: list[AutomationStep] = []
        compile_failure: dict[str, tuple[str, str]] = {}
        for logical, decision in zip(automation.steps, decisions, strict=True):
            # The checks above prove this for the type checker and at runtime.
            assert decision.selected is not None
            compiler = normalized_compilers[decision.selected]
            try:
                compiled = compiler.compile_step(logical)
                self._validate_compilation(logical, decision.selected, compiled)
            except Exception:  # noqa: BLE001 - fail closed without leaking compiler data
                compile_failure[logical.step_id] = (
                    "runtime_compilation_failed",
                    "compiled_ir_validation_failed",
                )
                break
            compiled_steps.append(compiled)
        if compile_failure:
            return self._precompile_failure(automation, decisions, compile_failure)

        locked_automation = AutomationIR(
            build_id=automation.build_id,
            steps=tuple(compiled_steps),
        )
        executed = self.execute(locked_automation)
        # Public decisions describe the true provider-neutral arbitration, not
        # the subsequent provider-lock verification performed by execute().
        return RoutedExecution(
            decisions=decisions,
            results=executed.results,
            recovery=executed.recovery,
            monitoring_ok=executed.monitoring_ok,
        )

    def execute(self, automation: AutomationIR) -> RoutedExecution:
        """Execute an already compiled IR after provider-lock verification."""
        if not isinstance(automation, AutomationIR):
            raise TypeError("automation must be an AutomationIR")
        decisions = self._selector.select_many(
            (request_from_ir_step(step) for step in automation.steps),
            mode=SelectionMode.EXECUTION,
        )

        blocked = [decision for decision in decisions if not decision.executable]
        unavailable = [
            step for step in automation.steps if step.provider not in self._providers
        ]
        if blocked or unavailable:
            blocked_ids = {decision.step_id: decision.reason for decision in blocked}
            unavailable_ids = {step.step_id for step in unavailable}
            preflight_results: list[ExecutionResult] = []
            for step in automation.steps:
                if step.step_id in unavailable_ids:
                    preflight_results.append(self._blocked_result(
                        automation.build_id,
                        step,
                        "runtime_provider_unavailable",
                        "provider_adapter_missing",
                    ))
                elif step.step_id in blocked_ids:
                    preflight_results.append(self._blocked_result(
                        automation.build_id,
                        step,
                        "runtime_not_certified",
                        blocked_ids[step.step_id],
                    ))
                else:
                    # The graph is intentionally all-or-nothing: an eligible
                    # step is not executed when another preflight fails, but it
                    # must not be mislabelled as faulty or sent to repair.
                    preflight_results.append(ExecutionResult(
                        build_id=automation.build_id,
                        step_id=step.step_id,
                        provider=step.provider,
                        status=ExecutionStatus.SKIPPED,
                        error_category="graph_preflight_failed",
                        output={"reason": "another_step_failed_preflight"},
                    ))
            results = tuple(preflight_results)
        else:
            router = ExecutionRouter(
                self._providers,
                workspace_id=self._workspace_id,
                mode=self._mode,
            )
            results = tuple(router.execute(automation))

        recovery: list[RecoveryDecision] = []
        monitoring_ok = True
        if self._monitor is not None:
            effects = {step.step_id: step.effect for step in automation.steps}
            for result in results:
                try:
                    recovery.append(self._monitor.observe(ExecutionObservation(
                        workspace_id=self._workspace_id,
                        automation_id=self._automation_id,
                        build_id=result.build_id,
                        step_id=result.step_id,
                        provider=result.provider,
                        status=result.status,
                        effect=effects[result.step_id],
                        error_category=result.error_category,
                    )))
                except Exception:  # noqa: BLE001 - monitoring failure becomes explicit state
                    monitoring_ok = False
        return RoutedExecution(
            decisions=tuple(decisions),
            results=results,
            recovery=tuple(recovery),
            monitoring_ok=monitoring_ok,
        )
