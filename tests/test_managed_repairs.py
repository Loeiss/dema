from __future__ import annotations

import pytest

from eval.automation_ir import AutomationIR, AutomationStep, AutomationTrigger, Effect, StepKind, TriggerKind
from eval.managed_repairs import ManagedRepairError, repair_missing_reference_dependency


def _graph() -> AutomationIR:
    return AutomationIR(
        build_id="build-before",
        trigger=AutomationTrigger(TriggerKind.SCHEDULE, {"interval_seconds": 300}),
        steps=(
            AutomationStep(
                step_id="source", kind=StepKind.INTEGRATION_ACTION,
                effect=Effect.READ, provider="composio",
                component_key="source.read", component_version="1.0.0",
            ),
            AutomationStep(
                step_id="sink", kind=StepKind.INTEGRATION_ACTION,
                effect=Effect.WRITE, provider="composio",
                component_key="sink.write", component_version="1.0.0",
                account_ref="owned", inputs={
                    "value": {"$ref": {"step": "source", "path": ["items"]}},
                }, idempotency_key="cycle",
            ),
        ),
    )


def test_missing_reference_dependency_is_added_without_changing_values_or_effects() -> None:
    before = _graph()
    repaired = repair_missing_reference_dependency(before, {
        "repair_class": "dataflow", "error_category": "missing_step_output",
        "step_id": "sink",
    })
    assert repaired.steps[1].depends_on == ("source",)
    assert repaired.steps[1].inputs == before.steps[1].inputs
    assert repaired.steps[1].effect is Effect.WRITE
    assert repaired.steps[1].idempotency_key == "cycle"
    assert repaired.build_id != before.build_id


@pytest.mark.parametrize("context", [
    {"repair_class": "logic", "error_category": "runtime_error", "step_id": "sink"},
    {"repair_class": "dataflow", "error_category": "missing_step_output", "step_id": "source"},
    {"repair_class": "dataflow", "error_category": "missing_step_output", "step_id": "absent"},
])
def test_unknown_or_noop_repairs_fail_closed(context) -> None:
    with pytest.raises(ManagedRepairError):
        repair_missing_reference_dependency(_graph(), context)
