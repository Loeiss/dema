from __future__ import annotations

import json
import pathlib
import shutil
import sys
from datetime import datetime, timezone

from cryptography.fernet import Fernet

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from automation_store import AutomationStore  # noqa: E402
from eval.automation_ir import (AutomationIR, AutomationStep, AutomationTrigger,  # noqa: E402
                                Effect, StepKind, TriggerKind)
from eval.managed_action_catalog import (ManagedActionCatalog,  # noqa: E402
                                         ManagedActionContract, ManagedCatalogError)
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor  # noqa: E402
from eval.managed_executor import ManagedExecutionError, resolve_value  # noqa: E402
from eval.managed_compiler import (ManagedCompileContext, ManagedMultiProviderCompiler,  # noqa: E402
                                   ManagedProviderCompiler)
from eval.runtime_orchestrator import LogicalAutomation, LogicalStep  # noqa: E402
from eval.runtime_selector import TaskKind  # noqa: E402
from managed_runtime import (ManagedRepairWorker, ManagedRuntimeWorker,  # noqa: E402
                             StoreIdempotencyLedger)
from integrations.composio import ComposioProvider  # noqa: E402
from integrations.oomol import OOMOLProvider  # noqa: E402
from eval import pair_log  # noqa: E402


def _contract(provider="composio", *, effect=Effect.READ, idempotent=False,
              delivery_semantics="none"):
    return ManagedActionContract(
        provider=provider, operation="gmail.read_profile", app="gmail",
        component_key="gmail.profile", component_version="1.0.0",
        provider_action="GMAIL_GET_PROFILE" if provider == "composio" else "gmail.get-profile",
        provider_version="20260101_00" if provider == "composio" else "schema-7f12",
        effect=effect, allowed_inputs=frozenset({"value"}),
        required_inputs=frozenset({"value"}), idempotent=idempotent,
        delivery_semantics=delivery_semantics,
    )


def test_catalog_file_requires_private_mode_and_exact_contract(tmp_path):
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps([{
        "provider": "composio", "operation": "gmail.read_profile", "app": "gmail",
        "component_key": "gmail.profile", "component_version": "1.0.0",
        "provider_action": "GMAIL_GET_PROFILE", "provider_version": "20260101_00",
        "effect": "read", "allowed_inputs": ["value"], "required_inputs": ["value"],
    }]))
    path.chmod(0o600)
    catalog = ManagedActionCatalog.from_file(path)
    assert catalog.require("composio", "gmail.profile", "1.0.0").effect is Effect.READ
    path.chmod(0o644)
    try:
        ManagedActionCatalog.from_file(path)
    except ManagedCatalogError:
        pass
    else:  # pragma: no cover
        raise AssertionError("world-readable manifest accepted")


def test_versioned_composio_pilot_manifest_is_valid_when_privately_installed(tmp_path):
    installed = tmp_path / "managed-actions.json"
    shutil.copyfile(
        ROOT / "config" / "managed-actions.composio.pilot.json.example", installed,
    )
    installed.chmod(0o600)
    catalog = ManagedActionCatalog.from_file(installed)
    # The pilot catalogue grows as actions are certified; this test validates
    # the minimum reviewed surface rather than freezing an obsolete count.
    assert len(catalog) >= 50
    assert catalog.require(
        "composio", "gmail.send_email", "1.0.0",
    ).write_delivery_semantics == "at_most_once"
    search = catalog.require("composio", "hubspot.search_contacts", "1.0.0")
    assert search.validate_inputs({"limit": 3, "query": "a"})["query"] == "a"
    assert search.validate_inputs({"limit": 3, "filterGroups": [{}]})["filterGroups"]
    try:
        search.validate_inputs({"limit": 3})
    except ManagedCatalogError:
        pass
    else:  # pragma: no cover
        raise AssertionError("conditional HubSpot inputs were not enforced")
    calls = catalog.require("composio", "hubspot.search_calls", "1.0.0")
    assert calls.provider_action == "HUBSPOT_SEARCH_CRM_OBJECTS_BY_CRITERIA"
    associations = catalog.require(
        "composio", "hubspot.read_call_contact_associations", "1.0.0",
    )
    assert associations.effect is Effect.READ
    create_page = catalog.require("composio", "notion.create_page", "1.0.0")
    assert create_page.write_delivery_semantics == "at_most_once"
    assert create_page.validate_inputs({"parent_id": "page", "title": "Fluxo test"})
    assert catalog.require(
        "composio", "slack.search_messages", "1.0.0",
    ).provider_version == "20260721_00"
    assert catalog.require(
        "composio", "google_sheets.update_values", "1.0.0",
    ).write_delivery_semantics == "idempotent"
    assert catalog.require(
        "composio", "notion.query_database", "1.0.0",
    ).effect is Effect.READ
    promoted_reads = {
        "airtable.list_bases": ("airtable", "AIRTABLE_LIST_BASES", "20260721_00", frozenset()),
        "github.list_repositories": (
            "github", "GITHUB_LIST_REPOSITORIES_FOR_THE_AUTHENTICATED_USER",
            "20260728_00", frozenset(),
        ),
        "google_drive.find_files": (
            "googledrive", "GOOGLEDRIVE_FIND_FILE", "20260811_00", frozenset(),
        ),
        "google_drive.find_folders": (
            "googledrive", "GOOGLEDRIVE_FIND_FOLDER", "20260811_00", frozenset(),
        ),
        "linear.list_issues": (
            "linear", "LINEAR_LIST_LINEAR_ISSUES", "20260804_00", frozenset(),
        ),
        "linear.list_teams": (
            "linear", "LINEAR_LIST_LINEAR_TEAMS", "20260804_00", frozenset(),
        ),
        "linear.list_issues_by_team": (
            "linear", "LINEAR_LIST_ISSUES_BY_TEAM_ID", "20260804_00",
            frozenset({"team_id"}),
        ),
    }
    for operation, (app, action, version, required) in promoted_reads.items():
        contract = catalog.require("composio", operation, "1.0.0")
        assert contract.effect is Effect.READ
        assert contract.app == app
        assert contract.provider_action == action
        assert contract.provider_version == version
        assert contract.required_inputs == required
    archive_page = catalog.require("composio", "notion.archive_page", "1.0.0")
    assert archive_page.idempotent is True
    assert archive_page.write_delivery_semantics == "idempotent"
    slack_send = catalog.require("composio", "slack.send_message", "1.0.0")
    assert slack_send.validate_inputs({"channel": "C123", "markdown_text": "ok"})
    try:
        slack_send.validate_inputs({
            "channel": "C123", "markdown_text": "ok", "fallback_text": "bad",
        })
    except ManagedCatalogError:
        pass
    else:  # pragma: no cover - provider contract regression
        raise AssertionError("fallback_text with markdown_text must be rejected before Slack")


def test_managed_compiler_injects_server_account_and_preserves_dataflow():
    catalog = ManagedActionCatalog([_contract()])
    compiler = ManagedProviderCompiler(
        catalog, ManagedCompileContext("composio", {"gmail": "ca_server_owned"}),
    )
    logical = LogicalAutomation("build-compiled", (LogicalStep(
        step_id="profile", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
        operation="gmail.read_profile", service="gmail", inputs={"value": "me"},
        component_key="gmail.profile", component_version="1.0.0",
    ),))
    compiled = compiler.compile(logical, trigger=AutomationTrigger(
        TriggerKind.SCHEDULE, {"interval_seconds": 300},
    ))
    assert compiled.steps[0].account_ref == "ca_server_owned"
    assert compiled.trigger.config["interval_seconds"] == 300


def test_managed_compiler_preserves_certified_code_without_account():
    compiler = ManagedProviderCompiler(
        ManagedActionCatalog(), ManagedCompileContext("composio", {}),
    )
    logical = LogicalAutomation("build-code", (LogicalStep(
        step_id="transform", kind=TaskKind.CODE, effect=Effect.READ,
        operation="compute.transform", runtime="python", runtime_version="1.0.0",
        source="print('{}')", inputs={"rows": []},
    ),))
    compiled = compiler.compile(logical, trigger=AutomationTrigger(
        TriggerKind.SCHEDULE, {"interval_seconds": 300},
    ))
    step = compiled.steps[0]
    assert step.kind is StepKind.CODE and step.provider == "isolated_code"
    assert step.account_ref is None


def test_multi_runtime_compiler_routes_each_step_to_its_available_provider():
    composio = ManagedActionContract(
        provider="composio", operation="gmail.list_messages", app="gmail",
        component_key="gmail.list_messages", component_version="1.0.0",
        provider_action="GMAIL_LIST_MESSAGES", provider_version="20260721_00",
        effect=Effect.READ, allowed_inputs=frozenset({"q"}), required_inputs=frozenset(),
    )
    oomol = ManagedActionContract(
        provider="oomol", operation="notion.search_pages", app="notion",
        component_key="notion.search_pages", component_version="1.0.0",
        provider_action="notion.search-pages", provider_version="1.0.0",
        effect=Effect.READ, allowed_inputs=frozenset({"query"}), required_inputs=frozenset(),
    )
    logical = LogicalAutomation("build-multi", (
        LogicalStep(
            step_id="mail", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
            operation="gmail.list_messages", service="gmail", inputs={"q": "is:unread"},
            component_key="gmail.list_messages", component_version="1.0.0",
        ),
        LogicalStep(
            step_id="notion", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
            operation="notion.search_pages", service="notion", inputs={"query": "Suivi"},
            component_key="notion.search_pages", component_version="1.0.0",
            depends_on=("mail",),
        ),
        LogicalStep(
            step_id="code", kind=TaskKind.CODE, effect=Effect.READ,
            operation="compute.transform", runtime="python", runtime_version="1.0.0",
            source="print('{}')", inputs={}, depends_on=("notion",),
        ),
    ))
    compiled = ManagedMultiProviderCompiler(
        ManagedActionCatalog((composio, oomol)), {
            "composio": ManagedCompileContext("composio", {"gmail": "ca_mail"}),
            "oomol": ManagedCompileContext("oomol", {"notion": "ca_notion"}),
        },
    ).compile(logical, trigger=AutomationTrigger(
        TriggerKind.SCHEDULE, {"interval_seconds": 300},
    ))
    assert [(step.provider, step.account_ref) for step in compiled.steps] == [
        ("composio", "ca_mail"), ("oomol", "ca_notion"), ("isolated_code", None),
    ]


class FakeProvider:
    def __init__(self, effect="read", idempotent=False, delivery_semantics=None):
        self.effect, self.idempotent = effect, idempotent
        self.delivery_semantics, self.calls = delivery_semantics, []

    def effect_for_action(self, key, version): return self.effect
    def action_is_idempotent(self, key, version): return self.idempotent
    def action_delivery_semantics(self, key, version): return self.delivery_semantics
    def execute_action(self, workspace, key, version, account, inputs):
        self.calls.append((workspace, account, dict(inputs)))
        return {"items": inputs.get("value", [])}


class MemoryLedger:
    def __init__(self): self.seen, self.settled, self.states = set(), [], {}
    def prepare(self, automation_id, key):
        if key in self.seen: return None
        self.seen.add(key); self.states[key] = "in_flight"; return key
    def settle(self, automation_id, reservation, *, succeeded):
        self.settled.append((reservation, succeeded)); self.states[reservation] = "sent" if succeeded else "unknown"
    def status(self, automation_id, key): return self.states.get(key)


def _read_graph(*, trigger=True):
    return AutomationIR(
        build_id="build-managed", trigger=AutomationTrigger(
            TriggerKind.SCHEDULE, {"interval_seconds": 60},
        ) if trigger else AutomationTrigger(),
        steps=(AutomationStep(
            step_id="read", kind=StepKind.INTEGRATION_ACTION, effect=Effect.READ,
            provider="composio", component_key="gmail.profile",
            component_version="1.0.0", account_ref="ca_owned",
            inputs={"value": [1, 2]},
        ),),
    )


def _event_graph():
    return AutomationIR(
        build_id="build-event", trigger=AutomationTrigger(
            TriggerKind.EVENT, {
                "provider": "composio", "operation": "gmail.new_message",
                "config": {"interval": 2},
            },
        ),
        steps=(AutomationStep(
            step_id="read", kind=StepKind.INTEGRATION_ACTION, effect=Effect.READ,
            provider="composio", component_key="gmail.profile",
            component_version="1.0.0", account_ref="ca_owned",
            inputs={"value": {"$ref": {"step": "$trigger", "path": ["message_id"]}}},
        ),),
    )


def _public_webhook_graph():
    payload = _event_graph().to_dict()
    payload["trigger"] = {
        "kind": "event", "config": {
            "provider": "fluxo", "operation": "fluxo.public_webhook", "config": {},
        },
    }
    return AutomationIR.from_dict(payload)


def test_public_webhook_secret_is_one_time_digest_and_events_are_idempotent(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    graph = store.create_graph(
        "workspace-a", "Webhook", _public_webhook_graph(), activate=True,
    )
    binding = store.bind_public_webhook("workspace-a", graph["id"])
    issued = store.rotate_public_webhook_secret("workspace-a", graph["id"])
    assert issued["webhook_id"] == binding["webhook_id"]
    assert len(issued["secret"]) >= 32
    with store._connect() as database:
        row = database.execute(
            "SELECT secret_digest FROM managed_public_webhooks WHERE graph_id=?",
            (graph["id"],),
        ).fetchone()
    assert issued["secret"] not in str(row["secret_digest"])
    first = store.enqueue_public_webhook(
        issued["webhook_id"], issued["secret"], message_id="event-1",
        payload={"lead_id": "lead-1"},
    )
    assert first == {"accepted": True, "duplicate": False}
    second = store.enqueue_public_webhook(
        issued["webhook_id"], issued["secret"], message_id="event-1",
        payload={"lead_id": "lead-1"},
    )
    assert second == {"accepted": True, "duplicate": True}
    try:
        store.enqueue_public_webhook(
            issued["webhook_id"], "x" * 40, message_id="event-2", payload={},
        )
    except LookupError:
        pass
    else:  # pragma: no cover
        raise AssertionError("invalid webhook secret accepted")


def test_event_payload_flows_through_typed_trigger_reference():
    provider = FakeProvider("read")
    result = ManagedGraphExecutor(
        {"composio": provider}, workspace_id="workspace-a",
        automation_id="event-a", mode=ExecutionMode.PRODUCTION,
    ).execute(_event_graph(), trigger_payload={"message_id": "mail-42"})
    assert result.status == "succeeded"
    assert provider.calls[0][2] == {"value": "mail-42"}


def test_temporal_references_are_resolved_once_from_the_run_clock():
    now = datetime(2026, 1, 2, 23, 30, tzinfo=timezone.utc)
    value = resolve_value({
        "year": {"$time": {"op": "current_year", "timezone": "Europe/Paris"}},
        "today": {"$time": {"op": "today", "timezone": "Europe/Paris"}},
        "week_start": {
            "$time": {"op": "days_ago", "timezone": "Europe/Paris", "days": 7},
        },
    }, {}, now=now)
    assert value == {"year": 2026, "today": "2026-01-03", "week_start": "2025-12-27"}


def test_temporal_reference_rejects_unknown_or_ambiguous_expressions():
    for value in (
        {"$time": {"op": "python", "timezone": "UTC"}},
        {"$time": {"op": "days_ago", "timezone": "UTC", "days": -1}},
        {"$time": {"op": "today"}, "literal": "2025"},
    ):
        try:
            resolve_value(value, {})
        except ManagedExecutionError as exc:
            assert exc.category == "invalid_time_reference"
        else:  # pragma: no cover
            raise AssertionError("unsafe temporal expression accepted")


def test_event_is_durable_deduplicated_and_resumed_by_worker(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "events.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    })
    created = store.create_graph("workspace-a", "Nouveau mail", _event_graph(), activate=True)
    store.bind_graph_trigger(
        "workspace-a", created["id"], trigger_id="ti_event", provider="composio",
        operation="gmail.new_message", trigger_slug="GMAIL_NEW_GMAIL_MESSAGE",
    )
    first = store.enqueue_graph_event(
        message_id="msg-1", trigger_id="ti_event",
        trigger_slug="GMAIL_NEW_GMAIL_MESSAGE", payload={"message_id": "mail-42"},
    )
    duplicate = store.enqueue_graph_event(
        message_id="msg-1", trigger_id="ti_event",
        trigger_slug="GMAIL_NEW_GMAIL_MESSAGE", payload={"message_id": "changed"},
    )
    assert first == {"accepted": True, "duplicate": False}
    assert duplicate == {"accepted": True, "duplicate": True}
    provider = FakeProvider("read")
    assert ManagedRuntimeWorker(store, {"composio": provider}).run_once() is True
    assert provider.calls[0][2] == {"value": "mail-42"}
    runs = store.list_graph_runs("workspace-a", created["id"])
    assert len(runs) == 1 and runs[0]["state"] == "succeeded"


def test_dataflow_condition_foreach_and_production_idempotence():
    read = FakeProvider("read")
    automation = AutomationIR(build_id="graph", steps=(
        _read_graph(trigger=False).steps[0],
        AutomationStep(
            step_id="write", kind=StepKind.INTEGRATION_ACTION, effect=Effect.WRITE,
            provider="writer", component_key="sheet.upsert", component_version="1.0.0",
            account_ref="sheet-owned", inputs={"value": {"$item": True}}, depends_on=("read",),
            foreach={"items": {"$ref": {"step": "read", "path": ["items"]}}, "max_items": 10},
            condition={"left": {"$ref": {"step": "read", "path": ["items", 0]}},
                       "op": "eq", "right": 1}, idempotency_key="upsert",
        ),
    ))
    writer, ledger = FakeProvider("write", True, "idempotent"), MemoryLedger()
    result = ManagedGraphExecutor(
        {"composio": read, "writer": writer}, workspace_id="workspace-a",
        automation_id="auto-a", mode=ExecutionMode.PRODUCTION, ledger=ledger,
    ).execute(automation)
    assert result.status == "succeeded" and len(writer.calls) == 2
    assert [call[2]["value"] for call in writer.calls] == [1, 2]
    again = ManagedGraphExecutor(
        {"composio": read, "writer": writer}, workspace_id="workspace-a",
        automation_id="auto-a", mode=ExecutionMode.PRODUCTION, ledger=ledger,
    ).execute(automation)
    assert again.status == "succeeded" and len(writer.calls) == 2


def test_sandbox_read_fixture_exercises_dataflow_without_provider_call():
    read = FakeProvider("read")
    automation = AutomationIR(build_id="graph-benchmark", steps=(
        _read_graph(trigger=False).steps[0],
        AutomationStep(
            step_id="write", kind=StepKind.INTEGRATION_ACTION, effect=Effect.WRITE,
            provider="writer", component_key="sheet.upsert", component_version="1.0.0",
            account_ref="benchmark:writer:sheets",
            inputs={"value": {"$item": {"path": ["value"]}}}, depends_on=("read",),
            foreach={"items": {"$ref": {"step": "read", "path": ["items"]}},
                     "max_items": 10},
            idempotency_key="upsert-benchmark",
        ),
    ))
    writer = FakeProvider("write", True, "idempotent")
    result = ManagedGraphExecutor(
        {"composio": read, "writer": writer}, workspace_id="workspace-a",
        automation_id="benchmark-a", mode=ExecutionMode.SANDBOX,
        sandbox_read_outputs={"read": {"items": [{"value": "synthetic"}]}},
    ).execute(automation)
    assert result.status == "succeeded"
    assert [step.status for step in result.steps] == ["succeeded", "captured"]
    assert read.calls == [] and writer.calls == []


def test_foreach_can_select_one_bounded_field_from_the_current_item():
    read = FakeProvider("read")
    automation = AutomationIR(build_id="graph-item-path", steps=(
        _read_graph(trigger=False).steps[0],
        AutomationStep(
            step_id="write", kind=StepKind.INTEGRATION_ACTION, effect=Effect.WRITE,
            provider="writer", component_key="sheet.upsert", component_version="1.0.0",
            account_ref="sheet-owned",
            inputs={"value": {"$item": {"path": ["nested", "value"]}}},
            depends_on=("read",),
            foreach={"items": [
                {"nested": {"value": "a"}}, {"nested": {"value": "b"}},
            ], "max_items": 10}, idempotency_key="upsert-field",
        ),
    ))
    writer, ledger = FakeProvider("write", True, "idempotent"), MemoryLedger()
    result = ManagedGraphExecutor(
        {"composio": read, "writer": writer}, workspace_id="workspace-a",
        automation_id="auto-item-path", mode=ExecutionMode.PRODUCTION, ledger=ledger,
    ).execute(automation)
    assert result.status == "succeeded"
    assert [call[2]["value"] for call in writer.calls] == ["a", "b"]


def test_production_read_output_reaches_private_projection_sink_only():
    captured = []
    result = ManagedGraphExecutor(
        {"composio": FakeProvider("read")}, workspace_id="workspace-a",
        automation_id="auto-a", mode=ExecutionMode.PRODUCTION,
        output_sink=lambda step_id, output: captured.append((step_id, output)),
    ).execute(_read_graph())
    assert result.status == "succeeded"
    assert captured == [("read", {"items": [1, 2]})]
    # Public run serialization remains shape-only.
    assert "items" not in json.dumps(result.to_dict())


def test_at_most_once_write_is_allowed_but_ambiguous_call_never_retries():
    step = AutomationStep(
        step_id="notify", kind=StepKind.INTEGRATION_ACTION, effect=Effect.WRITE,
        provider="gmail", component_key="gmail.send", component_version="1.0.0",
        account_ref="gmail-owned", inputs={"value": "message"},
        idempotency_key="contact-42:summary-v1",
    )
    graph = AutomationIR(build_id="mail-graph", steps=(step,))
    provider, ledger = FakeProvider("write", False, "at_most_once"), MemoryLedger()
    first = ManagedGraphExecutor(
        {"gmail": provider}, workspace_id="workspace-a", automation_id="auto-mail",
        mode=ExecutionMode.PRODUCTION, ledger=ledger,
    ).execute(graph)
    assert first.status == "succeeded" and len(provider.calls) == 1
    second = ManagedGraphExecutor(
        {"gmail": provider}, workspace_id="workspace-a", automation_id="auto-mail",
        mode=ExecutionMode.PRODUCTION, ledger=ledger,
    ).execute(graph)
    assert second.status == "succeeded" and len(provider.calls) == 1


def test_catalog_rejects_delivery_semantics_on_read_action():
    try:
        _contract(delivery_semantics="at_most_once")
    except ManagedCatalogError:
        pass
    else:  # pragma: no cover
        raise AssertionError("read action accepted write delivery semantics")


def test_graph_store_worker_leases_recovers_and_persists_no_raw_output(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    created = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    provider = FakeProvider("read")
    worker = ManagedRuntimeWorker(store, {"composio": provider})
    assert worker.run_once() is True
    assert worker.run_once() is False
    assert provider.calls[0][0] == "workspace-a"
    assert store.list_graphs("workspace-b") == []
    dashboard = store.graph_dashboard("workspace-a", created["id"])
    assert dashboard["runs"] == 1 and dashboard["succeeded"] == 1
    assert dashboard["provider_actions"]["used"] == 1
    assert store.list_graph_runs("workspace-b", created["id"]) == []
    raw = (tmp_path / "automation.sqlite3").read_bytes()
    assert b"ca_owned" not in raw and b"workspace-a" in raw
    assert created["state"] == "active"


def test_network_outage_gets_a_durable_near_term_read_retry(tmp_path, monkeypatch):
    class NetworkProvider(FakeProvider):
        def execute_action(self, workspace, key, version, account, inputs):
            self.calls.append((workspace, account, dict(inputs)))
            error = RuntimeError("private wifi details")
            error.category = "network"
            raise error

    now = [1_000]
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "network.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: now[0])
    graph = store.create_graph("workspace-a", "Lecture réseau", _read_graph(), activate=True)
    provider = NetworkProvider("read")
    monkeypatch.setattr("managed_runtime.time.sleep", lambda _seconds: None, raising=False)
    worker = ManagedRuntimeWorker(store, {"composio": provider})
    worker._stop.wait = lambda _seconds: False
    assert worker.run_once() is True
    assert len(provider.calls) == 2
    rows = store.list_graphs("workspace-a")
    assert rows[0]["id"] == graph["id"]
    assert rows[0]["state"] == "active"
    assert rows[0]["next_run_at"] == 1_010
    runs = store.list_graph_runs("workspace-a", graph["id"])
    assert len(runs) == 1 and runs[0]["state"] == "running"
    now[0] = 1_010
    assert worker.run_once() is True
    assert len(provider.calls) == 3
    assert len(store.list_graph_runs("workspace-a", graph["id"])) == 1
    assert store.list_graphs("workspace-a")[0]["next_run_at"] == 1_020
    now[0] = 1_901
    assert worker.run_once() is True
    assert len(provider.calls) == 4
    assert store.graph_dashboard("workspace-a", graph["id"])["failed"] == 1


def test_network_event_retry_keeps_the_same_deduplicated_run(tmp_path):
    now = [1_000]

    class NetworkProvider(FakeProvider):
        def execute_action(self, workspace, key, version, account, inputs):
            self.calls.append((workspace, account, dict(inputs)))
            error = RuntimeError("private wifi details")
            error.category = "network"
            raise error

    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "network-event.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: now[0])
    graph = store.create_graph("workspace-a", "Événement réseau", _event_graph(), activate=True)
    store.bind_graph_trigger(
        "workspace-a", graph["id"], trigger_id="ti-network", provider="composio",
        operation="gmail.new_message", trigger_slug="GMAIL_NEW_GMAIL_MESSAGE",
    )
    store.enqueue_graph_event(
        message_id="network-message", trigger_id="ti-network",
        trigger_slug="GMAIL_NEW_GMAIL_MESSAGE", payload={"message_id": "mail-42"},
    )
    provider = NetworkProvider("read")
    worker = ManagedRuntimeWorker(store, {"composio": provider})
    worker._stop.wait = lambda _seconds: False
    assert worker.run_once() is True
    assert worker.run_once() is False
    assert store.list_graph_runs("workspace-a", graph["id"])[0]["state"] == "running"
    now[0] = 1_010
    assert worker.run_once() is True
    assert len(provider.calls) == 3
    # The retried event keeps one run row and one message-level dedupe identity.
    assert len(store.list_graph_runs("workspace-a", graph["id"])) == 1


def test_managed_worker_pauses_before_provider_when_tenant_budget_is_exhausted(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "FLUXO_MANAGED_WORKSPACE_ACTION_LIMIT": "1",
    }, clock=lambda: 1_000)
    first = store.create_graph("workspace-a", "Première", _read_graph(), activate=True)
    provider = FakeProvider("read")
    worker = ManagedRuntimeWorker(store, {"composio": provider})
    assert worker.run_once() is True
    assert len(provider.calls) == 1
    second = store.create_graph("workspace-a", "Deuxième", _read_graph(), activate=True)
    assert worker.run_once() is True
    assert len(provider.calls) == 1
    rows = {row["id"]: row for row in store.list_graphs("workspace-a")}
    assert rows[first["id"]]["state"] == "active"
    assert rows[second["id"]]["state"] == "paused"
    assert store.graph_dashboard("workspace-a", second["id"])["failed"] == 1


def test_graph_publication_compensation_deletes_only_owned_unrun_drafts(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    draft = store.create_graph("workspace-a", "Brouillon", _read_graph(), activate=False)
    assert store.delete_draft_graph("workspace-b", draft["id"]) is False
    assert store.delete_draft_graph("workspace-a", draft["id"]) is True
    assert store.list_graphs("workspace-a") == []

    active = store.create_graph("workspace-a", "Active", _read_graph(), activate=True)
    assert store.delete_draft_graph("workspace-a", active["id"]) is False
    assert store.list_graphs("workspace-a")[0]["id"] == active["id"]


def test_graph_repair_queue_is_tenant_scoped_and_idempotent_per_run(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    created = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    claimed = store.claim_due_graph()
    assert claimed is not None
    first = store.enqueue_graph_repair(
        "workspace-a", created["id"], claimed["run_id"], "dataflow",
        step_id="read", error_category="invalid_reference",
    )
    second = store.enqueue_graph_repair(
        "workspace-a", created["id"], claimed["run_id"], "dataflow",
    )
    assert first == second
    queued = store.claim_graph_repair()
    assert queued is not None
    assert queued["step_id"] == "read"
    assert queued["error_category"] == "invalid_reference"
    try:
        store.enqueue_graph_repair(
            "workspace-b", created["id"], claimed["run_id"], "dataflow",
        )
    except LookupError:
        pass
    else:  # pragma: no cover
        raise AssertionError("cross-tenant repair accepted")


def test_repair_worker_claims_validates_and_publishes_atomically(tmp_path, monkeypatch):
    monkeypatch.setattr(pair_log, "STORE", tmp_path / "repair_pairs.jsonl")
    monkeypatch.setattr(pair_log, "OUTCOMES", tmp_path / "repair_outcomes.jsonl")
    now = [1_000]
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: now[0])
    graph = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    claimed = store.claim_due_graph()
    repair_id = store.enqueue_graph_repair(
        "workspace-a", graph["id"], claimed["run_id"], "dataflow",
    )
    def repairer(automation, category):
        payload = automation.to_dict()
        payload["build_id"] = "build-managed-repaired"
        return AutomationIR.from_dict(payload)

    worker = ManagedRepairWorker(
        store, repairer,
        lambda workspace, automation: workspace == "workspace-a",
    )
    assert worker.run_once() is True
    assert store.claim_graph_repair() is None
    with store._connect() as database:
        state = database.execute(
            "SELECT state FROM managed_graph_repairs WHERE id=?", (repair_id,),
        ).fetchone()[0]
    assert state == "resolved"
    dashboard = store.graph_dashboard("workspace-a", graph["id"])
    assert dashboard["repairs"] == {
        "queued": 0, "processing": 0, "resolved": 1, "failed": 0,
    }
    assert dashboard["repairs_pending"] == 0
    assert dashboard["last_repair_at"] == 1_000
    repair = json.loads((tmp_path / "repair_pairs.jsonl").read_text())
    assert repair["build_id"] == repair_id
    assert repair["cls"] == "dataflow"
    assert not (tmp_path / "repair_outcomes.jsonl").exists()
    # The sandbox validator does not count as the final outcome. Only the first
    # completed production run closes the repair trace.
    now[0] = 1_001
    assert ManagedRuntimeWorker(
        store, {"composio": FakeProvider("read")},
    ).run_once() is True
    outcome = json.loads((tmp_path / "repair_outcomes.jsonl").read_text())
    assert outcome["build_id"] == repair_id
    assert outcome["deliverable"] is True
    assert outcome["final_outcome"] == "ready"
    with store._connect() as database:
        verification = database.execute(
            """SELECT verification_state,verification_run_id
               FROM managed_graph_repairs WHERE id=?""", (repair_id,),
        ).fetchone()
    assert verification["verification_state"] == "succeeded"
    assert verification["verification_run_id"]
    assert store.graph_dashboard("workspace-a", graph["id"])["repair_verifications"] == {
        "pending": 0, "succeeded": 1, "failed": 0,
    }


def test_graph_dashboard_reports_failed_repairs_without_error_payloads(tmp_path):
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    graph = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    claimed = store.claim_due_graph()
    repair_id = store.enqueue_graph_repair(
        "workspace-a", graph["id"], claimed["run_id"], "logic",
        step_id="read", error_category="provider_rate_limit",
    )
    assert store.claim_graph_repair()["repair_id"] == repair_id
    store.finish_graph_repair(repair_id, resolved=False)
    dashboard = store.graph_dashboard("workspace-a", graph["id"])
    assert dashboard["repairs"] == {
        "queued": 0, "processing": 0, "resolved": 0, "failed": 1,
    }
    assert "provider_rate_limit" not in json.dumps(dashboard)


def test_repair_worker_rejects_a_noop_even_if_validator_accepts(tmp_path, monkeypatch):
    monkeypatch.setattr(pair_log, "STORE", tmp_path / "repair_pairs.jsonl")
    monkeypatch.setattr(pair_log, "OUTCOMES", tmp_path / "repair_outcomes.jsonl")
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    graph = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    claimed = store.claim_due_graph()
    repair_id = store.enqueue_graph_repair(
        "workspace-a", graph["id"], claimed["run_id"], "dataflow",
    )
    assert ManagedRepairWorker(
        store, lambda automation, _category: automation,
        lambda _workspace, _automation: True,
    ).run_once() is True
    with store._connect() as database:
        state = database.execute(
            "SELECT state FROM managed_graph_repairs WHERE id=?", (repair_id,),
        ).fetchone()[0]
    assert state == "failed"
    outcome = json.loads((tmp_path / "repair_outcomes.jsonl").read_text())
    assert outcome["final_outcome"] == "failed"
    assert outcome["deliverable"] is False


def test_repair_worker_fails_closed_when_validator_rejects(tmp_path, monkeypatch):
    monkeypatch.setattr(pair_log, "STORE", tmp_path / "repair_pairs.jsonl")
    monkeypatch.setattr(pair_log, "OUTCOMES", tmp_path / "repair_outcomes.jsonl")
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=lambda: 1_000)
    graph = store.create_graph("workspace-a", "Lecture", _read_graph(), activate=True)
    claimed = store.claim_due_graph()
    repair_id = store.enqueue_graph_repair(
        "workspace-a", graph["id"], claimed["run_id"], "logic",
    )
    assert ManagedRepairWorker(
        store, lambda automation, category: automation,
        lambda workspace, automation: False,
    ).run_once() is True
    with store._connect() as database:
        state = database.execute(
            "SELECT state FROM managed_graph_repairs WHERE id=?", (repair_id,),
        ).fetchone()[0]
    assert state == "failed"


def test_provider_errors_are_normalized_without_leaking_messages():
    class SafeProvider(FakeProvider):
        def execute_action(self, workspace, key, version, account, inputs):
            error = RuntimeError("private upstream response")
            error.category = "rate_limit"
            raise error

    result = ManagedGraphExecutor(
        {"composio": SafeProvider()}, workspace_id="workspace-a",
        automation_id="normalization", mode=ExecutionMode.SANDBOX,
    ).execute(_read_graph())
    assert result.steps[0].error_category == "provider_rate_limit"
    assert "private upstream response" not in str(result.to_dict())


def test_runtime_input_contract_has_a_closed_repair_category():
    class ContractProvider(FakeProvider):
        def execute_action(self, workspace, key, version, account, inputs):
            error = RuntimeError("private oversized payload detail")
            error.category = "input_contract"
            raise error

    result = ManagedGraphExecutor(
        {"composio": ContractProvider()}, workspace_id="workspace-a",
        automation_id="input-contract", mode=ExecutionMode.SANDBOX,
    ).execute(_read_graph())
    assert result.steps[0].error_category == "runtime_input_contract"
    assert "private oversized payload detail" not in str(result.to_dict())


class ExecuteComposioTransport:
    def __init__(self): self.user = ""
    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else {}
        if method == "GET" and "/connected_accounts?" in url:
            return 200, {"items": [{"id": "ca_owned", "user_id": self.user,
                                     "status": "ACTIVE", "toolkit": {"slug": "gmail"}}]}
        if method == "GET" and "/tools/GMAIL_GET_PROFILE?" in url:
            return 200, {
                "slug": "GMAIL_GET_PROFILE", "version": "20260101_00",
                "toolkit": {"slug": "gmail"},
                "input_parameters": {"type": "object", "properties": {
                    "value": {"type": "string"},
                }, "required": ["value"]},
                "output_parameters": {"type": "object", "properties": {
                    "email": {"type": "string"},
                }},
                "scopes": ["gmail.readonly"],
            }
        if method == "POST" and "/tools/execute/GMAIL_GET_PROFILE" in url:
            assert payload["connected_account_id"] == "ca_owned"
            return 200, {"successful": True, "data": {"email": "pilot@example.test"}}
        raise AssertionError((method, url))


def test_composio_execution_rechecks_workspace_account_and_pinned_tool():
    transport = ExecuteComposioTransport()
    provider = ComposioProvider.from_env({
        "COMPOSIO_API_KEY": "secret", "COMPOSIO_ENVIRONMENT": "development",
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
    }, transport=transport, catalog=ManagedActionCatalog([_contract()]))
    from integrations.composio import _external_user_id
    transport.user = _external_user_id("workspace-a")
    assert provider.execute_action("workspace-a", "gmail.profile", "1.0.0",
                                   "ca_owned", {"value": "me"})["email"].endswith(".test")


class ExecuteOOMOLTransport:
    def __init__(self): self.user = ""
    def __call__(self, method, url, headers, body, timeout):
        payload = json.loads(body) if body else {}
        if method == "GET" and "/connection-requests/req" in url:
            return 200, {"data": {"externalUserId": self.user, "service": "gmail",
                                   "status": "connected", "connectedAccountId": "ca_owned"}}
        if method == "POST" and "/saas/actions/gmail.get-profile" in url:
            assert payload["connectedAccountId"] == "ca_owned"
            return 200, {"data": {"actionId": "gmail.get-profile", "output": {"ok": True}}}
        raise AssertionError((method, url))


def test_oomol_execution_rechecks_local_reference_and_workspace(tmp_path):
    transport = ExecuteOOMOLTransport()
    provider = OOMOLProvider.from_env({
        "OOMOL_PROJECT_API_KEY": "oo_proj_secret", "OOMOL_ENVIRONMENT": "development",
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
        "FLUXO_OOMOL_CONNECTION_DB": str(tmp_path / "refs.sqlite3"),
    }, transport=transport, catalog=ManagedActionCatalog([_contract("oomol")]))
    from integrations.oomol import _external_user_id
    transport.user = _external_user_id("workspace-a")
    provider._store.save(transport.user, "gmail", "req", "connected", "ca_owned")
    assert provider.execute_action("workspace-a", "gmail.profile", "1.0.0",
                                   "ca_owned", {"value": "me"}) == {"ok": True}
