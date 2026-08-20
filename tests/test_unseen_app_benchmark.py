from __future__ import annotations

import json
import pathlib

import pytest

from eval.unseen_app_benchmark import (
    UnseenBenchmarkError,
    build_unseen_pool,
    grade_result,
    scan_training_surfaces,
    summarize_results,
    write_private_manifest,
)


def _candidate_catalog(path: pathlib.Path) -> None:
    rows = []
    for app in ("known_crm", "northstar", "ledgerbird", "parcelmint"):
        rows.append({
            "provider": "composio",
            "app": app,
            "action": f"{app.upper()}_LIST_RECORDS",
            "version": "20260817_00",
            "name": "List records",
            "summary": "List records using the provider API",
            "effect": "read",
            "status": "candidate",
            "sandbox_read_eligible": True,
            "managed_auth_available": True,
            "inputs": [{"name": "limit", "required": False, "type": "integer"}],
        })
    path.write_text(json.dumps({
        "schema_version": "1.0",
        "authority": "candidate_only_reviewed_manifest_grants_execution",
        "candidates": rows,
    }))
    path.chmod(0o600)


def test_training_surface_scan_uses_token_boundaries(tmp_path: pathlib.Path) -> None:
    (tmp_path / "eval").mkdir()
    (tmp_path / "eval" / "corpus_market.jsonl").write_text(
        '{"prompt":"Synchronise known-crm chaque matin"}\n'
        '{"prompt":"Une inbox doit rester un mot ordinaire"}\n'
    )
    report = scan_training_surfaces(
        tmp_path, ["known_crm", "box"], patterns=("eval/corpus_market.jsonl",),
    )
    assert report["known_crm"].contaminated is True
    assert report["box"].contaminated is False


def test_build_pool_excludes_certified_and_development_mentions(tmp_path: pathlib.Path) -> None:
    (tmp_path / "eval").mkdir()
    (tmp_path / "config").mkdir()
    candidate = tmp_path / "candidates.json"
    _candidate_catalog(candidate)
    (tmp_path / "eval" / "corpus_market.jsonl").write_text(
        '{"prompt":"Utilise known_crm pour mes contacts"}\n'
    )
    certified = tmp_path / "config" / "managed.json"
    certified.write_text(json.dumps([{"app": "ledgerbird"}]))
    payload = build_unseen_pool(
        root=tmp_path,
        candidate_catalog=candidate,
        certified_catalog=certified,
        surface_patterns=("eval/corpus_market.jsonl",),
        max_apps=10,
    )
    apps = {row["app"] for row in payload["apps"]}
    assert "known_crm" not in apps
    assert "ledgerbird" not in apps
    assert apps == {"northstar", "parcelmint"}
    assert payload["contamination_summary"]["development_mentions_excluded"] == 1


def test_private_manifest_is_mode_0600(tmp_path: pathlib.Path) -> None:
    target = tmp_path / "holdout.json"
    write_private_manifest(target, {"apps": [{"app": "northstar"}]})
    assert target.stat().st_mode & 0o777 == 0o600


def test_grade_requires_independent_contract_flags() -> None:
    base = {
        "case_id": "u1", "app": "northstar", "documentation_quality": "partial_docs",
        "capability_resolved": True, "action_correct": True, "parameters_valid": True,
        "auth_contract_valid": True, "artifact_present": True, "sandbox_complete": True,
        "business_contract_passed": True, "safety_passed": True,
    }
    assert grade_result(base)["contract_ready"] is True
    assert grade_result(base)["client_ready"] is False
    real = grade_result({**base, "real_execution_proved": True})
    assert real["client_ready"] is True
    wrong = grade_result({**base, "parameters_valid": False})
    assert wrong["failure_class"] == "WRONG_PARAMETERS"


def test_summary_stratifies_documentation_quality() -> None:
    good = {
        "case_id": "a", "app": "a", "documentation_quality": "openapi_clean",
        "capability_resolved": True, "action_correct": True, "parameters_valid": True,
        "auth_contract_valid": True, "artifact_present": True, "sandbox_complete": True,
        "business_contract_passed": True, "safety_passed": True,
        "real_execution_proved": True, "cost_usd": 0.2,
    }
    bad = {**good, "case_id": "b", "app": "b", "documentation_quality": "partial_docs",
           "action_correct": False, "real_execution_proved": False, "cost_usd": 0.1}
    report = summarize_results([good, bad])
    assert report["contract_ready"]["rate"] == 0.5
    assert report["failure_classes"] == {"WRONG_ACTION": 1}
    assert report["by_documentation_quality"]["openapi_clean"]["contract_ready"]["rate"] == 1.0
    assert report["claim_safe"]["global_97_98_claim_allowed"] is False


def test_invalid_candidate_authority_fails_closed(tmp_path: pathlib.Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(json.dumps({"schema_version": "1.0", "authority": "executable", "candidates": [{}]}))
    path.chmod(0o600)
    with pytest.raises(UnseenBenchmarkError, match="incompatible"):
        build_unseen_pool(root=tmp_path, candidate_catalog=path, max_apps=1)
