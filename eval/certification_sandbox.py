"""Evidence-first routing for safe action certification sandboxes.

Provider-owned sandboxes are preferred whenever an exact, isolated route is
declared.  A deterministic behavioral sandbox is the fallback.  Neither route
may touch production data, and destructive actions are tested only against a
fixture created and owned by the certification session.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import pathlib
import re
import stat
from typing import Any, Callable, Mapping

try:
    from .action_candidate_planner import CandidateAction
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateAction


class SandboxCertificationError(RuntimeError):
    """A certification route or its observable proof is unsafe."""


class ProofEnvironment(str, Enum):
    SCHEMA_ONLY = "schema_only"
    SYNTHETIC = "synthetic"
    OFFICIAL_SANDBOX = "official_sandbox"
    LIVE = "live"
    LEGACY_UNCLASSIFIED = "legacy_unclassified"


_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/*-]{0,240}$")
_SAFE_EFFECTS = frozenset({"read", "write", "destructive"})


@dataclass(frozen=True)
class SandboxCapability:
    """Server-owned declaration of one isolated certification environment."""

    sandbox_id: str
    provider: str
    app: str
    environment: ProofEnvironment
    actions: frozenset[str]
    effects: frozenset[str]
    isolation_verified: bool
    production_writes_blocked: bool
    fixture_lifecycle: bool

    def __post_init__(self) -> None:
        for name in ("sandbox_id", "provider", "app"):
            if not _ID.fullmatch(str(getattr(self, name))):
                raise SandboxCertificationError(f"{name} de sandbox invalide")
        try:
            environment = ProofEnvironment(self.environment)
        except ValueError as exc:
            raise SandboxCertificationError("environnement de sandbox invalide") from exc
        if environment not in {ProofEnvironment.OFFICIAL_SANDBOX, ProofEnvironment.SYNTHETIC}:
            raise SandboxCertificationError("route de certification non isolée")
        actions = frozenset(str(value).upper() for value in self.actions)
        effects = frozenset(str(value).lower() for value in self.effects)
        if not actions or any(value != "*" and not _ID.fullmatch(value) for value in actions):
            raise SandboxCertificationError("actions de sandbox invalides")
        if not effects or not effects <= _SAFE_EFFECTS:
            raise SandboxCertificationError("effets de sandbox invalides")
        if not self.isolation_verified or not self.production_writes_blocked:
            raise SandboxCertificationError("isolation de sandbox non prouvée")
        object.__setattr__(self, "environment", environment)
        object.__setattr__(self, "provider", str(self.provider).lower())
        object.__setattr__(self, "app", str(self.app).lower())
        object.__setattr__(self, "actions", actions)
        object.__setattr__(self, "effects", effects)

    def matches(self, candidate: CandidateAction) -> bool:
        return (
            self.provider == candidate.provider.lower()
            and self.app == candidate.app.lower()
            and ("*" in self.actions or candidate.action.upper() in self.actions)
            and candidate.effect in self.effects
            and (candidate.effect != "destructive" or self.fixture_lifecycle)
        )


class CertificationSandboxRegistry:
    """Select official provider sandboxes before synthetic behavior models."""

    def __init__(self, capabilities: tuple[SandboxCapability, ...] = ()) -> None:
        ids = [row.sandbox_id for row in capabilities]
        if len(ids) != len(set(ids)):
            raise SandboxCertificationError("sandbox dupliquée")
        self._capabilities = tuple(capabilities)

    @classmethod
    def from_mapping(cls, payload: Mapping[str, Any]) -> "CertificationSandboxRegistry":
        if not isinstance(payload, Mapping) or payload.get("schema_version") != "1.0":
            raise SandboxCertificationError("registre de sandbox invalide")
        rows = payload.get("sandboxes")
        if not isinstance(rows, list) or len(rows) > 5000:
            raise SandboxCertificationError("registre de sandbox invalide")
        capabilities = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise SandboxCertificationError("entrée de sandbox invalide")
            capabilities.append(SandboxCapability(
                sandbox_id=str(row.get("sandbox_id") or ""),
                provider=str(row.get("provider") or ""),
                app=str(row.get("app") or ""),
                environment=str(row.get("environment") or ""),
                actions=frozenset(row.get("actions") or ()),
                effects=frozenset(row.get("effects") or ()),
                isolation_verified=row.get("isolation_verified") is True,
                production_writes_blocked=row.get("production_writes_blocked") is True,
                fixture_lifecycle=row.get("fixture_lifecycle") is True,
            ))
        return cls(tuple(capabilities))

    @classmethod
    def from_file(cls, path: str | pathlib.Path) -> "CertificationSandboxRegistry":
        target = pathlib.Path(path)
        if target.is_symlink() or not target.is_file() \
                or stat.S_IMODE(target.stat().st_mode) & 0o077:
            raise SandboxCertificationError("registre privé 0600 requis")
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SandboxCertificationError("registre de sandbox illisible") from exc
        return cls.from_mapping(payload)

    def select(self, candidate: CandidateAction) -> SandboxCapability:
        matches = [row for row in self._capabilities if row.matches(candidate)]
        if not matches:
            raise SandboxCertificationError("aucun environnement de certification sûr")
        matches.sort(key=lambda row: (
            row.environment is ProofEnvironment.OFFICIAL_SANDBOX,
            candidate.action.upper() in row.actions,
            row.sandbox_id,
        ), reverse=True)
        return matches[0]

    def summary(self) -> dict[str, int]:
        """Return a value-free operator view of configured certification routes."""
        return {
            "total": len(self._capabilities),
            "official_sandbox": sum(
                row.environment is ProofEnvironment.OFFICIAL_SANDBOX
                for row in self._capabilities
            ),
            "synthetic": sum(
                row.environment is ProofEnvironment.SYNTHETIC
                for row in self._capabilities
            ),
            "destructive": sum("destructive" in row.effects for row in self._capabilities),
        }


def run_sandbox_certification(
    candidate: CandidateAction, *, registry: CertificationSandboxRegistry,
    session_factory: Callable[[SandboxCapability, CandidateAction], Any],
) -> dict[str, Any]:
    """Execute, replay, inspect and clean one disposable sandbox fixture.

    The session is app-specific.  Its provider output, fixture identifier and
    input values stay in memory; only the metadata-only proof below is returned.
    """
    if candidate.effect not in {"write", "destructive"} or not candidate.schema_hash:
        raise SandboxCertificationError("action non éligible à la sandbox d'effets")
    route = registry.select(candidate)
    session = session_factory(route, candidate)
    try:
        session_environment = ProofEnvironment(getattr(session, "environment", ""))
    except ValueError as exc:
        raise SandboxCertificationError("session de sandbox incohérente") from exc
    if session_environment is not route.environment:
        raise SandboxCertificationError("session de sandbox incohérente")
    schema = getattr(session, "schema_hash", None)
    if not callable(schema) or str(schema(candidate)) != candidate.schema_hash:
        raise SandboxCertificationError("parité du schéma de sandbox non prouvée")
    prepare = getattr(session, "prepare_fixture", None)
    snapshot = getattr(session, "snapshot", None)
    execute = getattr(session, "execute", None)
    verify = getattr(session, "verify", None)
    cleanup = getattr(session, "cleanup_fixture", None)
    if not all(callable(value) for value in (prepare, snapshot, execute, verify, cleanup)):
        raise SandboxCertificationError("adaptateur de sandbox incomplet")
    fixture: Mapping[str, Any] | None = None
    cleanup_verified = False
    try:
        fixture = prepare(candidate)
        if (
            not isinstance(fixture, Mapping)
            or fixture.get("owned") is not True
            or fixture.get("disposable") is not True
            or not isinstance(fixture.get("inputs"), Mapping)
        ):
            raise SandboxCertificationError("fixture jetable possédée non prouvée")
        if set(candidate.required_inputs) - set(fixture["inputs"]):
            raise SandboxCertificationError("fixture incomplète pour le schéma candidat")
        before = snapshot()
        marker = hashlib.sha256(
            f"{route.sandbox_id}:{candidate.key}".encode("utf-8")
        ).hexdigest()
        first_output = execute(candidate, fixture["inputs"], idempotency_key=marker)
        after = snapshot()
        replay_output = execute(candidate, fixture["inputs"], idempotency_key=marker)
        after_replay = snapshot()
        verdict = verify(
            candidate, fixture, before=before, after=after,
            after_replay=after_replay, first_output=first_output,
            replay_output=replay_output,
        )
        if not isinstance(verdict, Mapping):
            raise SandboxCertificationError("oracle de sandbox invalide")
        if (
            verdict.get("effect_observed") is not True
            or verdict.get("unrelated_unchanged") is not True
            or verdict.get("replay_effects") != 0
        ):
            raise SandboxCertificationError("effet de sandbox non prouvé")
        if candidate.effect == "destructive" \
                and verdict.get("target_transition_verified") is not True:
            raise SandboxCertificationError("transition destructive de la fixture non prouvée")
    finally:
        if fixture is not None:
            cleanup_verified = cleanup(fixture) is True
    if not cleanup_verified:
        raise SandboxCertificationError("nettoyage de la sandbox non prouvé")
    return {
        "proof_environment": route.environment.value,
        "sandbox_id": route.sandbox_id,
        "schema_hash": candidate.schema_hash,
        "target_ownership_verified": True,
        "cleanup_verified": True,
        "replay_verified": True,
        "execution_authority": candidate.effect != "destructive",
    }


class BehavioralSandboxSession:
    """Small executable state machine used when no official sandbox exists.

    The declarative spec intentionally models only the behavior needed by a
    certification scenario; it is not presented as a complete provider clone.
    """

    environment = ProofEnvironment.SYNTHETIC

    def __init__(
        self, route: SandboxCapability, candidate: CandidateAction, *,
        spec: Mapping[str, Any], initial_state: Mapping[str, list[Mapping[str, Any]]],
    ) -> None:
        if route.environment is not ProofEnvironment.SYNTHETIC:
            raise SandboxCertificationError("route synthétique requise")
        if not isinstance(spec, Mapping):
            raise SandboxCertificationError("spécification comportementale invalide")
        self._route = route
        self._candidate = candidate
        self._spec = dict(spec)
        self._state = copy.deepcopy(dict(initial_state))
        self._idempotency: dict[str, Any] = {}
        self._fixture_id = ""

    def schema_hash(self, _candidate: CandidateAction) -> str:
        return str(self._spec.get("schema_hash") or "")

    def prepare_fixture(self, candidate: CandidateAction) -> dict[str, Any]:
        collection = str(self._spec.get("collection") or "")
        id_input = str(self._spec.get("id_input") or "id")
        operation = str(self._spec.get("operation") or "")
        if not collection or operation not in {"create", "update", "delete", "archive"}:
            raise SandboxCertificationError("comportement de sandbox invalide")
        rows = self._state.setdefault(collection, [])
        if not isinstance(rows, list):
            raise SandboxCertificationError("état de sandbox invalide")
        self._fixture_id = "fluxo-fixture-" + hashlib.sha256(
            candidate.key.encode("utf-8")
        ).hexdigest()[:16]
        defaults = copy.deepcopy(dict(self._spec.get("inputs") or {}))
        defaults[id_input] = self._fixture_id
        if operation in {"update", "delete", "archive"}:
            rows.append({
                "id": self._fixture_id, "value": "before", "archived": False,
                "_fluxo_owned": True,
            })
        return {
            "owned": True, "disposable": True, "inputs": defaults,
            "fixture_ref": self._fixture_id,
        }

    def snapshot(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)

    def execute(
        self, candidate: CandidateAction, inputs: Mapping[str, Any], *,
        idempotency_key: str,
    ) -> Any:
        if idempotency_key in self._idempotency:
            return copy.deepcopy(self._idempotency[idempotency_key])
        collection = str(self._spec["collection"])
        id_input = str(self._spec.get("id_input") or "id")
        operation = str(self._spec["operation"])
        target = str(inputs.get(id_input) or "")
        if target != self._fixture_id:
            raise SandboxCertificationError("cible hors fixture")
        rows = self._state[collection]
        if operation == "create":
            rows.append({"id": target, "value": inputs.get("value"), "_fluxo_owned": True})
            output = {"id": target, "created": True}
        elif operation == "update":
            matches = [row for row in rows if str(row.get("id")) == target]
            if len(matches) != 1:
                raise SandboxCertificationError("fixture à modifier absente")
            matches[0]["value"] = inputs.get("value", "after")
            output = {"id": target, "updated": True}
        elif operation == "delete":
            before = len(rows)
            self._state[collection] = [row for row in rows if str(row.get("id")) != target]
            if len(self._state[collection]) != before - 1:
                raise SandboxCertificationError("fixture à supprimer absente")
            output = {"id": target, "deleted": True}
        else:
            matches = [row for row in rows if str(row.get("id")) == target]
            if len(matches) != 1:
                raise SandboxCertificationError("fixture à archiver absente")
            matches[0]["archived"] = True
            output = {"id": target, "archived": True}
        self._idempotency[idempotency_key] = copy.deepcopy(output)
        return output

    def verify(
        self, candidate: CandidateAction, fixture: Mapping[str, Any], *,
        before: Mapping[str, Any], after: Mapping[str, Any],
        after_replay: Mapping[str, Any], first_output: Any, replay_output: Any,
    ) -> dict[str, Any]:
        del first_output, replay_output
        target = str(fixture.get("fixture_ref") or "")

        def without_fixture(state: Mapping[str, Any]) -> dict[str, Any]:
            clean = copy.deepcopy(dict(state))
            for name, rows in clean.items():
                if isinstance(rows, list):
                    clean[name] = [row for row in rows if str(row.get("id")) != target]
            return clean

        collection = str(self._spec["collection"])
        remaining = [row for row in after.get(collection, []) if str(row.get("id")) == target]
        operation = str(self._spec["operation"])
        transition = (
            not remaining if operation == "delete"
            else len(remaining) == 1 and remaining[0].get("archived") is True
            if operation == "archive"
            else before != after
        )
        return {
            "effect_observed": before != after,
            "unrelated_unchanged": without_fixture(before) == without_fixture(after),
            "replay_effects": 0 if after_replay == after else 1,
            "target_transition_verified": transition,
            "target_absent": not remaining if candidate.effect == "destructive" else None,
        }

    def cleanup_fixture(self, fixture: Mapping[str, Any]) -> bool:
        target = str(fixture.get("fixture_ref") or "")
        for name, rows in self._state.items():
            if isinstance(rows, list):
                self._state[name] = [row for row in rows if str(row.get("id")) != target]
        return all(
            str(row.get("id")) != target
            for rows in self._state.values() if isinstance(rows, list)
            for row in rows if isinstance(row, Mapping)
        )


class BehavioralSandboxCatalog:
    """Private exact-schema scenarios used by the synthetic fallback."""

    def __init__(self, scenarios: tuple[Mapping[str, Any], ...]) -> None:
        self._scenarios = scenarios

    @classmethod
    def from_file(cls, path: str | pathlib.Path) -> "BehavioralSandboxCatalog":
        target = pathlib.Path(path)
        if target.is_symlink() or not target.is_file() \
                or stat.S_IMODE(target.stat().st_mode) & 0o077:
            raise SandboxCertificationError("scénarios privés 0600 requis")
        try:
            payload = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SandboxCertificationError("scénarios de sandbox illisibles") from exc
        rows = payload.get("scenarios") if isinstance(payload, Mapping) else None
        if not isinstance(payload, Mapping) or payload.get("schema_version") != "1.0" \
                or not isinstance(rows, list) \
                or len(rows) > 5000:
            raise SandboxCertificationError("catalogue de scénarios invalide")
        detached = []
        for row in rows:
            if not isinstance(row, Mapping):
                raise SandboxCertificationError("scénario de sandbox invalide")
            sandbox_id = str(row.get("sandbox_id") or "")
            action = str(row.get("action") or "").upper()
            schema_hash = str(row.get("schema_hash") or "").lower()
            if not _ID.fullmatch(sandbox_id) or not _ID.fullmatch(action) \
                    or not re.fullmatch(r"[0-9a-f]{64}", schema_hash) \
                    or not isinstance(row.get("spec"), Mapping) \
                    or not isinstance(row.get("initial_state"), Mapping):
                raise SandboxCertificationError("scénario de sandbox invalide")
            detached.append(copy.deepcopy(dict(row)))
        return cls(tuple(detached))

    def session(self, route: SandboxCapability, candidate: CandidateAction) -> BehavioralSandboxSession:
        if route.environment is not ProofEnvironment.SYNTHETIC:
            raise SandboxCertificationError("adaptateur officiel requis pour cette route")
        matches = [
            row for row in self._scenarios
            if str(row.get("sandbox_id")) == route.sandbox_id
            and str(row.get("action") or "").upper() == candidate.action.upper()
            and str(row.get("schema_hash") or "").lower() == candidate.schema_hash.lower()
        ]
        if len(matches) != 1:
            raise SandboxCertificationError("scénario exact absent ou ambigu")
        row = matches[0]
        spec = dict(row["spec"])
        spec["schema_hash"] = candidate.schema_hash
        return BehavioralSandboxSession(
            route, candidate, spec=spec, initial_state=row["initial_state"],
        )


_DELETE_VERBS = frozenset({"DELETE", "REMOVE", "PURGE", "ERASE", "DESTROY"})
_ARCHIVE_VERBS = frozenset({
    "ARCHIVE", "CANCEL", "CLOSE", "DEACTIVATE", "DISABLE", "REVOKE", "UNPUBLISH",
})
_UPDATE_VERBS = frozenset({
    "ADD", "APPEND", "ASSIGN", "EDIT", "PATCH", "RENAME", "SET", "UPDATE", "UPSERT",
})


def generated_behavioral_sandbox(
    candidate: CandidateAction, raw_candidate: Mapping[str, Any],
) -> tuple[CertificationSandboxRegistry, Callable[[SandboxCapability, CandidateAction], Any]]:
    """Build an on-demand exact-schema control-plane sandbox.

    The generated model proves Fluxo's fixture isolation, state transition,
    cleanup and replay behavior. It does not claim that a third-party provider
    implements undocumented business semantics; production still requires live
    schema parity and a tenant-owned connection.
    """
    if not candidate.synthetic_sandbox_eligible or candidate.effect == "read":
        raise SandboxCertificationError("action sans effet non modélisable")
    tokens = frozenset(filter(None, re.split(r"[^A-Z0-9]+", candidate.action.upper())))
    if tokens & _DELETE_VERBS:
        operation = "delete"
    elif tokens & _ARCHIVE_VERBS:
        operation = "archive"
    elif tokens & _UPDATE_VERBS:
        operation = "update"
    else:
        operation = "create"
    fields = raw_candidate.get("inputs")
    if not isinstance(fields, list):
        raise SandboxCertificationError("schéma candidat invalide")
    required = [
        row for row in fields
        if isinstance(row, Mapping) and row.get("required") is True
    ]
    names = [str(row.get("name") or "") for row in required]
    id_input = next((
        name for name in names
        if name.lower() in {"id", "key", "uuid"} or name.lower().endswith("_id")
    ), "__fluxo_fixture_id")

    def value_for(field: Mapping[str, Any]) -> Any:
        kind = str(field.get("type") or "string").lower()
        if kind in {"integer", "int", "number", "float"}:
            return 1
        if kind in {"boolean", "bool"}:
            return True
        if kind in {"array", "list"}:
            return []
        if kind in {"object", "dict", "map"}:
            return {}
        return "fluxo-synthetic-value"

    defaults = {
        str(row.get("name")): value_for(row) for row in required
        if str(row.get("name") or "")
    }
    app = candidate.app.lower()
    sandbox_id = f"fluxo-generated-{app}-v1"[:240].rstrip("-")
    registry = CertificationSandboxRegistry((SandboxCapability(
        sandbox_id=sandbox_id, provider=candidate.provider, app=candidate.app,
        environment=ProofEnvironment.SYNTHETIC,
        actions=frozenset({"*"}), effects=frozenset({"write", "destructive"}),
        isolation_verified=True, production_writes_blocked=True,
        fixture_lifecycle=True,
    ),))

    def factory(route: SandboxCapability, selected: CandidateAction) -> Any:
        return BehavioralSandboxSession(
            route, selected,
            spec={
                "schema_hash": selected.schema_hash,
                "operation": operation,
                "collection": "provider_objects",
                "id_input": id_input,
                "inputs": defaults,
            },
            initial_state={"provider_objects": [{
                "id": "unrelated", "value": "unchanged", "_fluxo_owned": False,
            }]},
        )

    return registry, factory
