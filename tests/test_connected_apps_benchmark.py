from __future__ import annotations

from eval.connected_apps_benchmark import CORPUS, _validate, run


def test_corpus_is_stratified_and_separate_from_holdout() -> None:
    _validate(CORPUS)
    assert len(CORPUS) == 30
    assert {case.difficulty for case in CORPUS} == {"easy", "medium", "hard"}
    assert all(case.runtime_case().stratum.startswith("connected_apps_") for case in CORPUS)


def test_run_reports_only_safe_aggregate_metadata(monkeypatch) -> None:
    class _Server:
        pass

    monkeypatch.setitem(__import__("sys").modules, "server", _Server())

    def fake_evaluate(_server, _workspace, case):
        return {
            "case_id": case.case_id,
            "stratum": case.stratum,
            "status": "passed",
            "automatic_reads_attempted": 1,
            "automatic_reads_certified": 1,
            "reads_succeeded": 1,
            "writes_captured": 0,
            "private_output": "must not be introduced by runner",
        }

    report = run("workspace-test", evaluator=fake_evaluate)
    assert report["evaluation_role"] == "authored_connected_apps_development"
    assert report["eligible_as_holdout"] is False
    assert report["summary"]["cases"] == 30
    assert report["summary"]["passed"] == 30
    assert report["summary"]["by_difficulty"]["hard"]["cases"] == 10
    assert set(report["results"][0]) >= {"case_id", "difficulty", "family", "apps"}
    assert "private_output" not in report["results"][0]
