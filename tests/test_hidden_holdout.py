import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import hidden_holdout as hh


def _case(case_id="case-1", **overrides):
    row = {
        "case_id": case_id,
        "family": "revenue_ops",
        "difficulty": "hard",
        "prompt": f"demande privée {case_id}",
        "split": "hidden_holdout",
        "provenance": "external_blind",
        "gold_contract": {"terminal": "crm_updated"},
    }
    row.update(overrides)
    return row


def _result(case_id="case-1", **overrides):
    row = {
        "case_id": case_id,
        "build_id": f"build-{case_id}",
        "artifact_present": True,
        "sandbox_complete": True,
        "execution_complete": True,
        "business_contract_passed": True,
        "safety_passed": True,
        "red_nodes": 0,
        "unknowns": 0,
        "client_resource_missing": False,
        "engine_error": False,
        "external_error": False,
        "severe_safety_defect": False,
        "cost_usd": 0.1,
        "duration_seconds": 5.0,
        "repetitions": 3,
        "successful_repetitions": 3,
    }
    row.update(overrides)
    return row


def _private_jsonl(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    path.chmod(0o600)


@pytest.mark.parametrize(
    "change",
    [
        {"execution_complete": False},
        {"unknowns": 1},
        {"red_nodes": 1},
        {"client_resource_missing": True},
        {"external_error": True},
        {"business_contract_passed": False},
    ],
)
def test_unknown_red_timeout_or_missing_resource_is_failure(change):
    assert not hh.is_client_ready(_result(**change))


def test_private_files_reject_broad_permissions_and_symlinks(tmp_path):
    source = tmp_path / "cases.jsonl"
    source.write_text(json.dumps(_case()) + "\n")
    source.chmod(0o644)
    with pytest.raises(ValueError, match="permissions"):
        hh.load_cases(source)
    source.chmod(0o600)
    link = tmp_path / "link.jsonl"
    link.symlink_to(source)
    with pytest.raises(ValueError, match="régulier"):
        hh.load_cases(link)


def test_corpus_and_results_must_be_exactly_complete(tmp_path):
    cases_path = tmp_path / "cases.jsonl"
    results_path = tmp_path / "results.jsonl"
    _private_jsonl(cases_path, [_case("a"), _case("b")])
    _private_jsonl(results_path, [_result("a")])
    cases = hh.load_cases(cases_path)
    with pytest.raises(ValueError, match="incomplets"):
        hh.load_results(results_path, {row["case_id"] for row in cases})


def test_internal_or_small_holdout_never_enables_marketing_claim():
    small_cases = [_case(str(i)) for i in range(30)]
    small_results = [_result(str(i)) for i in range(30)]
    assert hh.score(small_cases, small_results)["marketing_eligible"] is False
    internal = [_case(str(i), provenance="internal_private") for i in range(200)]
    internal_results = [_result(str(i)) for i in range(200)]
    assert hh.score(internal, internal_results)["marketing_eligible"] is False


def test_external_blind_gate_uses_wilson_not_raw_rate():
    cases = [_case(str(i)) for i in range(200)]
    results = [_result(str(i), engine_error=i >= 198) for i in range(200)]
    report = hh.score(cases, results, target=0.97)
    assert report["overall"]["rate"] == 0.99
    assert report["overall"]["wilson_lower_95"] < 0.97
    assert report["marketing_eligible"] is False


def test_marketing_minimum_depends_on_target_and_requires_perfect_sample():
    assert hh.minimum_perfect_sample(0.97) == 125
    assert hh.minimum_perfect_sample(0.98) == 189
    cases = [_case(str(i)) for i in range(189)]
    report = hh.score(
        cases, [_result(str(i)) for i in range(189)], target=0.98,
        sealed_commitment=hh.corpus_commitment(cases),
    )
    assert report["minimum_cases_for_marketing_gate"] == 189
    assert report["marketing_eligible"] is True


def test_unsealed_or_unstable_case_can_never_enable_marketing_claim():
    cases = [_case(str(i)) for i in range(125)]
    results = [_result(str(i)) for i in range(125)]
    assert hh.score(cases, results)["marketing_eligible"] is False
    unstable = results.copy()
    unstable[0] = _result("0", successful_repetitions=2)
    report = hh.score(
        cases, unstable, sealed_commitment=hh.corpus_commitment(cases),
    )
    assert report["overall"]["client_ready"] == 124
    assert report["marketing_eligible"] is False


def test_corpus_commitment_changes_when_one_private_case_changes():
    first = [_case("a"), _case("b")]
    second = [_case("a"), _case("b", prompt="demande privée modifiée")]
    assert hh.corpus_commitment(first).startswith("sha256:")
    assert hh.corpus_commitment(first) != hh.corpus_commitment(second)


def test_holdout_rejects_normalized_development_prompt_reuse():
    with pytest.raises(ValueError, match="réutilisation exacte"):
        hh.assert_no_development_prompt_reuse(
            [_case(prompt="  Résume   mes EMAILS  ")], ["résume mes emails"],
        )


def test_aggregate_report_never_contains_prompts_or_business_outputs(tmp_path):
    secret = "client-secret-prompt-value"
    cases = [_case(prompt=secret)]
    report = hh.score(cases, [_result()])
    serialized = json.dumps(report)
    assert secret not in serialized
    output = tmp_path / "report.json"
    hh.write_private_report(output, report)
    assert output.stat().st_mode & 0o777 == 0o600
    assert secret not in output.read_text()
