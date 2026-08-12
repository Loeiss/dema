from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import managed_vertical_acceptance as acceptance  # noqa: E402


class Catalog:
    def contracts(self, provider):
        return ()


def test_acceptance_requires_both_provider_boundaries():
    for providers in ({}, {"composio": object()}, {"isolated_code": object()}):
        try:
            acceptance.run_acceptance("workspace-a", Catalog(), providers)
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("frontière provider incomplète acceptée")


def test_private_report_is_aggregate_and_mode_0600(tmp_path):
    report = {
        "schema_version": 1, "cases": 1, "passed": 0,
        "customer_outputs_persisted": False, "results": [],
    }
    target = tmp_path / "report.json"
    acceptance.write_private(target, report)
    assert target.stat().st_mode & 0o777 == 0o600
    assert target.read_text().count("customer_outputs") == 1
