"""Fail-closed runtime selection for provider-neutral automation steps.

The selector answers one question only: *which certified runtime may own this
step?*  It does not execute the step and it does not infer permissions from a
model-generated label.  Runtime adapters remain responsible for account
ownership, credential isolation, side-effect capture and final execution gates.

Selection order is deliberately conservative:

1. configured and certified runtimes only;
2. exact kind / effect / service / action-contract compatibility;
3. highest measured reliability;
4. lowest estimated cost, then latency;
5. n8n as the stable tie-breaker.

Pipedream actions require an exact ``component@version`` certificate.  Code and
browser steps require an explicitly configured, certified profile; the default
profiles leave both unavailable until their isolated runners exist.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
import math
import re
from typing import Any, Iterable, Mapping, Sequence

try:  # Package import in the application; flat import in legacy eval scripts.
    from .automation_ir import AutomationStep, Effect, StepKind
except ImportError:  # pragma: no cover - exercised by repository flat imports
    from automation_ir import AutomationStep, Effect, StepKind


_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$")
_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,180}$")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?$")
_UNPINNED = {"latest", "current", "stable", "next", "main", "master", "head"}


class RuntimeSelectionError(ValueError):
    """Raised when a runtime request or profile has an unsafe shape."""


class Runtime(str, Enum):
    """Execution runtimes currently understood by Fluxo."""

    N8N = "n8n"
    PIPEDREAM = "pipedream"
    COMPOSIO = "composio"
    OOMOL = "oomol"
    ISOLATED_CODE = "isolated_code"
    BROWSER = "browser"


class TaskKind(str, Enum):
    """Provider-neutral workload shape for one routed step."""

    WORKFLOW = "workflow"
    INTEGRATION_ACTION = "integration_action"
    CODE = "code"
    BROWSER = "browser"
    CONTROL = "control"


class SelectionMode(str, Enum):
    """Planning may defer effect proof; execution may not."""

    PLANNING = "planning"
    EXECUTION = "execution"


def _identifier(value: Any, path: str) -> str:
    text = str(value or "").strip()
    if not _IDENTIFIER_RE.fullmatch(text):
        raise RuntimeSelectionError(f"{path} invalide")
    return text


def _service_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(value or "").lower())


def _action_contract(component_key: Any, component_version: Any) -> tuple[str, str]:
    key = str(component_key or "").strip()
    version = str(component_version or "").strip()
    if not _COMPONENT_RE.fullmatch(key):
        raise RuntimeSelectionError("component_key invalide")
    if version.lower() in _UNPINNED or not _VERSION_RE.fullmatch(version):
        raise RuntimeSelectionError("component_version doit être une version exacte")
    return key, version


@dataclass(frozen=True)
class RuntimeRequest:
    """One step's minimum routing contract, without credentials or source code."""

    step_id: str
    kind: TaskKind
    effect: Effect | None = None
    service: str | None = None
    component_key: str | None = None
    component_version: str | None = None
    required_runtime: Runtime | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "step_id", _identifier(self.step_id, "step_id"))
        try:
            object.__setattr__(self, "kind", TaskKind(self.kind))
        except (TypeError, ValueError) as exc:
            raise RuntimeSelectionError("kind invalide") from exc
        if self.effect is not None:
            try:
                object.__setattr__(self, "effect", Effect(self.effect))
            except (TypeError, ValueError) as exc:
                raise RuntimeSelectionError("effect invalide") from exc
        if self.required_runtime is not None:
            try:
                object.__setattr__(self, "required_runtime", Runtime(self.required_runtime))
            except (TypeError, ValueError) as exc:
                raise RuntimeSelectionError("required_runtime invalide") from exc
        if self.service is not None:
            service = str(self.service).strip()
            if not service or len(service) > 120:
                raise RuntimeSelectionError("service invalide")
            object.__setattr__(self, "service", service)
        supplied = (self.component_key is not None, self.component_version is not None)
        if any(supplied) and not all(supplied):
            raise RuntimeSelectionError(
                "component_key et component_version doivent être fournis ensemble"
            )
        if all(supplied):
            key, version = _action_contract(self.component_key, self.component_version)
            object.__setattr__(self, "component_key", key)
            object.__setattr__(self, "component_version", version)
        if self.kind is not TaskKind.INTEGRATION_ACTION and any(supplied):
            raise RuntimeSelectionError(
                "un contrat de composant ne convient qu'à une action d'intégration"
            )

    @property
    def action_contract(self) -> tuple[str, str] | None:
        """Return the exact action certificate requested by this step."""
        if self.component_key is None or self.component_version is None:
            return None
        return self.component_key, self.component_version


@dataclass(frozen=True)
class RuntimeProfile:
    """Server-owned capability and quality evidence for one runtime adapter."""

    runtime: Runtime
    configured: bool
    certified: bool
    supported_kinds: frozenset[TaskKind]
    supported_effects: frozenset[Effect]
    reliability: float
    estimated_cost: float
    estimated_latency_ms: float
    services: frozenset[str] | None = None
    action_contracts: frozenset[tuple[str, str]] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "runtime", Runtime(self.runtime))
            object.__setattr__(
                self,
                "supported_kinds",
                frozenset(TaskKind(value) for value in self.supported_kinds),
            )
            object.__setattr__(
                self,
                "supported_effects",
                frozenset(Effect(value) for value in self.supported_effects),
            )
        except (TypeError, ValueError) as exc:
            raise RuntimeSelectionError("profil runtime invalide") from exc
        for name, value in (
            ("reliability", self.reliability),
            ("estimated_cost", self.estimated_cost),
            ("estimated_latency_ms", self.estimated_latency_ms),
        ):
            if not isinstance(value, (int, float)) or not math.isfinite(float(value)):
                raise RuntimeSelectionError(f"{name} invalide")
        if not 0.0 <= float(self.reliability) <= 1.0:
            raise RuntimeSelectionError("reliability doit être comprise entre 0 et 1")
        if float(self.estimated_cost) < 0 or float(self.estimated_latency_ms) < 0:
            raise RuntimeSelectionError("coût et latence doivent être positifs")
        object.__setattr__(self, "reliability", float(self.reliability))
        object.__setattr__(self, "estimated_cost", float(self.estimated_cost))
        object.__setattr__(self, "estimated_latency_ms", float(self.estimated_latency_ms))

        if self.services is not None:
            normalized = frozenset(_service_key(service) for service in self.services)
            if "" in normalized:
                raise RuntimeSelectionError("services contient une valeur invalide")
            object.__setattr__(self, "services", normalized)
        contracts = frozenset(_action_contract(*contract) for contract in self.action_contracts)
        object.__setattr__(self, "action_contracts", contracts)


@dataclass(frozen=True)
class RuntimeDecision:
    """Public, secret-free routing decision for one step."""

    step_id: str
    selected: Runtime | None
    executable: bool
    reason: str
    rejected: Mapping[str, str]

    def to_dict(self) -> dict[str, Any]:
        """Return the stable shape persisted in the build status."""
        return {
            "step_id": self.step_id,
            "selected": self.selected.value if self.selected is not None else None,
            "executable": self.executable,
            "reason": self.reason,
            "rejected": dict(self.rejected),
        }


class RuntimeSelector:
    """Select a certified runtime independently for every automation step."""

    _TIE_ORDER = {
        Runtime.N8N: 0,
        Runtime.PIPEDREAM: 1,
        Runtime.COMPOSIO: 2,
        Runtime.OOMOL: 3,
        Runtime.ISOLATED_CODE: 4,
        Runtime.BROWSER: 5,
    }

    def __init__(self, profiles: Sequence[RuntimeProfile]):
        unique: dict[Runtime, RuntimeProfile] = {}
        for profile in profiles:
            if profile.runtime in unique:
                raise RuntimeSelectionError(f"profil dupliqué pour {profile.runtime.value}")
            unique[profile.runtime] = profile
        self._profiles = unique

    @staticmethod
    def _rejection(
        request: RuntimeRequest,
        profile: RuntimeProfile,
        mode: SelectionMode,
    ) -> str | None:
        if not profile.configured:
            return "not_configured"
        if not profile.certified:
            return "not_certified"
        if request.required_runtime is not None and profile.runtime is not request.required_runtime:
            return "compiled_for_other_runtime"
        if request.kind not in profile.supported_kinds:
            return "unsupported_kind"
        if request.effect is None:
            # Only the n8n compiler is allowed to receive an unclassified
            # planning step. No provider execution is authorized by this path.
            if mode is SelectionMode.EXECUTION or profile.runtime is not Runtime.N8N:
                return "effect_unclassified"
        elif request.effect not in profile.supported_effects:
            return "unsupported_effect"
        if request.service and profile.services is not None:
            if _service_key(request.service) not in profile.services:
                return "service_not_certified"
        if profile.runtime in {Runtime.PIPEDREAM, Runtime.COMPOSIO, Runtime.OOMOL}:
            if request.action_contract is None:
                return "exact_action_required"
            if request.action_contract not in profile.action_contracts:
                return "action_not_certified"
        return None

    def select(
        self,
        request: RuntimeRequest,
        *,
        mode: SelectionMode = SelectionMode.EXECUTION,
    ) -> RuntimeDecision:
        """Choose one eligible runtime; return a blocked decision if none exists."""
        try:
            selection_mode = SelectionMode(mode)
        except (TypeError, ValueError) as exc:
            raise RuntimeSelectionError("mode invalide") from exc

        eligible: list[RuntimeProfile] = []
        rejected: dict[str, str] = {}
        for runtime in Runtime:
            profile = self._profiles.get(runtime)
            if profile is None:
                rejected[runtime.value] = "profile_missing"
                continue
            reason = self._rejection(request, profile, selection_mode)
            if reason is not None:
                rejected[runtime.value] = reason
            else:
                eligible.append(profile)

        if not eligible:
            return RuntimeDecision(
                step_id=request.step_id,
                selected=None,
                executable=False,
                reason="no_certified_runtime",
                rejected=rejected,
            )
        selected = min(
            eligible,
            key=lambda profile: (
                -profile.reliability,
                profile.estimated_cost,
                profile.estimated_latency_ms,
                self._TIE_ORDER[profile.runtime],
            ),
        )
        executable = selection_mode is SelectionMode.EXECUTION and request.effect is not None
        return RuntimeDecision(
            step_id=request.step_id,
            selected=selected.runtime,
            executable=executable,
            reason="selected" if executable else "planning_target_only",
            rejected=rejected,
        )

    def select_many(
        self,
        requests: Iterable[RuntimeRequest],
        *,
        mode: SelectionMode = SelectionMode.EXECUTION,
    ) -> tuple[RuntimeDecision, ...]:
        """Route a graph step by step without a workflow-level average."""
        return tuple(self.select(request, mode=mode) for request in requests)


def parse_action_contracts(value: Any) -> frozenset[tuple[str, str]]:
    """Parse an exact comma-separated allow-list, failing closed on any error."""
    contracts: set[tuple[str, str]] = set()
    for raw in str(value or "").split(","):
        item = raw.strip()
        if not item:
            continue
        if "@" not in item:
            raise RuntimeSelectionError("contrat d'action non versionné")
        contracts.add(_action_contract(*item.rsplit("@", 1)))
    return frozenset(contracts)


def default_runtime_profiles(
    *,
    n8n_ready: bool,
    pipedream_ready: bool,
    pipedream_read_actions: Iterable[tuple[str, str]] = (),
    reliability: Mapping[Runtime | str, float] | None = None,
    composio_ready: bool = False,
    oomol_ready: bool = False,
    composio_actions: Iterable[tuple[str, str]] = (),
    oomol_actions: Iterable[tuple[str, str]] = (),
    isolated_code_ready: bool = False,
    isolated_code_certified: bool = False,
) -> tuple[RuntimeProfile, ...]:
    """Build conservative production profiles for the current adapters.

    Browser remains disabled by construction. Isolated code becomes eligible
    only when the remote backend is configured *and* its exact image has a valid
    acceptance certificate; callers cannot infer either flag from generated IR.
    """
    measured = {Runtime(key): float(value) for key, value in (reliability or {}).items()}
    contracts = frozenset(_action_contract(*contract) for contract in pipedream_read_actions)
    composio_contracts = frozenset(_action_contract(*contract) for contract in composio_actions)
    oomol_contracts = frozenset(_action_contract(*contract) for contract in oomol_actions)
    return (
        RuntimeProfile(
            runtime=Runtime.N8N,
            configured=bool(n8n_ready),
            certified=bool(n8n_ready),
            supported_kinds=frozenset({TaskKind.WORKFLOW, TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ, Effect.WRITE}),
            reliability=measured.get(Runtime.N8N, 0.97),
            estimated_cost=1.0,
            estimated_latency_ms=1000.0,
            services=None,
        ),
        RuntimeProfile(
            runtime=Runtime.PIPEDREAM,
            configured=bool(pipedream_ready),
            certified=bool(pipedream_ready and contracts),
            supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ}),
            reliability=measured.get(Runtime.PIPEDREAM, 0.0),
            estimated_cost=0.8,
            estimated_latency_ms=800.0,
            services=None,
            action_contracts=contracts,
        ),
        RuntimeProfile(
            runtime=Runtime.COMPOSIO, configured=bool(composio_ready),
            certified=bool(composio_ready and composio_contracts),
            supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ, Effect.WRITE}),
            reliability=measured.get(Runtime.COMPOSIO, 0.0), estimated_cost=0.8,
            estimated_latency_ms=800.0, services=None,
            action_contracts=composio_contracts,
        ),
        RuntimeProfile(
            runtime=Runtime.OOMOL, configured=bool(oomol_ready),
            certified=bool(oomol_ready and oomol_contracts),
            supported_kinds=frozenset({TaskKind.INTEGRATION_ACTION}),
            supported_effects=frozenset({Effect.READ, Effect.WRITE}),
            reliability=measured.get(Runtime.OOMOL, 0.0), estimated_cost=0.8,
            estimated_latency_ms=800.0, services=None,
            action_contracts=oomol_contracts,
        ),
        RuntimeProfile(
            runtime=Runtime.ISOLATED_CODE,
            configured=bool(isolated_code_ready),
            certified=bool(isolated_code_ready and isolated_code_certified),
            supported_kinds=frozenset({TaskKind.CODE}),
            supported_effects=frozenset({Effect.READ}),
            reliability=0.0,
            estimated_cost=0.0,
            estimated_latency_ms=0.0,
        ),
        RuntimeProfile(
            runtime=Runtime.BROWSER,
            configured=False,
            certified=False,
            supported_kinds=frozenset({TaskKind.BROWSER}),
            supported_effects=frozenset({Effect.READ}),
            reliability=0.0,
            estimated_cost=0.0,
            estimated_latency_ms=0.0,
        ),
    )


_CHANNEL_SERVICES = {
    "email": "Gmail",
    "sheets": "Google Sheets",
    "slack": "Slack",
    "telegram": "Telegram",
    "drive": "Google Drive",
    "calendar": "Google Calendar",
    "notion": "Notion",
}


def requests_from_checklist(checklist: Mapping[str, Any]) -> tuple[RuntimeRequest, ...]:
    """Create conservative planning steps from the verified client checklist.

    The checklist does not identify operations or effects. These requests are
    therefore planning-only and never executable. Exact action requests will
    later come from the neutral IR compiler, not from this lossy extraction.
    """
    services: list[str] = []
    seen: set[str] = set()
    for value in checklist.get("services_nommes") or []:
        service = str(value or "").strip()
        key = _service_key(service)
        if service and key and key not in seen:
            services.append(service[:120])
            seen.add(key)
    for channel in checklist.get("canaux_sortie") or []:
        service = _CHANNEL_SERVICES.get(str(channel).strip().lower())
        key = _service_key(service)
        if service and key not in seen:
            services.append(service)
            seen.add(key)

    if not services:
        return (RuntimeRequest(step_id="workflow", kind=TaskKind.WORKFLOW),)
    return tuple(
        RuntimeRequest(
            step_id=f"integration-{index}",
            kind=TaskKind.INTEGRATION_ACTION,
            service=service,
        )
        for index, service in enumerate(services, start=1)
    )


def request_from_ir_step(step: AutomationStep) -> RuntimeRequest:
    """Translate a compiled IR step into a runtime-verification request.

    Runtime choice happens on the logical request before provider compilation.
    Once an adapter-specific component/account reference exists, this boundary
    locks the runtime instead of pretending the compiled component is portable.
    """
    if not isinstance(step, AutomationStep):
        raise RuntimeSelectionError("step IR invalide")
    kind = {
        StepKind.INTEGRATION_ACTION: TaskKind.INTEGRATION_ACTION,
        StepKind.CODE: TaskKind.CODE,
        StepKind.BROWSER: TaskKind.BROWSER,
    }[step.kind]
    if step.kind is StepKind.INTEGRATION_ACTION:
        provider_runtime = {
            "n8n": Runtime.N8N,
            "pipedream": Runtime.PIPEDREAM,
            "composio": Runtime.COMPOSIO,
            "oomol": Runtime.OOMOL,
        }.get(step.provider.lower())
        if provider_runtime is None:
            raise RuntimeSelectionError("provider d'intégration non supporté")
    elif step.kind is StepKind.CODE:
        provider_runtime = Runtime.ISOLATED_CODE
    else:
        provider_runtime = Runtime.BROWSER
    return RuntimeRequest(
        step_id=step.step_id,
        kind=kind,
        effect=step.effect,
        component_key=step.component_key,
        component_version=step.component_version,
        required_runtime=provider_runtime,
    )


def planning_payload(
    checklist: Mapping[str, Any],
    profiles: Sequence[RuntimeProfile],
) -> dict[str, Any]:
    """Return the build-status payload for the pre-generation routing gate."""
    requests = requests_from_checklist(checklist)
    decisions = RuntimeSelector(profiles).select_many(
        requests,
        mode=SelectionMode.PLANNING,
    )
    return {
        "version": "1",
        "mode": SelectionMode.PLANNING.value,
        "executable": False,
        "decisions": [decision.to_dict() for decision in decisions],
        "blocked_steps": [
            decision.step_id for decision in decisions if decision.selected is None
        ],
    }
