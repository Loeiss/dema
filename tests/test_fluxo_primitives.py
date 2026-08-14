from __future__ import annotations

from eval.automation_ir import (
    AutomationIR,
    AutomationStep,
    AutomationTrigger,
    Effect,
    StepKind,
    TriggerKind,
)
from eval.fluxo_primitives import (
    PrimitiveError,
    execute_instant_primitive,
    validate_primitive,
)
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


def test_filter_supports_bounded_exact_conditions_and_safe_paths() -> None:
    items = [
        {
            "profile": {"status": "open", "score": 82, "tier": "gold"},
            "externalId": "ext-1",
        },
        {"profile": {"status": "open", "score": 40, "tier": "bronze"}},
        {"profile": {"status": "closed", "score": 95, "tier": "gold"}},
    ]
    inputs = {
        "items": items,
        "conditions": [
            {"path": "profile.status", "operator": "equals", "value": "open"},
            {"path": ["profile", "score"], "operator": "gte", "value": 70},
            {"path": "profile.tier", "operator": "in", "value": ["gold", "silver"]},
            {"path": "profile.status", "operator": "not_equals", "value": "closed"},
        ],
        "combinator": "and",
        "max_items": 10,
    }

    validated = validate_primitive("data.filter", inputs)
    assert validated["conditions"][0]["path"] == ["profile", "status"]
    assert execute_instant_primitive("data.filter", inputs) == {"items": [items[0]]}

    assert execute_instant_primitive("data.filter", {
        "items": items,
        "conditions": [
            {"path": ["externalId"], "operator": "exists"},
            {"path": ["profile", "score"], "operator": "lt", "value": 50},
        ],
        "combinator": "or",
    }) == {"items": [items[0], items[1]]}


def test_deduplicate_is_bounded_deterministic_and_reports_counts() -> None:
    first = {"email": " Alice@Example.test ", "name": "Alice initiale"}
    duplicate = {"email": "alice@example.test", "name": "Alice récente"}
    bob = {"email": "bob@example.test", "name": "Bob"}
    inputs = {
        "items": [first, duplicate, bob],
        "key_paths": [["email"]],
        "normalize": "casefold_trim",
        "keep": "first",
        "max_items": 10,
    }
    assert execute_instant_primitive("data.deduplicate", inputs) == {
        "items": [first, bob],
        "input_count": 3,
        "output_count": 2,
        "duplicate_count": 1,
    }
    inputs["keep"] = "last"
    assert execute_instant_primitive("data.deduplicate", inputs)["items"] == [
        duplicate, bob,
    ]


def test_deduplicate_rejects_missing_unsafe_or_ambiguous_keys() -> None:
    invalid = [
        {"items": [], "key_paths": []},
        {"items": [], "key_paths": [["__proto__"]]},
        {"items": [], "key_paths": [["email"], ["email"]]},
        {"items": [{"name": "Alice"}], "key_paths": [["email"]]},
        {"items": [{"email": "   "}], "key_paths": [["email"]],
         "normalize": "casefold_trim"},
        {"items": [{"id": 1}], "key_paths": [["id"]],
         "normalize": "casefold_trim"},
        {"items": [{"email": "a"}, {"email": "b"}],
         "key_paths": [["email"]], "max_items": 1},
    ]
    for inputs in invalid:
        try:
            execute_instant_primitive("data.deduplicate", inputs)
        except PrimitiveError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"unsafe deduplication accepted: {inputs!r}")


def test_deduplicate_control_step_roundtrips() -> None:
    step = AutomationStep(
        step_id="deduplicate", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="data.deduplicate", inputs={
            "items": [{"email": "a@example.test"}],
            "key_paths": [["email"]],
        },
    )
    restored = AutomationStep.from_dict(step.to_dict())
    assert restored.operation == "data.deduplicate"
    assert execute_instant_primitive(restored.operation, restored.inputs)[
        "output_count"
    ] == 1


def test_filter_numeric_comparisons_are_exact_and_deterministic() -> None:
    cases = {
        "lt": [1],
        "lte": [1, 2],
        "gt": [3],
        "gte": [2, 3],
    }
    items = [{"value": 1}, {"value": 2}, {"value": 3}]
    for operator, expected in cases.items():
        result = execute_instant_primitive("data.filter", {
            "items": items,
            "conditions": [
                {"path": ["value"], "operator": operator, "value": 2},
            ],
        })
        assert [row["value"] for row in result["items"]] == expected


def test_filter_contract_rejects_unbounded_or_executable_conditions() -> None:
    invalid_inputs = [
        {
            "items": [], "conditions": [],
        },
        {
            "items": [],
            "conditions": [
                {"path": ["value"], "operator": "regex", "value": ".*"},
            ],
        },
        {
            "items": [],
            "conditions": [
                {"path": ["value"], "operator": "equals", "value": 1,
                 "code": "return true"},
            ],
        },
        {
            "items": [],
            "conditions": [{"path": ["safe.field"], "operator": "exists"}],
        },
        {
            "items": [],
            "conditions": [{"path": ["__proto__"], "operator": "exists"}],
        },
        {
            "items": [],
            "conditions": [{"path": ["value"], "operator": "in", "value": []}],
        },
        {
            "items": [],
            "conditions": [
                {"path": ["value"], "operator": "in", "value": [1, "1"]},
            ],
        },
        {
            "items": [],
            "conditions": [{"path": ["value"], "operator": "lt", "value": "2"}],
        },
        {
            "items": [],
            "conditions": [{"path": ["value"], "operator": "exists"}],
            "combinator": "xor",
        },
        {
            "items": [],
            "conditions": [{"path": ["value"], "operator": "exists"}],
            "max_items": 10_001,
        },
        {
            "items": [],
            "conditions": [
                {"path": ["value"], "operator": "exists"} for _ in range(21)
            ],
        },
    ]
    for inputs in invalid_inputs:
        try:
            validate_primitive("data.filter", inputs)
        except PrimitiveError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"unsafe filter accepted: {inputs!r}")


def test_filter_exists_accepts_explicit_presence_and_absence() -> None:
    items = [{"email": "a@example.test"}, {"name": "sans email"}]
    present = execute_instant_primitive("data.filter", {
        "items": items,
        "conditions": [
            {"path": ["email"], "operator": "exists", "value": True},
        ],
    })
    absent = execute_instant_primitive("data.filter", {
        "items": items,
        "conditions": [
            {"path": ["email"], "operator": "exists", "value": False},
        ],
    })
    assert present == {"items": [items[0]]}
    assert absent == {"items": [items[1]]}


def test_filter_exists_rejects_non_boolean_value() -> None:
    try:
        validate_primitive("data.filter", {
            "items": [],
            "conditions": [
                {"path": ["email"], "operator": "exists", "value": "yes"},
            ],
        })
    except PrimitiveError as exc:
        assert "valeur de filtre invalide" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("non-boolean exists value accepted")


def test_filter_execution_fails_closed_on_bad_data_or_limits() -> None:
    invalid_inputs = [
        {
            "items": [{"other": 1}],
            "conditions": [{"path": ["value"], "operator": "equals", "value": 1}],
        },
        {
            "items": [{"value": "2"}],
            "conditions": [{"path": ["value"], "operator": "gte", "value": 2}],
        },
        {
            "items": [{"nested": 1}],
            "conditions": [{"path": ["nested", "value"], "operator": "exists"}],
        },
        {
            "items": [{"value": 1}, {"value": 2}],
            "conditions": [{"path": ["value"], "operator": "exists"}],
            "max_items": 1,
        },
    ]
    for inputs in invalid_inputs:
        try:
            execute_instant_primitive("data.filter", inputs)
        except PrimitiveError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"invalid filter data accepted: {inputs!r}")


def test_filter_accepts_the_immutable_ir_representation() -> None:
    assert execute_instant_primitive("data.filter", {
        "items": ({"state": "ready"}, {"state": "pending"}),
        "conditions": (
            {"path": ("state",), "operator": "equals", "value": "ready"},
        ),
    }) == {"items": [{"state": "ready"}]}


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


def test_table_projection_accepts_safe_provider_camel_case_source_paths() -> None:
    inputs = {
        "items": [{
            "file": {
                "mimeType": "application/pdf",
                "createdTime": "2026-08-13T09:30:00Z",
                "webViewLink": "https://example.test/file/1",
            },
        }],
        "columns": [
            {"key": "mime_type", "path": "file.mimeType", "type": "string"},
            {"key": "created_time", "path": ["file", "createdTime"],
             "type": "datetime"},
            {"key": "web_view_link", "path": ["file", "webViewLink"],
             "type": "string"},
        ],
    }

    validated = validate_primitive("data.project_table", inputs)
    assert validated["columns"][0]["path"] == ["file", "mimeType"]
    assert execute_instant_primitive("data.project_table", inputs) == {
        "rows": [{
            "mime_type": "application/pdf",
            "created_time": "2026-08-13T09:30:00Z",
            "web_view_link": "https://example.test/file/1",
        }],
    }


def test_table_projection_keeps_output_keys_in_snake_case() -> None:
    for key in ("mimeType", "__proto__", "constructor", "prototype"):
        try:
            validate_primitive("data.project_table", {
                "items": [],
                "columns": [
                    {"key": key, "path": ["mimeType"], "type": "string"},
                ],
            })
        except PrimitiveError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"unsafe output key accepted: {key!r}")


def test_table_projection_rejects_unsafe_source_paths() -> None:
    unsafe_paths = [
        ["__proto__"],
        ["constructor"],
        ["prototype"],
        ["safe", "__proto__"],
        ["safe.field"],
        ["$json"],
        ["{{item}}"],
        ["items[0]"],
        ["safe..field"],
        "safe.constructor",
        "safe..field",
    ]
    for path in unsafe_paths:
        try:
            validate_primitive("data.project_table", {
                "items": [],
                "columns": [{"key": "value", "path": path, "type": "string"}],
            })
        except PrimitiveError:
            pass
        else:  # pragma: no cover
            raise AssertionError(f"unsafe source path accepted: {path!r}")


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


def test_filter_control_step_roundtrips_and_executes_without_provider() -> None:
    step = AutomationStep(
        step_id="filter", kind=StepKind.CONTROL, effect=Effect.READ,
        provider="fluxo", operation="data.filter",
        inputs={
            "items": [{"priority": 1}, {"priority": 4}],
            "conditions": [
                {"path": ["priority"], "operator": "gte", "value": 3},
            ],
        },
    )
    restored = AutomationStep.from_dict(step.to_dict())
    assert restored.operation == "data.filter"
    automation = AutomationIR(
        "filter-build", (restored,),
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


def test_gmail_journal_projection_discards_verbose_provider_fields() -> None:
    result = execute_instant_primitive("data.gmail_journal_rows", {"messages": [{
        "data": {"messageId": "m1", "messageTimestamp": "2026-08-13T08:00:00Z",
                 "sender": "client@example.test", "to": "owner@example.test",
                 "subject": "Question", "preview": {"body": "Bonjour"},
                 "labelIds": ["INBOX"], "body": "contenu non transmis" * 10_000},
    }]})
    assert result["count"] == 1
    assert result["rows"][0]["message_id"] == "m1"
    assert "body" not in result["rows"][0]


def test_gmail_draft_candidates_use_headers_without_forwarding_thread_bodies() -> None:
    result = execute_instant_primitive("data.gmail_draft_candidates", {
        "profile": {"data": {"emailAddress": "owner@example.test"}},
        "threads": [{"data": {"messages": [{
            "id": "m1", "threadId": "t1", "body": "privé" * 100_000,
            "payload": {"headers": [
                {"name": "From", "value": "Client <client@example.test>"},
                {"name": "Subject", "value": "Question"},
            ]},
        }]}}],
    })
    assert result["count"] == 1
    assert result["drafts"][0]["thread_id"] == "t1"
    assert result["drafts"][0]["recipient_email"] == "client@example.test"
    assert "privé" not in result["drafts"][0]["body"]
