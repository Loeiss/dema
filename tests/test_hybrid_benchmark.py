from __future__ import annotations

import pathlib
import sys


EVAL = pathlib.Path(__file__).resolve().parents[1] / "eval"
if str(EVAL) not in sys.path:
    sys.path.insert(0, str(EVAL))

from hybrid_benchmark import HybridCapabilities, benchmark_default  # noqa: E402


def test_fail_closed_report_is_never_a_holdout_or_e2e_claim():
    report = benchmark_default(HybridCapabilities(False, False, False))
    assert report["total"] == 12
    assert report["executable"] == 0
    assert report["eligible_as_holdout"] is False
    assert report["end_to_end_claim_allowed"] is False


def test_integrations_and_code_are_graded_separately_from_browser():
    report = benchmark_default(HybridCapabilities(True, True, False))
    assert report["executable"] == 10
    assert report["blocked"] == 2
    assert report["classes"]["code_strong"]["executable"] == 4
    assert report["classes"]["browser_conditional"]["blocked"] == 2


def test_browser_requires_its_own_target_certificate():
    report = benchmark_default(HybridCapabilities(True, True, True))
    assert report["executable"] == 12
    assert report["routes"]["browser"] == 2
