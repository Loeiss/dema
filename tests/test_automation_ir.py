"""Provider-neutral IR and side-effect-safe execution routing."""
from __future__ import annotations

import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from automation_ir import (  # noqa: E402
    AutomationIR,
    AutomationStep,
    AutomationTrigger,
    Effect,
    IRValidationError,
    StepKind,
    TriggerKind,
)
from execution_router import ExecutionRouter  # noqa: E402


def _integration(step_id: str = "read-sheet", *, effect: str = "read",
                 depends_on: list[str] | None = None) -> dict:
    return {
        "step_id": step_id,
        "kind": "integration_action",
        "effect": effect,
        "provider": "pipedream",
        "component_key": "google_sheets-get-values",
        "component_version": "0.4.2",
        "account_ref": "apn_google_test",
        "inputs": {"spreadsheet_id": "sheet-1"},
        "depends_on": depends_on or [],
    }


def test_ir_round_trip_covers_integration_code_and_browser_steps():
    raw = {
        "schema_version": "1.0",
        "build_id": "build-123",
        "metadata": {"family": "lead_sync"},
        "steps": [
            _integration(),
            {
                "step_id": "score",
                "kind": "code",
                "effect": "read",
                "provider": "local",
                "runtime": "python",
                "runtime_version": "3.12.4",
                "source": "result = inputs['rows']",
                "inputs": {"rows": "{{ read-sheet.output }}"},
                "depends_on": ["read-sheet"],
            },
            {
                "step_id": "inspect-site",
                "kind": "browser",
                "effect": "read",
                "provider": "browserbase",
                "instruction": "Open the public company page and extract its title.",
                "session_ref": "browser-session-1",
                "inputs": {"url": "https://example.test"},
                "depends_on": ["score"],
            },
        ],
    }

    automation = AutomationIR.from_dict(raw)

    assert automation.steps[0].kind is StepKind.INTEGRATION_ACTION
    assert automation.steps[0].effect is Effect.READ
    assert AutomationIR.from_json(automation.to_json()).to_dict() == raw


@pytest.mark.parametrize("version", ["", "latest", "1.x", "^1.2.3", ">=1.0", "1.2.*"])
def test_integration_component_version_must_be_pinned(version):
    raw = _integration()
    raw["component_version"] = version

    with pytest.raises(IRValidationError, match="pinned version|non-empty"):
        AutomationStep.from_dict(raw)


def test_strict_validation_rejects_unknown_fields_invalid_json_and_cycles():
    unknown = _integration()
    unknown["sdk_object"] = {"must": "not leak into the core"}
    with pytest.raises(IRValidationError, match="unknown step field"):
        AutomationStep.from_dict(unknown)

    invalid_json = _integration()
    invalid_json["inputs"] = {"score": float("nan")}
    with pytest.raises(IRValidationError, match="JSON-compatible"):
        AutomationStep.from_dict(invalid_json)

    first = _integration("first", depends_on=["second"])
    second = _integration("second", depends_on=["first"])
    with pytest.raises(IRValidationError, match="acyclic"):
        AutomationIR.from_dict({
            "schema_version": "1.0", "build_id": "cycle", "steps": [first, second]
        })


def test_ir_rejects_credentials_and_cannot_be_mutated_after_validation():
    secret = _integration()
    secret["inputs"] = {"client_secret": "must-never-be-persisted"}
    with pytest.raises(IRValidationError, match="opaque account references"):
        AutomationStep.from_dict(secret)

    bearer = _integration()
    bearer["inputs"] = {"header": "Bearer abcdefghijklmnopqrstuvwxyz"}
    with pytest.raises(IRValidationError, match="credential"):
        AutomationStep.from_dict(bearer)

    inline = _integration()
    inline["inputs"] = {"debug": "client_secret=must-never-be-persisted"}
    with pytest.raises(IRValidationError, match="credential"):
        AutomationStep.from_dict(inline)

    raw = _integration()
    raw["inputs"] = {"rows": [{"company": "Fluxo"}]}
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "immutable", "metadata": {"family": "sync"},
        "steps": [raw],
    })
    with pytest.raises(TypeError, match="immutable"):
        automation.steps[0].inputs["rows"] = []
    with pytest.raises(AttributeError):
        automation.steps[0].inputs["rows"].append({"company": "Changed"})
    with pytest.raises(TypeError, match="immutable"):
        automation.metadata["family"] = "changed"


def test_event_trigger_has_a_strict_provider_neutral_contract():
    trigger = AutomationTrigger(TriggerKind.EVENT, {
        "provider": "composio", "operation": "gmail.new_message",
        "config": {"interval": 2},
    })
    assert trigger.to_dict()["config"]["operation"] == "gmail.new_message"
    with pytest.raises(IRValidationError, match="requires provider"):
        AutomationTrigger(TriggerKind.EVENT, {"operation": "gmail.new_message"})


class _FakeProvider:
    def __init__(self):
        self.calls: list[str] = []

    def execute_action(self, workspace_id, component_key, component_version, account_ref, inputs):
        self.calls.append({
            "workspace_id": workspace_id,
            "component_key": component_key,
            "component_version": component_version,
            "account_ref": account_ref,
            "inputs": inputs,
        })
        return {
            "rows": [{"company": "Fluxo"}],
            "access_token": "must-never-appear",
            "debug": "Authorization: Bearer also-must-disappear",
        }

    def effect_for_action(self, component_key, component_version):
        return "read"


def test_read_calls_injected_provider_and_normalizes_a_secret_free_result():
    provider = _FakeProvider()
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-read", "steps": [_integration()]
    })

    result = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a"
    ).execute(automation)[0].to_dict()

    assert provider.calls == [{
        "workspace_id": "workspace-a",
        "component_key": "google_sheets-get-values",
        "component_version": "0.4.2",
        "account_ref": "apn_google_test",
        "inputs": {"spreadsheet_id": "sheet-1"},
    }]
    assert result["build_id"] == "build-read"
    assert result["step_id"] == "read-sheet"
    assert result["provider"] == "pipedream"
    assert result["status"] == "succeeded"
    assert result["error_category"] is None
    assert result["output"]["rows"] == [{"company": "Fluxo"}]
    assert "must-never-appear" not in str(result)
    assert "also-must-disappear" not in str(result)


@pytest.mark.parametrize("effect", ["write", "destructive"])
@pytest.mark.parametrize("mode", ["sandbox", "dry_run"])
def test_side_effects_are_captured_and_never_call_the_provider(effect, mode):
    provider = _FakeProvider()
    automation = AutomationIR.from_dict({
        "schema_version": "1.0",
        "build_id": "build-safe",
        "steps": [_integration("unsafe", effect=effect)],
    })

    result = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a", mode=mode
    ).execute(automation)[0].to_dict()

    assert provider.calls == []
    assert result["status"] == "captured"
    assert result["error_category"] is None
    assert result["output"] == {"effect": effect, "mode": mode, "executed": False}


def test_provider_failure_is_classified_without_returning_exception_secret():
    class UnauthorizedProvider:
        def effect_for_action(self, component_key, component_version):
            return "read"

        def execute_action(self, workspace_id, component_key, component_version,
                           account_ref, inputs):
            error = RuntimeError("Bearer secret-provider-token")
            error.status_code = 401
            raise error

    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-fail", "steps": [_integration()]
    })

    result = ExecutionRouter(
        {"pipedream": UnauthorizedProvider()}, workspace_id="workspace-a"
    ).execute(automation)[0].to_dict()

    assert result["status"] == "failed"
    assert result["error_category"] == "provider_auth"
    assert "secret-provider-token" not in str(result)


def test_failed_dependency_skips_later_read_without_provider_call():
    provider = _FakeProvider()
    automation = AutomationIR.from_dict({
        "schema_version": "1.0",
        "build_id": "build-dependency",
        "steps": [
            {**_integration("missing-provider"), "provider": "absent"},
            _integration("later", depends_on=["missing-provider"]),
        ],
    })

    results = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a"
    ).execute(automation)

    assert [result.status.value for result in results] == ["failed", "skipped"]
    assert results[1].error_category == "dependency_failed"
    assert provider.calls == []


def test_captured_write_does_not_unlock_a_dependent_external_read():
    provider = _FakeProvider()
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-captured-dependency",
        "steps": [
            _integration("captured-write", effect="write"),
            _integration("dependent-read", depends_on=["captured-write"]),
        ],
    })

    results = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a"
    ).execute(automation)

    assert [result.status.value for result in results] == ["captured", "skipped"]
    assert provider.calls == []


def test_generated_read_label_cannot_bypass_the_server_effect_contract():
    class UnverifiedProvider(_FakeProvider):
        def effect_for_action(self, component_key, component_version):
            return None

    provider = UnverifiedProvider()
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-mislabeled",
        "steps": [_integration(effect="read")],
    })

    result = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a"
    ).execute(automation)[0]

    assert result.status.value == "failed"
    assert result.error_category == "unverified_effect"
    assert provider.calls == []


@pytest.mark.parametrize("kind", ["code", "browser"])
def test_code_and_browser_reads_stay_closed_until_an_isolated_runtime_exists(kind):
    if kind == "code":
        step = {
            "step_id": "unsafe-runtime", "kind": "code", "effect": "read",
            "provider": "local", "runtime": "python", "runtime_version": "3.12.4",
            "source": "open('/tmp/side-effect', 'w').write('x')", "inputs": {},
        }
    else:
        step = {
            "step_id": "unsafe-runtime", "kind": "browser", "effect": "read",
            "provider": "browserbase", "instruction": "Delete the remote record",
            "inputs": {},
        }
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-runtime", "steps": [step],
    })

    result = ExecutionRouter(
        {step["provider"]: object()}, workspace_id="workspace-a"
    ).execute(automation)[0]

    assert result.status.value == "failed"
    assert result.error_category == "unverified_effect"


def test_result_redaction_covers_headers_private_keys_and_secrets_used_as_keys():
    provider = _FakeProvider()
    provider.execute_action = lambda *_args: {
        "headers": "Authorization: Basic dXNlcjpwYXNzd29yZA==\nCookie: sid=abc123",
        "config": "client_secret=top-secret private_key=not-for-logs",
        "pem": "-----BEGIN PRIVATE KEY-----\nABCDEF\n-----END PRIVATE KEY-----",
        "sk-example1234567890": "secret hidden in a mapping key",
        "prompt_tokens": 321,
    }
    automation = AutomationIR.from_dict({
        "schema_version": "1.0", "build_id": "build-redaction", "steps": [_integration()],
    })

    result = ExecutionRouter(
        {"pipedream": provider}, workspace_id="workspace-a"
    ).execute(automation)[0].to_dict()
    rendered = str(result)

    assert "dXNlcjpwYXNzd29yZA" not in rendered
    assert "sid=abc123" not in rendered
    assert "top-secret" not in rendered
    assert "not-for-logs" not in rendered
    assert "ABCDEF" not in rendered
    assert "sk-example1234567890" not in rendered
    assert result["output"]["prompt_tokens"] == 321
