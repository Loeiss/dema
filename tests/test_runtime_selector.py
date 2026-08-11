"""Runtime routing is evidence-first, per-step and closed by default."""
from __future__ import annotations

import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))
sys.path.insert(0, str(ROOT / "site"))

from automation_ir import AutomationStep, Effect, StepKind  # noqa: E402
from runtime_selector import (  # noqa: E402
    Runtime,
    RuntimeProfile,
    RuntimeRequest,
    RuntimeSelectionError,
    RuntimeSelector,
    SelectionMode,
    TaskKind,
    default_runtime_profiles,
    parse_action_contracts,
    planning_payload,
    request_from_ir_step,
)


def _profile(
    runtime: Runtime,
    *,
    kinds: set[TaskKind],
    effects: set[Effect],
    reliability: float = 0.9,
    cost: float = 1.0,
    latency: float = 100.0,
    services: set[str] | None = None,
    actions: set[tuple[str, str]] | None = None,
    configured: bool = True,
    certified: bool = True,
) -> RuntimeProfile:
    return RuntimeProfile(
        runtime=runtime,
        configured=configured,
        certified=certified,
        supported_kinds=frozenset(kinds),
        supported_effects=frozenset(effects),
        reliability=reliability,
        estimated_cost=cost,
        estimated_latency_ms=latency,
        services=None if services is None else frozenset(services),
        action_contracts=frozenset(actions or set()),
    )


def test_checklist_plan_targets_n8n_but_never_authorizes_execution():
    profiles = default_runtime_profiles(
        n8n_ready=True,
        pipedream_ready=True,
        pipedream_read_actions={("google_sheets-get-values", "0.4.2")},
    )

    payload = planning_payload(
        {
            "services_nommes": ["HubSpot", "Google Sheets"],
            "canaux_sortie": ["sheets", "slack"],
        },
        profiles,
    )

    assert payload["mode"] == "planning"
    assert payload["executable"] is False
    assert payload["blocked_steps"] == []
    assert {row["selected"] for row in payload["decisions"]} == {"n8n"}
    assert all(row["executable"] is False for row in payload["decisions"])
    # The lossy checklist cannot unlock a Pipedream action by app-name matching.
    assert all(
        row["rejected"]["pipedream"] == "effect_unclassified"
        for row in payload["decisions"]
    )


def test_exact_certified_pipedream_read_is_selected_when_n8n_is_unavailable():
    profiles = default_runtime_profiles(
        n8n_ready=False,
        pipedream_ready=True,
        pipedream_read_actions={("google_sheets-get-values", "0.4.2")},
    )
    request = RuntimeRequest(
        step_id="read-sheet",
        kind=TaskKind.INTEGRATION_ACTION,
        effect=Effect.READ,
        service="Google Sheets",
        component_key="google_sheets-get-values",
        component_version="0.4.2",
    )

    decision = RuntimeSelector(profiles).select(request)

    assert decision.selected is Runtime.PIPEDREAM
    assert decision.executable is True
    assert decision.rejected["n8n"] == "not_configured"


def test_unversioned_or_uncertified_pipedream_action_falls_back_to_n8n():
    profiles = default_runtime_profiles(
        n8n_ready=True,
        pipedream_ready=True,
        pipedream_read_actions={("google_sheets-get-values", "0.4.2")},
    )
    request = RuntimeRequest(
        step_id="other-read",
        kind=TaskKind.INTEGRATION_ACTION,
        effect=Effect.READ,
        component_key="google_sheets-get-values",
        component_version="0.4.3",
    )

    decision = RuntimeSelector(profiles).select(request)

    assert decision.selected is Runtime.N8N
    assert decision.rejected["pipedream"] == "action_not_certified"
    with pytest.raises(RuntimeSelectionError, match="version exacte"):
        RuntimeRequest(
            step_id="latest-read",
            kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ,
            component_key="google_sheets-get-values",
            component_version="latest",
        )


def test_reliability_precedes_cost_and_latency_then_n8n_breaks_exact_ties():
    request = RuntimeRequest(
        step_id="read",
        kind=TaskKind.INTEGRATION_ACTION,
        effect=Effect.READ,
        component_key="app-read",
        component_version="1.0.0",
    )
    reliable_n8n = _profile(
        Runtime.N8N,
        kinds={TaskKind.INTEGRATION_ACTION},
        effects={Effect.READ},
        reliability=0.99,
        cost=100.0,
        latency=10_000,
    )
    cheap_pipedream = _profile(
        Runtime.PIPEDREAM,
        kinds={TaskKind.INTEGRATION_ACTION},
        effects={Effect.READ},
        reliability=0.98,
        cost=0.01,
        latency=1,
        actions={("app-read", "1.0.0")},
    )
    assert RuntimeSelector([reliable_n8n, cheap_pipedream]).select(request).selected \
        is Runtime.N8N

    tied_n8n = _profile(
        Runtime.N8N,
        kinds={TaskKind.INTEGRATION_ACTION},
        effects={Effect.READ},
        reliability=0.98,
        cost=1.0,
        latency=100,
    )
    tied_pipedream = _profile(
        Runtime.PIPEDREAM,
        kinds={TaskKind.INTEGRATION_ACTION},
        effects={Effect.READ},
        reliability=0.98,
        cost=1.0,
        latency=100,
        actions={("app-read", "1.0.0")},
    )
    assert RuntimeSelector([tied_pipedream, tied_n8n]).select(request).selected \
        is Runtime.N8N


def test_code_browser_and_destructive_steps_are_closed_without_certified_runners():
    selector = RuntimeSelector(default_runtime_profiles(
        n8n_ready=True,
        pipedream_ready=False,
    ))

    code = selector.select(RuntimeRequest(
        step_id="transform", kind=TaskKind.CODE, effect=Effect.READ,
    ))
    browser = selector.select(RuntimeRequest(
        step_id="browse", kind=TaskKind.BROWSER, effect=Effect.READ,
    ))
    destructive = selector.select(RuntimeRequest(
        step_id="delete", kind=TaskKind.INTEGRATION_ACTION,
        effect=Effect.DESTRUCTIVE,
    ))

    assert code.selected is None
    assert code.rejected["isolated_code"] == "not_configured"
    assert browser.selected is None
    assert browser.rejected["browser"] == "not_configured"
    assert destructive.selected is None
    assert destructive.rejected["n8n"] == "unsupported_effect"


def test_selector_routes_each_step_to_its_own_certified_runtime():
    profiles = [
        _profile(
            Runtime.N8N,
            kinds={TaskKind.INTEGRATION_ACTION},
            effects={Effect.READ},
            services={"Gmail"},
            reliability=0.99,
        ),
        _profile(
            Runtime.PIPEDREAM,
            kinds={TaskKind.INTEGRATION_ACTION},
            effects={Effect.READ},
            services={"Google Sheets"},
            actions={("sheets-read", "1.2.0")},
            reliability=0.98,
        ),
        _profile(
            Runtime.ISOLATED_CODE,
            kinds={TaskKind.CODE},
            effects={Effect.READ},
            reliability=0.97,
        ),
        _profile(
            Runtime.BROWSER,
            kinds={TaskKind.BROWSER},
            effects={Effect.READ},
            reliability=0.96,
        ),
    ]
    requests = [
        RuntimeRequest(
            step_id="mail", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, service="Gmail",
        ),
        RuntimeRequest(
            step_id="sheet", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, service="Google Sheets",
            component_key="sheets-read", component_version="1.2.0",
        ),
        RuntimeRequest(step_id="code", kind=TaskKind.CODE, effect=Effect.READ),
        RuntimeRequest(step_id="web", kind=TaskKind.BROWSER, effect=Effect.READ),
    ]

    decisions = RuntimeSelector(profiles).select_many(requests)

    assert [decision.selected for decision in decisions] == [
        Runtime.N8N,
        Runtime.PIPEDREAM,
        Runtime.ISOLATED_CODE,
        Runtime.BROWSER,
    ]


def test_execution_requires_an_effect_and_action_allowlist_parser_fails_closed():
    profiles = default_runtime_profiles(n8n_ready=True, pipedream_ready=False)
    request = RuntimeRequest(step_id="unknown", kind=TaskKind.WORKFLOW)

    blocked = RuntimeSelector(profiles).select(
        request,
        mode=SelectionMode.EXECUTION,
    )

    assert blocked.selected is None
    assert blocked.rejected["n8n"] == "effect_unclassified"
    assert parse_action_contracts("a-read@1.2.3,b-read@2.0.0") == {
        ("a-read", "1.2.3"),
        ("b-read", "2.0.0"),
    }
    with pytest.raises(RuntimeSelectionError, match="non versionné"):
        parse_action_contracts("a-read")


def test_validated_ir_step_preserves_exact_execution_contract():
    step = AutomationStep(
        step_id="read-sheet",
        kind=StepKind.INTEGRATION_ACTION,
        effect=Effect.READ,
        provider="pipedream",
        component_key="google_sheets-get-values",
        component_version="0.4.2",
        account_ref="apn_account",
        inputs={"spreadsheetId": "sheet-1"},
    )

    request = request_from_ir_step(step)

    assert request.kind is TaskKind.INTEGRATION_ACTION
    assert request.effect is Effect.READ
    assert request.action_contract == ("google_sheets-get-values", "0.4.2")
    assert request.required_runtime is Runtime.PIPEDREAM

    profiles = default_runtime_profiles(
        n8n_ready=True,
        pipedream_ready=True,
        pipedream_read_actions={("google_sheets-get-values", "0.4.2")},
        reliability={Runtime.N8N: 1.0, Runtime.PIPEDREAM: 0.9},
    )
    decision = RuntimeSelector(profiles).select(request)
    assert decision.selected is Runtime.PIPEDREAM
    assert decision.rejected["n8n"] == "compiled_for_other_runtime"


def test_compiled_ir_rejects_an_unknown_integration_provider():
    step = AutomationStep(
        step_id="read-sheet",
        kind=StepKind.INTEGRATION_ACTION,
        effect=Effect.READ,
        provider="untrusted-provider",
        component_key="read-values",
        component_version="1.0.0",
        inputs={},
    )
    with pytest.raises(RuntimeSelectionError, match="non supporté"):
        request_from_ir_step(step)


def test_server_runtime_plan_is_public_but_remains_planning_only(monkeypatch):
    import server  # noqa: E402

    monkeypatch.setattr(
        server,
        "pipedream_public_status",
        lambda: {"ready": True},
    )
    monkeypatch.setenv(
        "PIPEDREAM_READ_ACTIONS",
        "google_sheets-get-values@0.4.2",
    )
    plan = server._build_runtime_plan(
        {"services_nommes": ["Google Sheets"], "canaux_sortie": []},
        {"url": "https://n8n.example.test", "key": "opaque"},
    )
    payload = server._job_status_payload({"runtime_plan": plan})

    assert plan["decisions"][0]["selected"] == "n8n"
    assert plan["executable"] is False
    assert payload["runtime_plan"] == plan


def test_server_runtime_plan_blocks_without_a_ready_n8n(monkeypatch):
    import server  # noqa: E402

    monkeypatch.delenv("N8N_API_KEY", raising=False)
    monkeypatch.setattr(
        server,
        "pipedream_public_status",
        lambda: {"ready": False},
    )
    plan = server._build_runtime_plan(
        {"services_nommes": ["HubSpot"], "canaux_sortie": []},
        None,
    )

    assert plan["blocked_steps"] == ["integration-1"]
    assert plan["decisions"][0]["selected"] is None


def test_server_bench_key_does_not_claim_a_client_n8n_runtime(monkeypatch):
    import server  # noqa: E402

    monkeypatch.setenv("N8N_API_KEY", "opaque-bench-key")
    monkeypatch.setattr(server, "pipedream_public_status", lambda: {"ready": False})
    plan = server._build_runtime_plan(
        {"services_nommes": ["HubSpot"], "canaux_sortie": []},
        None,
    )

    assert plan["blocked_steps"] == ["integration-1"]
    assert plan["decisions"][0]["selected"] is None
    assert plan["readiness"] == {
        "n8n_runtime": False,
        "n8n_validation_bench": True,
        "pipedream_runtime": False,
    }
