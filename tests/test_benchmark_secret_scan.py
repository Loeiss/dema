from __future__ import annotations

import json

from eval.benchmark_secret_scan import scan_files


def test_secret_scan_reports_counts_without_echoing_secret(tmp_path) -> None:
    # Keep the fixture assembled at runtime so repository scanners do not see a
    # token-shaped literal in otherwise safe test source.
    secret = "sk-or-v1-" + "thismustneverberepeated123456"
    path = tmp_path / "results.jsonl"
    path.write_text(json.dumps({"token": secret}) + "\n")
    report = scan_files([path])
    serialized = json.dumps(report)
    assert report["clean"] is False
    assert report["finding_counts"] == {"openrouter_key": 1}
    assert secret not in serialized


def test_secret_scan_accepts_normal_benchmark_rows(tmp_path) -> None:
    path = tmp_path / "results.jsonl"
    path.write_text(json.dumps({
        "case_id": "h1", "status": "ready", "provider_usd_estimate": 0.12,
    }) + "\n")
    report = scan_files([path])
    assert report["clean"] is True
    assert report["finding_counts"] == {}
