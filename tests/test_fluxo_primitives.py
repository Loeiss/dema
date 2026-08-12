from __future__ import annotations

from eval.automation_ir import (AutomationIR, AutomationStep, AutomationTrigger,
                                Effect, StepKind, TriggerKind)
from eval.fluxo_primitives import PrimitiveError, execute_instant_primitive
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor


def test_aggregate_and_pagination_are_bounded_and_deterministic() -> None:
    assert execute_instant_primitive(
        "data.aggregate", {"items": [{"amount": 2}, {"amount": 4}],
                           "field": "amount", "function": "average"},
    ) == {"value": 3.0}
    assert execute_instant_primitive(
        "data.paginate", {"items": [1, 2, 3, 4, 5], "page_size": 2, "page_number": 2},
    ) == {"items": [3, 4], "page_number": 2, "has_more": True}
    try:
        execute_instant_primitive("data.paginate", {"items": [], "page_size": 0})
    except PrimitiveError:
        pass
    else:  # pragma: no cover
        raise AssertionError("unbounded pagination accepted")


def test_table_projection_has_a_bounded_deterministic_schema() -> None:
    projected = execute_instant_primitive("data.project_table", {
        "items": [{"contact": {"id": "c-1", "score": "84"}}],
        "columns": [
            {"key": "contact_id", "path": "contact.id", "type": "string"},
            {"key": "score", "path": ["contact", "score"], "type": "number"},
        ],
        "max_rows": 20,
    })
    assert projected == {"rows": [{"contact_id": "c-1", "score": 84.0}]}
    try:
        execute_instant_primitive("data.project_table", {
            "items": [{"id": "c-1", "secret": "x"}],
            "columns": [{"key": "id", "path": ["missing"], "type": "string"}],
        })
    except PrimitiveError:
        pass
    else:  # pragma: no cover
        raise AssertionError("missing projection path accepted")


def test_table_projection_accepts_the_immutable_ir_representation() -> None:
    step = AutomationStep(
        step_id="project", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="data.project_table", inputs={
            "items": [],
            "columns": [{"key": "id", "path": ["id"], "type": "string"}],
        },
    )
    assert execute_instant_primitive(step.operation, step.inputs) == {"rows": []}


def test_control_step_roundtrips_and_executes_without_provider() -> None:
    step = AutomationStep(
        step_id="aggregate", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="data.aggregate",
        inputs={"items": [1, 2, 3], "function": "sum"},
    )
    restored = AutomationStep.from_dict(step.to_dict())
    assert restored.operation == "data.aggregate"
    automation = AutomationIR(
        "control-build", (restored,),
        trigger=AutomationTrigger(TriggerKind.SCHEDULE, {"interval_seconds": 300}),
    )
    outcome = ManagedGraphExecutor(
        {}, workspace_id="workspace-a", automation_id="automation-a",
        mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert outcome.status == "succeeded"


def test_durable_controls_are_proved_in_sandbox_but_never_block_a_worker() -> None:
    step = AutomationStep(
        step_id="wait", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="flow.wait", inputs={"seconds": 3600},
    )
    automation = AutomationIR("wait-build", (step,))
    sandbox = ManagedGraphExecutor(
        {}, workspace_id="workspace-a", automation_id="automation-a",
        mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    production = ManagedGraphExecutor(
        {}, workspace_id="workspace-a", automation_id="automation-a",
        mode=ExecutionMode.PRODUCTION,
    ).execute(automation)
    assert sandbox.status == "succeeded"
    assert production.status == "failed"
    assert production.steps[0].error_category == "durable_control_required"
