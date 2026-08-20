from __future__ import annotations

import hashlib

from eval.action_candidate_planner import CandidateAction
from eval.universal_action_support import (
    coverage_report, generated_effect_proof, support_state, upgrade_effect_taxonomy,
)


def _candidate(effect: str, *, managed: bool = False) -> CandidateAction:
    return CandidateAction(
        provider="composio", app="video_tool", action="VIDEO_TOOL_DELETE_VIDEO",
        version="v1", name="Delete video", effect=effect,
        status="candidate", sandbox_read_eligible=effect == "read",
        managed_auth_available=managed, required_inputs=("video_id",),
        schema_hash=hashlib.sha256(effect.encode()).hexdigest(),
    )


def test_support_states_keep_sandbox_connection_and_activation_independent() -> None:
    state = support_state(_candidate("write"))
    assert state["sandbox_certification"] == "ready"
    assert state["credential_connection"] == "customer_auth_configuration_required"
    assert state["production_activation"] == "exact_proof_and_tenant_connection_required"


def test_unknown_effect_is_the_only_known_schema_classification_blocker() -> None:
    report = coverage_report((_candidate("read", managed=True), _candidate("unknown")))
    assert report["total_actions"] == 2
    assert report["sandbox_ready"] == 1
    assert report["effect_classification_required"] == 1
    assert report["policy"]["sandbox_requires_customer_key"] is False


def test_generated_destructive_sandbox_never_grants_execution() -> None:
    candidate = _candidate("destructive")
    proof = generated_effect_proof(candidate, {
        "inputs": [{"name": "video_id", "type": "string", "required": True}],
    })
    assert proof["proof_environment"] == "synthetic"
    assert proof["target_ownership_verified"] is True
    assert proof["cleanup_verified"] is True
    assert proof["replay_verified"] is True
    assert proof["provider_semantics_verified"] is False
    assert proof["execution_authority"] is False


def test_taxonomy_upgrade_only_changes_conservatively_recognized_unknowns() -> None:
    payload = {"candidates": [{
        "action": "APIPIE_AI_TRANSCRIBE_AUDIO", "effect": "unknown",
        "inputs": [{"name": "url", "type": "string", "required": True}],
        "status": "quarantined_unknown", "sandbox_read_eligible": False,
    }, {
        "action": "MYSTERY_DO_THING", "effect": "unknown", "inputs": [],
        "status": "quarantined_unknown", "sandbox_read_eligible": False,
    }]}
    upgraded, changes = upgrade_effect_taxonomy(payload)
    assert changes == {"unknown_to_read": 1}
    assert upgraded["candidates"][0]["effect"] == "read"
    assert upgraded["candidates"][0]["sandbox_read_eligible"] is True
    assert upgraded["candidates"][1]["effect"] == "unknown"
