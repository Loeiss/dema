from __future__ import annotations

from eval.reliability_program import apply_empirical_evidence, implementation_manifest


def test_program_manifest_separates_code_complete_from_empirical_validation() -> None:
    import pathlib
    root = pathlib.Path(__file__).parent.parent
    manifest = implementation_manifest(root)
    assert manifest["implementation_complete"] is True
    assert manifest["empirical_validation_complete"] is False
    assert manifest["production_authority_changed"] is False
    assert manifest["global_97_98_claim_allowed"] is False
    assert all(phase["implementation_complete"] for phase in manifest["phases"])
    assert all(phase["empirical_gate_passed"] is False for phase in manifest["phases"])


def test_internal_evidence_can_never_enable_global_claim() -> None:
    import pathlib
    root = pathlib.Path(__file__).parent.parent
    manifest = implementation_manifest(root)
    evidence = {
        phase["id"]: {"passed": True, "evidence_ref": "local-report", "reviewed_by": "Codex"}
        for phase in manifest["phases"]
    }
    updated = apply_empirical_evidence(manifest, evidence)
    assert updated["empirical_validation_complete"] is True
    assert updated["global_97_98_claim_allowed"] is False
