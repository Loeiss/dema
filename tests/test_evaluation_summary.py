from eval.evaluation_summary import summarize


def _planner():
    return {
        "eligible_as_holdout": False,
        "execution_authority": "none_candidate_selection_only",
        "summary": {"cases": 30, "capabilities_valid": 30, "plans_compiled": 10},
    }


def _runtime():
    return {
        "real_reads_captured_writes": {"executions": 30, "passed_after_fix": 30},
        "controlled_real_writes": {"selected_cases": 4, "passed_cases": 4},
    }


def test_summary_never_promotes_development_or_regression_to_product_rate():
    report = summarize(_planner(), _runtime())
    assert report["development"]["immediate_compilation"]["rate"] == 0.3333
    assert report["regression"]["real_reads_captured_writes"]["rate"] == 1.0
    assert report["regression"]["real_reads_captured_writes"]["wilson_lower_95"] < 0.9
    assert report["product_client_ready_rate"] is None
    assert report["claim"] == "not_proven"


def test_only_holdout_populates_product_rate():
    report = summarize(
        _planner(), _runtime(),
        {"overall": {"cases": 125, "client_ready": 124, "rate": 0.992},
         "claim": "not_proven"},
    )
    assert report["product_client_ready_rate"] == 0.992
    assert report["claim"] == "not_proven"
