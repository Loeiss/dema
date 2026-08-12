from __future__ import annotations

from eval.automation_ir import (AutomationIR, AutomationStep, AutomationTrigger, Effect,
                                StepKind, TriggerKind)
from eval.mini_software import (MiniSoftwareError, MiniSoftwareSpec,
                                compile_mini_software,
                                compile_projected_mini_software)


def _automation(effect=Effect.READ):
    return AutomationIR("build-app", (AutomationStep(
        step_id="normalize_messages", kind=StepKind.CODE, effect=effect,
        provider="isolated_code", runtime="python", runtime_version="1.0.0",
        source="print('{}')", inputs={},
    ),), trigger=AutomationTrigger(TriggerKind.SCHEDULE, {"interval_seconds": 900}))


def _payload():
    return {
        "name": "Journal des emails",
        "tables": [{
            "table_id": "emails", "label": "Emails",
            "source_step": "normalize_messages", "source_path": ["rows"],
            "primary_key": "message_id", "columns": [
                {"key": "message_id", "label": "Message", "type": "string"},
                {"key": "sender", "label": "Expéditeur", "type": "string"},
                {"key": "received_at", "label": "Reçu", "type": "datetime"},
            ],
        }],
        "views": [
            {"view_id": "email_table", "label": "Derniers emails", "type": "table",
             "table_id": "emails", "fields": ["sender", "received_at"]},
            {"view_id": "email_count", "label": "Nombre", "type": "metric",
             "table_id": "emails", "fields": ["message_id"], "aggregation": "count"},
        ],
    }


def test_compiles_bounded_manifest_but_keeps_publication_closed():
    result = compile_mini_software(MiniSoftwareSpec.from_dict(_payload()), _automation())
    assert result["schema_version"] == 1
    assert result["runtime_ready"] is False
    assert result["roles"] == {"owner": ["read", "configure"], "member": ["read"]}


def test_rejects_unknown_fields_code_and_schema_escape():
    for mutate in (
        lambda value: value.update({"sql": "DROP TABLE users"}),
        lambda value: value["views"][0]["fields"].append("secret"),
        lambda value: value["tables"][0]["columns"][0].update({"type": "html"}),
    ):
        payload = _payload(); mutate(payload)
        try:
            MiniSoftwareSpec.from_dict(payload)
        except MiniSoftwareError:
            pass
        else:  # pragma: no cover
            raise AssertionError("manifeste non borné accepté")


def test_rejects_write_output_as_application_data_source():
    try:
        compile_mini_software(MiniSoftwareSpec.from_dict(_payload()), _automation(Effect.WRITE))
    except MiniSoftwareError:
        pass
    else:  # pragma: no cover
        raise AssertionError("sortie write exposée comme donnée applicative")


def test_generated_app_requires_an_exact_project_table_schema():
    projection = AutomationIR("build-app", (AutomationStep(
        step_id="normalize_messages", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="data.project_table", inputs={
            "items": [], "columns": [
                {"key": "message_id", "path": ["id"], "type": "string"},
                {"key": "sender", "path": ["sender"], "type": "string"},
                {"key": "received_at", "path": ["received_at"], "type": "datetime"},
            ],
        },
    ),))
    payload = _payload()
    payload["tables"][0]["source_path"] = ["rows"]
    result = compile_projected_mini_software(
        MiniSoftwareSpec.from_dict(payload), projection,
    )
    assert result["runtime_ready"] is False
    payload["tables"][0]["columns"][1]["type"] = "number"
    try:
        compile_projected_mini_software(MiniSoftwareSpec.from_dict(payload), projection)
    except MiniSoftwareError:
        pass
    else:  # pragma: no cover
        raise AssertionError("mismatched projected schema accepted")
