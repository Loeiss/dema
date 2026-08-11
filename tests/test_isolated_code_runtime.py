"""Security contract for the opt-in local isolated-code prototype."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from isolated_code_runtime import (  # noqa: E402
    CodePolicyError,
    CodeRuntimeStatus,
    IsolatedCodePrototype,
    IsolationVerdict,
    MacOSSeatbeltBackend,
    _BackendRun,
    validate_expression,
)
from runtime_selector import Runtime, default_runtime_profiles  # noqa: E402


def _proven_verdict(*, router_certified=False) -> IsolationVerdict:
    return IsolationVerdict(
        backend="fake_proven_backend",
        supported=True,
        environment_clean=True,
        network_blocked=True,
        host_write_blocked=True,
        temporary_write_allowed=True,
        wall_bounded=True,
        cpu_bounded=True,
        memory_bounded=True,
        local_isolation_proven=True,
        router_certified=router_certified,
        reasons=("test_only", "execution_router_not_integrated"),
    )


class FakeBackend:
    def __init__(
        self,
        payload=None,
        *,
        timed_out=False,
        returncode=0,
        proven=True,
        certified=False,
    ):
        self.payload = {"ok": True, "output": payload}
        self.timed_out = timed_out
        self.returncode = returncode
        self.proven = proven
        self.certified = certified
        self.calls = 0

    def audit(self):
        verdict = _proven_verdict(router_certified=self.certified)
        if self.proven:
            return verdict
        return IsolationVerdict(
            backend=verdict.backend,
            supported=True,
            environment_clean=False,
            network_blocked=False,
            host_write_blocked=False,
            temporary_write_allowed=True,
            wall_bounded=False,
            cpu_bounded=False,
            memory_bounded=False,
            local_isolation_proven=False,
            router_certified=False,
            reasons=("local_isolation_probe_failed",),
        )

    def execute(self, request, limits):
        self.calls += 1
        # The request is JSON only and contains no inherited process state.
        assert set(json.loads(request)) == {"input", "source"}
        return _BackendRun(
            self.returncode,
            json.dumps(self.payload).encode("utf-8"),
            self.timed_out,
        )


@pytest.mark.parametrize(
    "source",
    [
        "__import__('os').environ",
        "input_data.__class__",
        "open('/etc/passwd').read()",
        "(lambda: 1)()",
        "[item for item in input_data]",
        "exec('result = 1')",
        "input_data := 1",
    ],
)
def test_policy_rejects_imports_attributes_io_and_dynamic_execution(source):
    with pytest.raises(CodePolicyError):
        validate_expression(source)


def test_policy_accepts_a_small_deterministic_read_transform():
    source = (
        "{'count': len(input_data['rows']), "
        "'total': sum(input_data['rows']), "
        "'ordered': sorted(input_data['rows'])}"
    )

    assert validate_expression(source) == source


def test_runtime_is_disabled_without_explicit_local_opt_in():
    backend = FakeBackend({"customer": "Alice"})
    runtime = IsolatedCodePrototype(backend)

    result = runtime.run("input_data", {"value": 1})

    assert result.status is CodeRuntimeStatus.FAILED
    assert result.error_category == "runtime_not_certified"
    assert backend.calls == 0


def test_failed_isolation_probe_stays_closed_before_code_execution():
    backend = FakeBackend({}, proven=False)
    runtime = IsolatedCodePrototype(backend, enable_local_prototype=True)

    result = runtime.run("input_data", {"value": 1})

    assert result.error_category == "isolation_unavailable"
    assert backend.calls == 0


def test_local_proof_without_router_certificate_never_executes():
    backend = FakeBackend({}, proven=True, certified=False)
    runtime = IsolatedCodePrototype(backend, enable_local_prototype=True)

    result = runtime.run("input_data", {"value": 1})

    assert result.error_category == "runtime_not_certified"
    assert backend.calls == 0


def test_credential_shaped_input_is_rejected_before_backend():
    backend = FakeBackend({}, certified=True)
    runtime = IsolatedCodePrototype(backend, enable_local_prototype=True)

    result = runtime.run("input_data", {"api_key": "sk-very-secret-value"})

    assert result.error_category == "secret_input_rejected"
    assert backend.calls == 0


def test_public_result_exposes_only_status_category_and_type():
    backend = FakeBackend({
        "email": "alice@example.test",
        "records": ["customer-1", "customer-2"],
        "authorization": "Bearer hidden-token-value",
    }, certified=True)
    runtime = IsolatedCodePrototype(backend, enable_local_prototype=True)

    result = runtime.run("input_data", {"value": 1})
    public = result.to_dict()
    encoded = json.dumps(public)

    assert result.status is CodeRuntimeStatus.SUCCEEDED
    assert "alice@example.test" not in repr(result)
    assert "customer-1" not in repr(result)
    assert public == {
        "status": "succeeded",
        "error_category": None,
        "shape": {"type": "object"},
    }
    for forbidden in (
        "alice@example.test",
        "customer-1",
        "customer-2",
        "authorization",
        "hidden-token-value",
        "size",
    ):
        assert forbidden not in encoded


def test_timeout_is_normalized_without_worker_output_or_exception():
    backend = FakeBackend({}, timed_out=True, returncode=-9, certified=True)
    runtime = IsolatedCodePrototype(backend, enable_local_prototype=True)

    result = runtime.run("input_data", {"value": 1})

    assert result.to_dict() == {
        "status": "failed",
        "error_category": "resource_timeout",
        "shape": {"type": "null"},
    }


def test_default_runtime_profiles_do_not_unlock_code_execution():
    profiles = default_runtime_profiles(n8n_ready=True, pipedream_ready=False)
    code_profile = next(
        profile for profile in profiles if profile.runtime is Runtime.ISOLATED_CODE
    )

    assert code_profile.configured is False
    assert code_profile.certified is False


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS Seatbelt integration")
def test_macos_seatbelt_audit_stays_closed_without_a_hard_memory_limit():
    backend = MacOSSeatbeltBackend()
    if not backend.supported:
        pytest.skip("sandbox-exec unavailable")
    verdict = backend.audit()

    assert verdict.supported is True
    assert verdict.environment_clean is True
    assert verdict.network_blocked is True
    assert verdict.host_write_blocked is True
    assert verdict.temporary_write_allowed is True
    assert verdict.wall_bounded is True
    assert verdict.cpu_bounded is True
    # CPython/macOS rejects the requested RLIMIT_AS on this host. A polling
    # watchdog would be racy and therefore is not accepted as proof.
    assert verdict.memory_bounded is False
    assert verdict.local_isolation_proven is False
    assert verdict.router_certified is False
    assert "hard_memory_limit_unavailable" in verdict.reasons
    assert "linux_ci_backend_missing" in verdict.reasons

    runtime = IsolatedCodePrototype(
        backend,
        enable_local_prototype=True,
    )
    result = runtime.run(
        "{'count': len(input_data['rows']), 'total': sum(input_data['rows'])}",
        {"rows": [2, 3, 5]},
    )

    assert result.status is CodeRuntimeStatus.FAILED
    assert result.error_category == "isolation_unavailable"
