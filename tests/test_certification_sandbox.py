from __future__ import annotations

import hashlib
import json

import pytest

from eval.action_candidate_planner import CandidateAction
from eval.certification_sandbox import (
    BehavioralSandboxSession,
    BehavioralSandboxCatalog,
    CertificationSandboxRegistry,
    ProofEnvironment,
    SandboxCertificationError,
    run_sandbox_certification,
)


SCHEMA_HASH = hashlib.sha256(b"delete-record-schema").hexdigest()


def _candidate(effect: str = "destructive") -> CandidateAction:
    return CandidateAction(
        provider="composio", app="ledgerbird", action="LEDGERBIRD_DELETE_RECORD",
        version="20260820_00", name="Delete record", effect=effect,
        status="candidate", sandbox_read_eligible=False,
        managed_auth_available=True, required_inputs=("id",),
        schema_hash=SCHEMA_HASH,
    )


def _registry(*, official: bool = True, synthetic: bool = True):
    rows = []
    if synthetic:
        rows.append({
            "sandbox_id": "ledgerbird-behavioral-v1", "provider": "composio",
            "app": "ledgerbird", "environment": "synthetic", "actions": ["*"],
            "effects": ["write", "destructive"], "isolation_verified": True,
            "production_writes_blocked": True, "fixture_lifecycle": True,
        })
    if official:
        rows.append({
            "sandbox_id": "ledgerbird-provider-test-v1", "provider": "composio",
            "app": "ledgerbird", "environment": "official_sandbox",
            "actions": ["LEDGERBIRD_DELETE_RECORD"],
            "effects": ["destructive"], "isolation_verified": True,
            "production_writes_blocked": True, "fixture_lifecycle": True,
        })
    return CertificationSandboxRegistry.from_mapping({
        "schema_version": "1.0", "sandboxes": rows,
    })


def test_official_sandbox_is_preferred_over_behavioral_fallback():
    selected = _registry().select(_candidate())
    assert selected.environment is ProofEnvironment.OFFICIAL_SANDBOX
    assert selected.sandbox_id == "ledgerbird-provider-test-v1"


def test_behavioral_sandbox_is_selected_when_official_route_is_absent():
    selected = _registry(official=False).select(_candidate())
    assert selected.environment is ProofEnvironment.SYNTHETIC


def test_destructive_route_requires_fixture_lifecycle_and_production_isolation():
    with pytest.raises(SandboxCertificationError, match="isolation"):
        CertificationSandboxRegistry.from_mapping({
            "schema_version": "1.0", "sandboxes": [{
                "sandbox_id": "unsafe", "provider": "composio", "app": "ledgerbird",
                "environment": "official_sandbox", "actions": ["*"],
                "effects": ["destructive"], "isolation_verified": True,
                "production_writes_blocked": False, "fixture_lifecycle": True,
            }],
        })


def test_behavioral_destructive_proof_observes_state_replay_and_cleanup():
    registry = _registry(official=False)

    def factory(route, candidate):
        return BehavioralSandboxSession(
            route, candidate,
            spec={
                "schema_hash": SCHEMA_HASH, "operation": "delete",
                "collection": "records", "id_input": "id",
            },
            initial_state={"records": [{"id": "keep", "value": "untouched"}]},
        )

    proof = run_sandbox_certification(
        _candidate(), registry=registry, session_factory=factory,
    )
    assert proof == {
        "proof_environment": "synthetic",
        "sandbox_id": "ledgerbird-behavioral-v1",
        "schema_hash": SCHEMA_HASH,
        "target_ownership_verified": True,
        "cleanup_verified": True,
        "replay_verified": True,
        "execution_authority": False,
    }
    assert "fluxo-fixture" not in str(proof)


def test_schema_parity_is_required_before_any_sandbox_effect():
    registry = _registry(official=False)

    def factory(route, candidate):
        return BehavioralSandboxSession(
            route, candidate,
            spec={
                "schema_hash": hashlib.sha256(b"drift").hexdigest(),
                "operation": "delete", "collection": "records", "id_input": "id",
            },
            initial_state={"records": []},
        )

    with pytest.raises(SandboxCertificationError, match="schéma"):
        run_sandbox_certification(
            _candidate(), registry=registry, session_factory=factory,
        )


def test_destructive_archive_is_verified_as_a_transition_not_a_deletion():
    registry = _registry(official=False)

    def factory(route, candidate):
        return BehavioralSandboxSession(
            route, candidate,
            spec={
                "schema_hash": SCHEMA_HASH, "operation": "archive",
                "collection": "records", "id_input": "id",
            },
            initial_state={"records": [{"id": "keep", "archived": False}]},
        )

    proof = run_sandbox_certification(
        _candidate(), registry=registry, session_factory=factory,
    )
    assert proof["execution_authority"] is False
    assert proof["cleanup_verified"] is True


def test_behavioral_catalog_requires_an_exact_action_and_schema(tmp_path):
    path = tmp_path / "scenarios.json"
    path.write_text(json.dumps({
        "schema_version": "1.0", "scenarios": [{
            "sandbox_id": "ledgerbird-behavioral-v1",
            "action": "LEDGERBIRD_DELETE_RECORD", "schema_hash": SCHEMA_HASH,
            "spec": {"operation": "delete", "collection": "records", "id_input": "id"},
            "initial_state": {"records": [{"id": "keep"}]},
        }],
    }))
    path.chmod(0o600)
    catalog = BehavioralSandboxCatalog.from_file(path)
    candidate = _candidate()
    route = _registry(official=False).select(candidate)
    session = catalog.session(route, candidate)
    assert session.schema_hash(candidate) == SCHEMA_HASH
