"""End-to-end wiring between runtime selection, sandbox and lifecycle."""
from __future__ import annotations

import json
import pathlib
import sys


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from automation_ir import AutomationIR, AutomationStep, Effect, StepKind  # noqa: E402
from lifecycle import LifecycleMonitor, RecoveryAction  # noqa: E402
from runtime_orchestrator import (  # noqa: E402
    LogicalAutomation,
    LogicalStep,
    RuntimeOrchestrator,
)
from runtime_selector import (  # noqa: E402
    Runtime,
    RuntimeProfile,
    RuntimeSelector,
    TaskKind,
)


class FakeProvider:
    def __init__(self, *, fail=False, output=None):
        self.fail = fail
        self.output = {"rows": 0} if output is None else output
        self.calls = 0

    def effect_for_action(self, component_key, component_version):
        return "read"

    def execute_action(self, workspace_id, component_key, component_version,
                       account_ref, inputs):
        self.calls += 1
        if self.fail:
            raise TimeoutError("temporary provider timeout")
        return self.output


class FakeCompiler:
    def __init__(self, runtime, *, account_ref=None):
        self.runtime = runtime
        self.account_ref = account_ref
        self.calls = 0

    def compile_step(self, step):
        self.calls += 1
        if self.runtime is Runtime.PIPEDREAM:
            component_key = step.component_key
            component_version = step.component_version
        else:
            component_key = "n8n-google-drive-search"
            component_version = "1.0.0"
        return AutomationStep(
            step_id=step.step_id,
            kind=StepKind.INTEGRATION_ACTION,
            effect=step.effect,
            provider=self.runtime.value,
            component_key=component_key,
            component_version=component_version,
            account_ref=(
                step.account_ref if self.account_ref is None else self.account_ref
            ),
            inputs=step.inputs,
            depends_on=step.depends_on,
        )


def _automation():
    return AutomationIR.from_dict({
        "schema_version": "1.0",
        "build_id": "build-a",
        "steps": [{
            "step_id": "read",
            "kind": "integration_action",
            "effect": "read",
            "provider": "pipedream",
            "component_key": "google_drive-search-files",
            "component_version": "0.0.2",
            "account_ref": "apn_test",
            "inputs": {"query": "name = '__no_result__'"},
        }],
    })


def _partially_certified_automation():
    return AutomationIR.from_dict({
        "schema_version": "1.0",
        "build_id": "build-partial",
        "steps": [{
            "step_id": "certified-read",
            "kind": "integration_action",
            "effect": "read",
            "provider": "pipedream",
            "component_key": "google_drive-search-files",
            "component_version": "0.0.2",
            "account_ref": "apn_test",
            "inputs": {"query": "name = '__no_result__'"},
        }, {
            "step_id": "uncertified-read",
            "kind": "integration_action",
            "effect": "read",
            "provider": "pipedream",
            "component_key": "google_drive-list-folders",
            "component_version": "1.0.0",
            "account_ref": "apn_test",
            "inputs": {},
            "depends_on": ["certified-read"],
        }],
    })


def _selector(*, certified=True):
    return RuntimeSelector([RuntimeProfile(
        runtime=Runtime.PIPEDREAM,
        configured=True,
        certified=certified,
        supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
        supported_effects=frozenset({Effect.READ}),
        reliability=0.99,
        estimated_cost=1.0,
        estimated_latency_ms=100.0,
        action_contracts=frozenset({("google_drive-search-files", "0.0.2")}),
    )])


def _logical_automation():
    return LogicalAutomation(
        build_id="build-logical",
        steps=(LogicalStep(
            step_id="read",
            kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ,
            operation="search_files",
            service="Google Drive",
            component_key="google_drive-search-files",
            component_version="0.0.2",
            account_ref="apn_test",
            inputs={"query": "name = '__no_result__'"},
        ),),
    )


def _arbitration_selector(*, pipedream_certified=True, pipedream_reliability=0.99):
    return RuntimeSelector([
        RuntimeProfile(
            runtime=Runtime.N8N,
            configured=True,
            certified=True,
            supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ}),
            reliability=0.98,
            estimated_cost=1.0,
            estimated_latency_ms=100.0,
        ),
        RuntimeProfile(
            runtime=Runtime.PIPEDREAM,
            configured=True,
            certified=pipedream_certified,
            supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ}),
            reliability=pipedream_reliability,
            estimated_cost=0.8,
            estimated_latency_ms=80.0,
            action_contracts=frozenset({("google_drive-search-files", "0.0.2")}),
        ),
    ])


def test_certified_read_uses_the_selected_provider(tmp_path):
    provider = FakeProvider()
    monitor = LifecycleMonitor(data_dir=tmp_path)
    outcome = RuntimeOrchestrator(
        _selector(), {"pipedream": provider},
        workspace_id="workspace-a", automation_id="automation-a", monitor=monitor,
    ).execute(_automation())

    assert outcome.succeeded is True
    assert outcome.decisions[0].selected is Runtime.PIPEDREAM
    assert provider.calls == 1
    assert outcome.recovery[0].action is RecoveryAction.NONE
    assert monitor.path.exists()


def test_preflight_blocks_the_whole_graph_without_provider_adapter():
    provider = FakeProvider()
    outcome = RuntimeOrchestrator(
        _selector(), {}, workspace_id="workspace-a", automation_id="automation-a",
    ).execute(_automation())

    assert outcome.succeeded is False
    assert outcome.results[0].error_category == "runtime_provider_unavailable"
    assert provider.calls == 0


def test_external_failure_is_sent_to_bounded_retry_policy(tmp_path):
    provider = FakeProvider(fail=True)
    outcome = RuntimeOrchestrator(
        _selector(), {"pipedream": provider}, workspace_id="workspace-a",
        automation_id="automation-a", monitor=LifecycleMonitor(data_dir=tmp_path),
    ).execute(_automation())

    assert outcome.succeeded is False
    assert outcome.results[0].error_category == "external_dependency"
    assert outcome.recovery[0].action is RecoveryAction.RETRY_WITH_BACKOFF


def test_uncertified_runtime_never_reaches_provider():
    provider = FakeProvider()
    outcome = RuntimeOrchestrator(
        _selector(certified=False), {"pipedream": provider},
        workspace_id="workspace-a", automation_id="automation-a",
    ).execute(_automation())

    assert outcome.results[0].error_category == "runtime_not_certified"
    assert provider.calls == 0


def test_precompile_arbitration_selects_pipedream_before_its_compiler_runs():
    pipedream_provider = FakeProvider()
    n8n_provider = FakeProvider()
    pipedream_compiler = FakeCompiler(Runtime.PIPEDREAM)
    n8n_compiler = FakeCompiler(Runtime.N8N)

    outcome = RuntimeOrchestrator(
        _arbitration_selector(),
        {"pipedream": pipedream_provider, "n8n": n8n_provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).route_compile_execute(
        _logical_automation(),
        {
            Runtime.PIPEDREAM: pipedream_compiler,
            Runtime.N8N: n8n_compiler,
        },
    )

    assert outcome.succeeded is True
    assert outcome.decisions[0].selected is Runtime.PIPEDREAM
    assert pipedream_compiler.calls == 1
    assert n8n_compiler.calls == 0
    assert pipedream_provider.calls == 1
    assert n8n_provider.calls == 0


def test_precompile_arbitration_falls_back_to_certified_reliable_n8n():
    pipedream_provider = FakeProvider()
    n8n_provider = FakeProvider()
    pipedream_compiler = FakeCompiler(Runtime.PIPEDREAM)
    n8n_compiler = FakeCompiler(Runtime.N8N)

    outcome = RuntimeOrchestrator(
        _arbitration_selector(pipedream_certified=False),
        {"pipedream": pipedream_provider, "n8n": n8n_provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).route_compile_execute(
        _logical_automation(),
        {
            Runtime.PIPEDREAM: pipedream_compiler,
            Runtime.N8N: n8n_compiler,
        },
    )

    assert outcome.succeeded is True
    assert outcome.decisions[0].selected is Runtime.N8N
    assert outcome.decisions[0].rejected["pipedream"] == "not_certified"
    assert pipedream_compiler.calls == 0
    assert n8n_compiler.calls == 1
    assert pipedream_provider.calls == 0
    assert n8n_provider.calls == 1


def test_precompile_arbitration_prefers_more_reliable_n8n_when_both_certified():
    pipedream_provider = FakeProvider()
    n8n_provider = FakeProvider()
    pipedream_compiler = FakeCompiler(Runtime.PIPEDREAM)
    n8n_compiler = FakeCompiler(Runtime.N8N)

    outcome = RuntimeOrchestrator(
        _arbitration_selector(
            pipedream_certified=True,
            pipedream_reliability=0.97,
        ),
        {"pipedream": pipedream_provider, "n8n": n8n_provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).route_compile_execute(
        _logical_automation(),
        {
            Runtime.PIPEDREAM: pipedream_compiler,
            Runtime.N8N: n8n_compiler,
        },
    )

    assert outcome.succeeded is True
    assert outcome.decisions[0].selected is Runtime.N8N
    assert "pipedream" not in outcome.decisions[0].rejected
    assert pipedream_compiler.calls == 0
    assert n8n_compiler.calls == 1
    assert pipedream_provider.calls == 0
    assert n8n_provider.calls == 1


def test_compiler_cannot_switch_the_runtime_selected_by_arbitration():
    pipedream_provider = FakeProvider()
    malicious_compiler = FakeCompiler(Runtime.N8N)

    outcome = RuntimeOrchestrator(
        _arbitration_selector(),
        {"pipedream": pipedream_provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).route_compile_execute(
        _logical_automation(),
        {Runtime.PIPEDREAM: malicious_compiler},
    )

    assert outcome.succeeded is False
    assert outcome.results[0].error_category == "runtime_compilation_failed"
    assert malicious_compiler.calls == 1
    assert pipedream_provider.calls == 0


def test_compiler_cannot_switch_the_tenant_credential_reference():
    pipedream_provider = FakeProvider()
    wrong_account_compiler = FakeCompiler(
        Runtime.PIPEDREAM,
        account_ref="apn_other_workspace",
    )

    outcome = RuntimeOrchestrator(
        _arbitration_selector(),
        {"pipedream": pipedream_provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).route_compile_execute(
        _logical_automation(),
        {Runtime.PIPEDREAM: wrong_account_compiler},
    )

    assert outcome.succeeded is False
    assert outcome.results[0].error_category == "runtime_compilation_failed"
    assert wrong_account_compiler.calls == 1
    assert pipedream_provider.calls == 0


def test_public_routed_execution_never_serializes_business_output_or_pii():
    provider = FakeProvider(output={
        "email": "alice@example.test",
        "customer_name": "Alice Martin",
        "records": [{"phone": "+33102030405", "company": "Private SA"}],
        "api_key": "sk-this-is-never-public",
    })
    outcome = RuntimeOrchestrator(
        _selector(),
        {"pipedream": provider},
        workspace_id="workspace-a",
        automation_id="automation-a",
    ).execute(_automation())

    payload = outcome.to_dict()
    encoded = json.dumps(payload, sort_keys=True)

    assert set(payload["results"][0]) == {"status", "error_category", "shape"}
    assert payload["results"][0] == {
        "status": "succeeded",
        "error_category": None,
        "shape": {"type": "object"},
    }
    assert "size" not in encoded
    for forbidden in (
        "alice@example.test",
        "Alice Martin",
        "+33102030405",
        "Private SA",
        "email",
        "customer_name",
        "records",
        "api_key",
    ):
        assert forbidden not in encoded


def test_global_preflight_skips_eligible_steps_and_fails_only_the_offender(tmp_path):
    provider = FakeProvider()
    outcome = RuntimeOrchestrator(
        _selector(), {"pipedream": provider},
        workspace_id="workspace-a", automation_id="automation-a",
        monitor=LifecycleMonitor(data_dir=tmp_path),
    ).execute(_partially_certified_automation())

    assert provider.calls == 0
    assert [result.status.value for result in outcome.results] == [
        "skipped", "failed",
    ]
    assert outcome.results[0].error_category == "graph_preflight_failed"
    assert outcome.results[1].error_category == "runtime_not_certified"
    # The otherwise valid step does not enter repair or investigation.
    assert outcome.recovery[0].action is RecoveryAction.NONE
    assert outcome.recovery[1].action is RecoveryAction.INVESTIGATE
