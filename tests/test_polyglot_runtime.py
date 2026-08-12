from __future__ import annotations

import json
import pathlib
import stat
import sys
import time

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from automation_ir import AutomationStep, Effect, StepKind  # noqa: E402
from execution_router import ExecutionRouter, ExecutionStatus  # noqa: E402
from polyglot_runtime import (  # noqa: E402
    BackendResult,
    ComputeProgram,
    Language,
    ModalSandboxBackend,
    PolyglotCertificate,
    PolyglotExecutionProvider,
    PolyglotPolicyError,
    PolyglotRuntime,
    REVIEWED_RUNTIMES,
)
from runtime_selector import Runtime, default_runtime_profiles  # noqa: E402


class FakeCertifiedBackend:
    def __init__(self, *, certified: bool = True, output=None):
        self.is_certified = certified
        self.output = output if output is not None else {"total": 6}
        self.calls = 0

    def certified(self) -> bool:
        return self.is_certified

    def execute(self, program, input_json, limits):
        self.calls += 1
        assert json.loads(input_json) == {"values": [1, 2, 3]}
        assert program.language is Language.PYTHON
        assert limits.memory_mib <= 1024
        return BackendResult(True, output=self.output)


def test_all_reviewed_languages_require_exact_runtime_version() -> None:
    for language, version in REVIEWED_RUNTIMES.items():
        program = ComputeProgram(language, version, "print('{}')")
        assert program.language is language
    with pytest.raises(PolyglotPolicyError):
        ComputeProgram(Language.RUST, "latest", "fn main() {}")


def test_source_and_input_reject_credentials_before_backend() -> None:
    with pytest.raises(PolyglotPolicyError):
        ComputeProgram(Language.PYTHON, REVIEWED_RUNTIMES[Language.PYTHON], "api_key='sk-secretsecretsecret'")
    backend = FakeCertifiedBackend()
    runtime = PolyglotRuntime(backend)
    program = ComputeProgram(Language.PYTHON, REVIEWED_RUNTIMES[Language.PYTHON], "print('{}')")
    result = runtime.execute(program, {"client_secret": "never-forward"})
    assert result.error_category == "secret_input_rejected"
    assert backend.calls == 0


def test_runtime_stays_closed_without_remote_certificate() -> None:
    backend = FakeCertifiedBackend(certified=False)
    runtime = PolyglotRuntime(backend)
    program = ComputeProgram(Language.PYTHON, REVIEWED_RUNTIMES[Language.PYTHON], "print('{}')")
    result = runtime.execute(program, {"values": [1, 2, 3]})
    assert result.error_category == "runtime_not_certified"
    assert backend.calls == 0


def test_certified_runtime_keeps_business_output_out_of_public_status() -> None:
    backend = FakeCertifiedBackend(output={"email": "client@example.test", "total": 6})
    runtime = PolyglotRuntime(backend)
    program = ComputeProgram(Language.PYTHON, REVIEWED_RUNTIMES[Language.PYTHON], "print('{}')")
    result = runtime.execute(program, {"values": [1, 2, 3]})
    encoded = json.dumps(result.to_dict())
    assert result.status == "succeeded"
    assert result.to_dict() == {"status": "succeeded", "error_category": None, "shape": {"type": "object"}}
    assert "client@example.test" not in encoded
    assert "client@example.test" not in repr(result)


def test_private_fresh_certificate_is_required(tmp_path) -> None:
    image = "fluxo-polyglot:v1"
    certificate_path = tmp_path / "certificate.json"
    certificate_path.write_text(json.dumps({
        "image": image,
        "issued_at": int(time.time()),
        "identity_unprivileged": True,
        "network_blocked": True,
        "memory_bounded": True,
        "cpu_bounded": True,
        "timeout_bounded": True,
        "filesystem_ephemeral": True,
        "languages": {language.value: version for language, version in REVIEWED_RUNTIMES.items()},
    }))
    certificate_path.chmod(0o600)
    assert PolyglotCertificate.load(certificate_path, image) is not None
    certificate_path.chmod(0o644)
    assert stat.S_IMODE(certificate_path.stat().st_mode) == 0o644
    assert PolyglotCertificate.load(certificate_path, image) is None


def test_modal_backend_is_unavailable_without_tokens_or_sdk(tmp_path) -> None:
    backend = ModalSandboxBackend(
        env={"FLUXO_MODAL_IMAGE": "fluxo-polyglot:v1"}, root=tmp_path
    )
    assert backend.certified() is False


def test_modal_commands_always_drop_root() -> None:
    command = ModalSandboxBackend._as_runner(("python3", "/tmp/main.py"))
    assert command[:5] == (
        "setpriv", "--reuid=10001", "--regid=10001", "--init-groups", "--",
    )
    assert command[-2:] == ("python3", "/tmp/main.py")


def test_execution_router_can_run_only_certified_pure_code() -> None:
    backend = FakeCertifiedBackend()
    provider = PolyglotExecutionProvider(PolyglotRuntime(backend))
    router = ExecutionRouter({"isolated_code": provider}, workspace_id="workspace-a")
    step = AutomationStep(
        step_id="sum-values",
        kind=StepKind.CODE,
        effect=Effect.READ,
        provider="isolated_code",
        runtime=Language.PYTHON.value,
        runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        source="print('{}')",
        inputs={"values": [1, 2, 3]},
    )
    result = router.execute_step("build-a", step)
    assert result.status is ExecutionStatus.SUCCEEDED
    assert result.output == {"total": 6}


def test_default_selector_requires_both_ready_and_certificate() -> None:
    profiles = default_runtime_profiles(
        n8n_ready=False,
        pipedream_ready=False,
        isolated_code_ready=True,
        isolated_code_certified=False,
    )
    code = next(profile for profile in profiles if profile.runtime is Runtime.ISOLATED_CODE)
    assert code.configured is True
    assert code.certified is False
    profiles = default_runtime_profiles(
        n8n_ready=False,
        pipedream_ready=False,
        isolated_code_ready=True,
        isolated_code_certified=True,
    )
    code = next(profile for profile in profiles if profile.runtime is Runtime.ISOLATED_CODE)
    assert code.certified is True
