"""Provider-neutral intermediate representation for Fluxo automations.

The IR is deliberately small.  It describes *what* a step must do without
embedding an n8n node, a Pipedream SDK object, or credentials in the workflow
graph.  Provider-specific adapters consume the stable fields below.

Only an explicitly pinned component version is accepted for integration
actions.  This makes a build reproducible and prevents a provider's ``latest``
alias from silently changing a previously certified automation.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import json
import re
from typing import Any, Mapping


SCHEMA_VERSION = "1.0"
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_UNPINNED_VERSIONS = {"latest", "current", "stable", "next", "head", "main", "master"}
_SECRET_KEY_PARTS = (
    "accesstoken", "refreshtoken", "idtoken", "clientsecret", "secretkey",
    "password", "passwd", "authorization", "credential", "apikey",
    "privatekey", "cookie", "sessionid", "authprovisionid",
)
_SECRET_VALUE_RE = re.compile(
    r"(?is)(?:\bbearer\s+[A-Za-z0-9._~+/=-]{8,}|"
    r"\bbasic\s+[A-Za-z0-9+/=]{8,}|"
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_-]{12,}|gh[opusr]_[A-Za-z0-9]{20,}|"
    r"glpat-[A-Za-z0-9_-]{12,}|xox[baprs]-[A-Za-z0-9-]{12,}|"
    r"ya29\.[A-Za-z0-9._-]{12,})(?![A-Za-z0-9])|"
    r"\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"client[_-]?secret|private[_-]?key|password|passwd|secret|authorization|"
    r"cookie)\s*[:=]\s*[^\s,;&}\]]{4,})"
)


class IRValidationError(ValueError):
    """Raised when an automation IR does not satisfy its public contract."""


class StepKind(str, Enum):
    """Execution technology selected for a step."""

    INTEGRATION_ACTION = "integration_action"
    CODE = "code"
    BROWSER = "browser"
    CONTROL = "control"


class Effect(str, Enum):
    """Observable external effect of a step."""

    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"


class TriggerKind(str, Enum):
    """Durable activation mechanism for an automation."""

    MANUAL = "manual"
    SCHEDULE = "schedule"
    WEBHOOK = "webhook"
    EVENT = "event"


@dataclass(frozen=True)
class AutomationTrigger:
    """Provider-neutral trigger; credentials never belong in this object."""

    kind: TriggerKind = TriggerKind.MANUAL
    config: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "kind", _enum_value(TriggerKind, self.kind, "trigger.kind"))
        if not isinstance(self.config, Mapping):
            raise IRValidationError("trigger.config must be an object")
        config = _json_value(dict(self.config), "trigger.config")
        _reject_secrets(config, "trigger.config")
        if self.kind is TriggerKind.SCHEDULE:
            interval = config.get("interval_seconds")
            if not isinstance(interval, int) or isinstance(interval, bool) or not 60 <= interval <= 31_536_000:
                raise IRValidationError("scheduled trigger requires interval_seconds between 60 and 31536000")
            if set(config) - {"interval_seconds", "timezone"}:
                raise IRValidationError("scheduled trigger contains unknown fields")
        elif self.kind is TriggerKind.EVENT:
            if set(config) != {"provider", "operation", "config"}:
                raise IRValidationError(
                    "event trigger requires provider, operation and config"
                )
            _identifier(config.get("provider"), "trigger.config.provider")
            _identifier(config.get("operation"), "trigger.config.operation")
            if not isinstance(config.get("config"), Mapping):
                raise IRValidationError("event trigger config must be an object")
        elif self.kind is TriggerKind.MANUAL and config:
            raise IRValidationError("manual trigger does not accept config")
        object.__setattr__(self, "config", _deep_freeze(config))

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "AutomationTrigger":
        if not isinstance(payload, Mapping) or set(payload) - {"kind", "config"}:
            raise IRValidationError("trigger is invalid")
        return cls(kind=payload.get("kind", TriggerKind.MANUAL.value), config=payload.get("config", {}))

    def to_dict(self) -> dict[str, Any]:
        return {"kind": self.kind.value, "config": _json_value(self.config, "trigger.config")}


def _non_empty_string(value: Any, path: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise IRValidationError(f"{path} must be a non-empty string")
    return value.strip()


def _identifier(value: Any, path: str) -> str:
    result = _non_empty_string(value, path)
    if not _IDENTIFIER_RE.fullmatch(result):
        raise IRValidationError(f"{path} contains unsupported characters")
    return result


def _enum_value(enum_type: type[Enum], value: Any, path: str) -> Enum:
    try:
        return enum_type(value)
    except (TypeError, ValueError) as exc:
        allowed = ", ".join(item.value for item in enum_type)
        raise IRValidationError(f"{path} must be one of: {allowed}") from exc


def _json_value(value: Any, path: str) -> Any:
    """Validate and detach a JSON-compatible value.

    ``allow_nan=False`` matters here: NaN and infinities are accepted by
    Python's encoder by default but are not valid portable JSON values.
    """
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False)
        return json.loads(encoded)
    except (TypeError, ValueError) as exc:
        raise IRValidationError(f"{path} must contain JSON-compatible values") from exc


class _FrozenDict(dict):
    """JSON-serializable dictionary that cannot change after certification."""

    @staticmethod
    def _immutable(*_args: Any, **_kwargs: Any) -> None:
        raise TypeError("certified automation values are immutable")

    __setitem__ = _immutable
    __delitem__ = _immutable
    __ior__ = _immutable
    clear = _immutable
    pop = _immutable
    popitem = _immutable
    setdefault = _immutable
    update = _immutable


def _deep_freeze(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _FrozenDict({str(key): _deep_freeze(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_deep_freeze(item) for item in value)
    return value


def _secret_key(value: Any) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", str(value).lower())
    return (
        normalized in {"token", "secret"}
        or normalized.endswith("secret")
        or any(part in normalized for part in _SECRET_KEY_PARTS)
    )


def _reject_secrets(value: Any, path: str) -> None:
    """Keep credentials out of the portable, persistable automation graph."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if _secret_key(key) or _SECRET_VALUE_RE.search(str(key)):
                raise IRValidationError(f"{path} must contain opaque account references, not secrets")
            _reject_secrets(item, f"{path}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            _reject_secrets(item, f"{path}[{index}]")
    elif isinstance(value, str) and _SECRET_VALUE_RE.search(value):
        raise IRValidationError(f"{path} appears to contain a credential")


def _optional_identifier(value: Any, path: str) -> str | None:
    if value is None:
        return None
    return _identifier(value, path)


def _pinned_version(value: Any, path: str) -> str:
    version = _non_empty_string(value, path)
    lowered = version.lower()
    if (
        lowered in _UNPINNED_VERSIONS
        or any(char in version for char in "*^~<>=")
        or any(char.isspace() for char in version)
        or lowered.endswith(".x")
    ):
        raise IRValidationError(f"{path} must be an exact pinned version")
    return version


@dataclass(frozen=True)
class AutomationStep:
    """One provider-neutral, strictly validated automation step.

    Kind-specific fields:

    * ``integration_action`` requires ``component_key`` and a pinned
      ``component_version``. ``account_ref`` is an opaque account identifier;
      it may be absent for a public API action.
    * ``code`` requires a source, runtime and pinned runtime version.
    * ``browser`` requires a natural-language instruction. ``session_ref`` is
      an optional opaque browser-session identifier.
    """

    step_id: str
    kind: StepKind
    effect: Effect
    provider: str
    inputs: Mapping[str, Any] = field(default_factory=dict)
    depends_on: tuple[str, ...] = ()
    component_key: str | None = None
    component_version: str | None = None
    account_ref: str | None = None
    runtime: str | None = None
    runtime_version: str | None = None
    source: str | None = None
    instruction: str | None = None
    session_ref: str | None = None
    operation: str | None = None
    condition: Mapping[str, Any] | None = None
    foreach: Mapping[str, Any] | None = None
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "step_id", _identifier(self.step_id, "step.step_id"))
        object.__setattr__(self, "kind", _enum_value(StepKind, self.kind, "step.kind"))
        object.__setattr__(self, "effect", _enum_value(Effect, self.effect, "step.effect"))
        object.__setattr__(self, "provider", _identifier(self.provider, "step.provider"))

        for field_name in ("condition", "foreach"):
            raw = getattr(self, field_name)
            if raw is not None:
                if not isinstance(raw, Mapping):
                    raise IRValidationError(f"step.{field_name} must be an object")
                detached = _json_value(dict(raw), f"step.{field_name}")
                _reject_secrets(detached, f"step.{field_name}")
                object.__setattr__(self, field_name, _deep_freeze(detached))
        if self.idempotency_key is not None:
            key = _non_empty_string(self.idempotency_key, "step.idempotency_key")
            if len(key) > 500:
                raise IRValidationError("step.idempotency_key is too long")
            object.__setattr__(self, "idempotency_key", key)

        if not isinstance(self.inputs, Mapping):
            raise IRValidationError("step.inputs must be an object")
        detached_inputs = _json_value(dict(self.inputs), "step.inputs")
        _reject_secrets(detached_inputs, "step.inputs")
        object.__setattr__(self, "inputs", _deep_freeze(detached_inputs))

        if not isinstance(self.depends_on, (list, tuple)):
            raise IRValidationError("step.depends_on must be an array")
        dependencies = tuple(
            _identifier(value, f"step.depends_on[{index}]")
            for index, value in enumerate(self.depends_on)
        )
        if len(dependencies) != len(set(dependencies)):
            raise IRValidationError("step.depends_on must not contain duplicates")
        if self.step_id in dependencies:
            raise IRValidationError("a step cannot depend on itself")
        object.__setattr__(self, "depends_on", dependencies)

        if self.kind is StepKind.INTEGRATION_ACTION:
            object.__setattr__(
                self, "component_key", _identifier(self.component_key, "step.component_key")
            )
            object.__setattr__(
                self,
                "component_version",
                _pinned_version(self.component_version, "step.component_version"),
            )
            object.__setattr__(
                self, "account_ref", _optional_identifier(self.account_ref, "step.account_ref")
            )
            self._reject_fields("integration_action", "runtime", "runtime_version", "source",
                                "instruction", "session_ref", "operation")
        elif self.kind is StepKind.CODE:
            object.__setattr__(self, "runtime", _identifier(self.runtime, "step.runtime"))
            object.__setattr__(
                self,
                "runtime_version",
                _pinned_version(self.runtime_version, "step.runtime_version"),
            )
            object.__setattr__(self, "source", _non_empty_string(self.source, "step.source"))
            self._reject_fields("code", "component_key", "component_version", "account_ref",
                                "instruction", "session_ref", "operation")
        elif self.kind is StepKind.BROWSER:
            object.__setattr__(
                self, "instruction", _non_empty_string(self.instruction, "step.instruction")
            )
            object.__setattr__(
                self, "session_ref", _optional_identifier(self.session_ref, "step.session_ref")
            )
            self._reject_fields("browser", "component_key", "component_version", "account_ref",
                                "runtime", "runtime_version", "source", "operation")
        else:
            operation = _identifier(self.operation, "step.operation")
            if operation not in {
                "data.aggregate", "data.deduplicate", "data.filter",
                "data.gmail_draft_candidates",
                "data.gmail_journal_rows", "data.paginate", "data.project_table",
                "flow.wait", "flow.subworkflow",
            }:
                raise IRValidationError("control operation is not certified")
            object.__setattr__(self, "operation", operation)
            if self.provider != "fluxo" or self.effect is not Effect.READ:
                raise IRValidationError("control steps must be credential-free Fluxo reads")
            self._reject_fields("control", "component_key", "component_version", "account_ref",
                                "runtime", "runtime_version", "source", "instruction", "session_ref")

    def _reject_fields(self, kind: str, *names: str) -> None:
        present = [name for name in names if getattr(self, name) is not None]
        if present:
            raise IRValidationError(
                f"{kind} step does not accept field(s): {', '.join(sorted(present))}"
            )

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "AutomationStep":
        """Build a step from a strict JSON-shaped mapping."""
        if not isinstance(payload, Mapping):
            raise IRValidationError("step must be an object")
        common = {"step_id", "kind", "effect", "provider", "inputs", "depends_on",
                  "condition", "foreach", "idempotency_key"}
        specific = {
            StepKind.INTEGRATION_ACTION: {
                "component_key", "component_version", "account_ref",
            },
            StepKind.CODE: {"runtime", "runtime_version", "source"},
            StepKind.BROWSER: {"instruction", "session_ref"},
            StepKind.CONTROL: {"operation"},
        }
        kind = _enum_value(StepKind, payload.get("kind"), "step.kind")
        allowed = common | specific[kind]
        unknown = set(payload) - allowed
        if unknown:
            raise IRValidationError(f"unknown step field(s): {', '.join(sorted(unknown))}")
        required = {"step_id", "kind", "effect", "provider"}
        missing = required - set(payload)
        if missing:
            raise IRValidationError(f"missing step field(s): {', '.join(sorted(missing))}")
        return cls(**dict(payload))

    def to_dict(self) -> dict[str, Any]:
        """Return a detached JSON-serializable representation."""
        payload: dict[str, Any] = {
            "step_id": self.step_id,
            "kind": self.kind.value,
            "effect": self.effect.value,
            "provider": self.provider,
            "inputs": _json_value(self.inputs, "step.inputs"),
            "depends_on": list(self.depends_on),
        }
        if self.condition is not None:
            payload["condition"] = _json_value(self.condition, "step.condition")
        if self.foreach is not None:
            payload["foreach"] = _json_value(self.foreach, "step.foreach")
        if self.idempotency_key is not None:
            payload["idempotency_key"] = self.idempotency_key
        if self.kind is StepKind.INTEGRATION_ACTION:
            payload.update({
                "component_key": self.component_key,
                "component_version": self.component_version,
            })
            if self.account_ref is not None:
                payload["account_ref"] = self.account_ref
        elif self.kind is StepKind.CODE:
            payload.update({
                "runtime": self.runtime,
                "runtime_version": self.runtime_version,
                "source": self.source,
            })
        elif self.kind is StepKind.BROWSER:
            payload["instruction"] = self.instruction
            if self.session_ref is not None:
                payload["session_ref"] = self.session_ref
        else:
            payload["operation"] = self.operation
        return payload


@dataclass(frozen=True)
class AutomationIR:
    """A reproducible automation build made of provider-neutral steps."""

    build_id: str
    steps: tuple[AutomationStep, ...]
    schema_version: str = SCHEMA_VERSION
    metadata: Mapping[str, Any] = field(default_factory=dict)
    trigger: AutomationTrigger = field(default_factory=AutomationTrigger)

    def __post_init__(self) -> None:
        object.__setattr__(self, "build_id", _identifier(self.build_id, "build_id"))
        if not isinstance(self.trigger, AutomationTrigger):
            raise IRValidationError("trigger must be an AutomationTrigger")
        if self.schema_version != SCHEMA_VERSION:
            raise IRValidationError(
                f"unsupported schema_version {self.schema_version!r}; expected {SCHEMA_VERSION!r}"
            )
        if not isinstance(self.steps, (list, tuple)) or not self.steps:
            raise IRValidationError("steps must be a non-empty array")
        steps = tuple(self.steps)
        if not all(isinstance(step, AutomationStep) for step in steps):
            raise IRValidationError("steps must contain AutomationStep values")
        ids = [step.step_id for step in steps]
        if len(ids) != len(set(ids)):
            raise IRValidationError("step_id values must be unique within a build")
        known = set(ids)
        for step in steps:
            missing = set(step.depends_on) - known
            if missing:
                raise IRValidationError(
                    f"step {step.step_id!r} has unknown dependencies: {', '.join(sorted(missing))}"
                )
        self._validate_acyclic(steps)
        object.__setattr__(self, "steps", steps)
        if not isinstance(self.metadata, Mapping):
            raise IRValidationError("metadata must be an object")
        detached_metadata = _json_value(dict(self.metadata), "metadata")
        _reject_secrets(detached_metadata, "metadata")
        object.__setattr__(self, "metadata", _deep_freeze(detached_metadata))

    @staticmethod
    def _validate_acyclic(steps: tuple[AutomationStep, ...]) -> None:
        dependencies = {step.step_id: set(step.depends_on) for step in steps}
        remaining = set(dependencies)
        resolved: set[str] = set()
        while remaining:
            ready = {step_id for step_id in remaining if dependencies[step_id] <= resolved}
            if not ready:
                raise IRValidationError("step dependencies must form an acyclic graph")
            resolved.update(ready)
            remaining -= ready

    @classmethod
    def from_dict(cls, payload: Mapping[str, Any]) -> "AutomationIR":
        """Parse and strictly validate a JSON-shaped automation payload."""
        if not isinstance(payload, Mapping):
            raise IRValidationError("automation IR must be an object")
        allowed = {"schema_version", "build_id", "steps", "metadata", "trigger"}
        unknown = set(payload) - allowed
        if unknown:
            raise IRValidationError(f"unknown automation field(s): {', '.join(sorted(unknown))}")
        missing = {"schema_version", "build_id", "steps"} - set(payload)
        if missing:
            raise IRValidationError(f"missing automation field(s): {', '.join(sorted(missing))}")
        raw_steps = payload["steps"]
        if not isinstance(raw_steps, list):
            raise IRValidationError("steps must be an array")
        return cls(
            schema_version=payload["schema_version"],
            build_id=payload["build_id"],
            steps=tuple(AutomationStep.from_dict(step) for step in raw_steps),
            metadata=payload.get("metadata", {}),
            trigger=AutomationTrigger.from_dict(payload.get("trigger", {"kind": "manual"})),
        )

    @classmethod
    def from_json(cls, encoded: str) -> "AutomationIR":
        """Parse a JSON document into a validated IR."""
        try:
            payload = json.loads(encoded)
        except (TypeError, json.JSONDecodeError) as exc:
            raise IRValidationError("automation IR is not valid JSON") from exc
        return cls.from_dict(payload)

    def to_dict(self) -> dict[str, Any]:
        """Return a detached JSON-serializable representation."""
        payload = {
            "schema_version": self.schema_version,
            "build_id": self.build_id,
            "steps": [step.to_dict() for step in self.steps],
            "metadata": _json_value(self.metadata, "metadata"),
        }
        # Keep v1 JSON byte-shape compatible for existing manual builds while
        # serializing every non-default durable trigger explicitly.
        if self.trigger.kind is not TriggerKind.MANUAL or self.trigger.config:
            payload["trigger"] = self.trigger.to_dict()
        return payload

    def to_json(self, *, indent: int | None = None) -> str:
        """Serialize the validated IR deterministically."""
        return json.dumps(
            self.to_dict(), ensure_ascii=False, allow_nan=False, sort_keys=True, indent=indent
        )


def parse_automation_ir(payload: Mapping[str, Any] | str) -> AutomationIR:
    """Parse a mapping or JSON string into a validated :class:`AutomationIR`."""
    if isinstance(payload, str):
        return AutomationIR.from_json(payload)
    return AutomationIR.from_dict(payload)
