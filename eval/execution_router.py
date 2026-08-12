"""Safe provider-neutral execution routing for Fluxo sandbox builds.

This module is intentionally *not* a production side-effect runner.  Reads may
reach an injected provider so that DEMA can validate a workflow against real
customer data.  Writes and destructive operations are always captured and are
never delegated, which makes an accidental real-world side effect impossible
through this route.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re
from typing import Any, Mapping, Protocol

try:  # Package import in the application; flat import in legacy eval scripts.
    from .automation_ir import AutomationIR, AutomationStep, Effect, StepKind
except ImportError:  # pragma: no cover - exercised by the repository's flat imports
    from automation_ir import AutomationIR, AutomationStep, Effect, StepKind


class ExecutionProvider(Protocol):
    """Minimal injectable provider contract used by the sandbox router."""

    def execute_action(
        self,
        workspace_id: str,
        component_key: str,
        component_version: str,
        account_ref: str | None,
        inputs: Mapping[str, Any],
    ) -> Any:
        """Execute one read-only integration action."""

    def effect_for_action(self, component_key: str, component_version: str) -> str | None:
        """Return a server-audited effect, or None when no contract exists."""

    def execute_code(
        self,
        workspace_id: str,
        runtime: str,
        runtime_version: str,
        source: str,
        inputs: Mapping[str, Any],
    ) -> Any:
        """Execute a pure transformation in a certified remote sandbox."""

    def effect_for_code(self, runtime: str, runtime_version: str) -> str | None:
        """Return ``read`` only for an exact certified polyglot runtime."""


class ExecutionStatus(str, Enum):
    """Normalized outcome of an attempted step."""

    SUCCEEDED = "succeeded"
    CAPTURED = "captured"
    FAILED = "failed"
    SKIPPED = "skipped"


_SENSITIVE_KEY_PARTS = (
    "accesstoken", "refreshtoken", "idtoken", "clientsecret", "secretkey",
    "password", "passwd", "authorization", "credential", "apikey",
    "privatekey", "cookie", "sessionid",
)
_BEARER_RE = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")
_BASIC_RE = re.compile(r"(?i)\bbasic\s+[A-Za-z0-9+/=]{8,}")
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_ASSIGNMENT_RE = re.compile(
    r"(?i)\b(api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"client[_-]?secret|private[_-]?key|password|passwd|secret|authorization|"
    r"set-cookie|cookie)(\s*[:=]\s*)[^\s,;&}\]]+"
)
_PEM_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
    re.DOTALL,
)
_COMMON_TOKEN_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{12,}|gh[opusr]_[A-Za-z0-9]{20,}|"
    r"glpat-[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{12,}|"
    r"ya29\.[A-Za-z0-9._-]{12,})(?![A-Za-z0-9])"
)


def _sensitive_key(key: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return (
        normalized in {"token", "secret"}
        or normalized.endswith("secret")
        or any(part in normalized for part in _SENSITIVE_KEY_PARTS)
    )


def _safe_string(value: str) -> str:
    value = _BEARER_RE.sub("Bearer [REDACTED]", value)
    value = _BASIC_RE.sub("Basic [REDACTED]", value)
    value = _JWT_RE.sub("[REDACTED]", value)
    value = _PEM_RE.sub("[REDACTED PRIVATE KEY]", value)
    value = _COMMON_TOKEN_RE.sub("[REDACTED]", value)
    return _ASSIGNMENT_RE.sub(lambda match: f"{match.group(1)}{match.group(2)}[REDACTED]", value)


def sanitize_result(value: Any, _seen: set[int] | None = None) -> Any:
    """Return a JSON-safe value with credential-bearing fields removed.

    Unknown objects are represented only by their type.  Their ``repr`` is not
    used because third-party exceptions and SDK objects commonly include
    authorization headers in it.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return _safe_string(value)
    if isinstance(value, bytes):
        return {"omitted": "binary", "bytes": len(value)}

    seen = _seen if _seen is not None else set()
    identity = id(value)
    if identity in seen:
        return {"omitted": "recursive_value"}
    seen.add(identity)
    try:
        if isinstance(value, Mapping):
            sanitized: dict[str, Any] = {}
            for index, (key, item) in enumerate(value.items()):
                raw_key = str(key)
                safe_key = _safe_string(raw_key)
                if _sensitive_key(raw_key) or safe_key != raw_key:
                    sanitized[f"[REDACTED_KEY_{index}]"] = "[REDACTED]"
                else:
                    sanitized[safe_key] = sanitize_result(item, seen)
            return sanitized
        if isinstance(value, (list, tuple, set, frozenset)):
            return [sanitize_result(item, seen) for item in value]
        return {"type": type(value).__name__, "omitted": "non_json_value"}
    finally:
        seen.discard(identity)


@dataclass(frozen=True)
class ExecutionResult:
    """Secret-free, provider-independent result recorded for one build step."""

    build_id: str
    step_id: str
    provider: str
    status: ExecutionStatus
    error_category: str | None
    output: Any = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "status", ExecutionStatus(self.status))
        object.__setattr__(self, "output", sanitize_result(self.output))

    def to_dict(self) -> dict[str, Any]:
        """Return the normalized result shape consumed by DEMA telemetry."""
        return {
            "build_id": self.build_id,
            "step_id": self.step_id,
            "provider": self.provider,
            "status": self.status.value,
            "error_category": self.error_category,
            "output": sanitize_result(self.output),
        }


def _error_category(exc: Exception) -> str:
    if isinstance(exc, _UnverifiedEffectError):
        return "unverified_effect"
    status = getattr(exc, "status_code", None) or getattr(exc, "status", None)
    if status in (401, 403):
        return "provider_auth"
    if status == 429:
        return "provider_rate_limit"
    if isinstance(status, int) and status >= 500:
        return "external_dependency"
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return "external_dependency"
    if isinstance(exc, (KeyError, ValueError, TypeError)):
        return "provider_contract"
    return "provider_error"


class _UnverifiedEffectError(RuntimeError):
    """A generated effect label had no matching trusted server contract."""


class ExecutionRouter:
    """Run safe reads and capture every side effect in sandbox/dry-run mode."""

    def __init__(
        self,
        providers: Mapping[str, ExecutionProvider],
        *,
        workspace_id: str,
        mode: str = "sandbox",
    ):
        if mode not in {"sandbox", "dry_run"}:
            raise ValueError("ExecutionRouter only supports sandbox or dry_run mode")
        if not isinstance(workspace_id, str) or not workspace_id.strip():
            raise ValueError("workspace_id must be a non-empty string")
        self._providers = dict(providers)
        # The workspace is execution context, not part of the portable IR and
        # never part of the public result.  Adapters must use it to enforce
        # tenant ownership of every opaque account reference.
        self._workspace_id = workspace_id.strip()
        self.mode = mode

    def _execute_read(self, provider: ExecutionProvider, step: AutomationStep) -> Any:
        if step.kind is StepKind.INTEGRATION_ACTION:
            resolver = getattr(provider, "effect_for_action", None)
            verified = resolver(step.component_key, step.component_version) if resolver else None
            if verified != Effect.READ.value:
                raise _UnverifiedEffectError("integration action is not certified read-only")
            return provider.execute_action(
                self._workspace_id,
                step.component_key,
                step.component_version,
                step.account_ref,
                step.inputs,
            )
        if step.kind is StepKind.CODE:
            resolver = getattr(provider, "effect_for_code", None)
            verified = resolver(step.runtime, step.runtime_version) if resolver else None
            if verified != Effect.READ.value:
                raise _UnverifiedEffectError("code runtime is not certified read-only")
            executor = getattr(provider, "execute_code", None)
            if executor is None:
                raise _UnverifiedEffectError("code provider has no isolated executor")
            return executor(
                self._workspace_id,
                step.runtime,
                step.runtime_version,
                step.source,
                step.inputs,
            )
        # Browser instructions cannot be proven side-effect-free from generated
        # text. They remain closed until a captured, policy-gated agent exists.
        raise _UnverifiedEffectError("runtime has no isolated read contract")

    def execute_step(self, build_id: str, step: AutomationStep) -> ExecutionResult:
        """Execute one safe step, without ever delegating external side effects."""
        if step.effect is not Effect.READ:
            return ExecutionResult(
                build_id=build_id,
                step_id=step.step_id,
                provider=step.provider,
                status=ExecutionStatus.CAPTURED,
                error_category=None,
                output={
                    "effect": step.effect.value,
                    "mode": self.mode,
                    "executed": False,
                },
            )

        provider = self._providers.get(step.provider)
        if provider is None:
            return ExecutionResult(
                build_id=build_id,
                step_id=step.step_id,
                provider=step.provider,
                status=ExecutionStatus.FAILED,
                error_category="provider_unavailable",
            )
        try:
            output = self._execute_read(provider, step)
        except Exception as exc:  # noqa: BLE001 - normalized at the provider boundary
            return ExecutionResult(
                build_id=build_id,
                step_id=step.step_id,
                provider=step.provider,
                status=ExecutionStatus.FAILED,
                error_category=_error_category(exc),
                # Never include the provider exception text: SDK errors commonly
                # echo headers, account data, or configured props.
                output={"exception_type": type(exc).__name__},
            )
        return ExecutionResult(
            build_id=build_id,
            step_id=step.step_id,
            provider=step.provider,
            status=ExecutionStatus.SUCCEEDED,
            error_category=None,
            output=output,
        )

    def execute(self, automation: AutomationIR) -> tuple[ExecutionResult, ...]:
        """Execute a build in dependency order and normalize every result."""
        pending = {step.step_id: step for step in automation.steps}
        completed: dict[str, ExecutionResult] = {}
        ordered: list[ExecutionResult] = []

        while pending:
            ready = [
                step for step in automation.steps
                if step.step_id in pending and set(step.depends_on) <= set(completed)
            ]
            # AutomationIR already rejects cycles, so this is defensive only.
            if not ready:  # pragma: no cover
                raise RuntimeError("validated automation has no executable dependency order")
            for step in ready:
                failed_dependency = next(
                    (
                        dependency for dependency in step.depends_on
                        if completed[dependency].status in {
                            ExecutionStatus.FAILED,
                            ExecutionStatus.SKIPPED,
                            ExecutionStatus.CAPTURED,
                        }
                    ),
                    None,
                )
                if failed_dependency is None:
                    result = self.execute_step(automation.build_id, step)
                else:
                    result = ExecutionResult(
                        build_id=automation.build_id,
                        step_id=step.step_id,
                        provider=step.provider,
                        status=ExecutionStatus.SKIPPED,
                        error_category="dependency_failed",
                        output={"dependency_step_id": failed_dependency},
                    )
                completed[step.step_id] = result
                ordered.append(result)
                del pending[step.step_id]
        return tuple(ordered)
