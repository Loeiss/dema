from __future__ import annotations

import json

import pytest

from eval.managed_dev30_campaign import _sandbox_counts, _write_private, run


def test_sandbox_counts_exposes_only_status_aggregates() -> None:
    payload = {
        "sandbox": {
            "build_id": "private-build",
            "status": "succeeded",
            "steps": [
                {"step_id": "read", "status": "succeeded", "output_type": "dict"},
                {"step_id": "write", "status": "captured", "output_type": "dict"},
                {"step_id": "failed", "status": "failed", "error_category": "quota"},
            ],
        },
        "provider_output": {"email": "customer@example.test"},
    }
    assert _sandbox_counts(payload) == {
        "steps": 3,
        "reads_succeeded": 1,
        "writes_captured": 1,
        "steps_failed": 1,
    }


def test_private_report_is_atomic_and_mode_0600(tmp_path) -> None:
    target = tmp_path / "report.json"
    _write_private(target, {"summary": {"passed": 1}})
    assert json.loads(target.read_text()) == {"summary": {"passed": 1}}
    assert target.stat().st_mode & 0o777 == 0o600


def test_run_rejects_non_dev30_before_loading_server() -> None:
    with pytest.raises(ValueError, match="dev30"):
        run("workspace-a", workflows=())
