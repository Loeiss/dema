from __future__ import annotations

import importlib.util
import pathlib

import pytest

ROOT = pathlib.Path(__file__).parent.parent
SPEC = importlib.util.spec_from_file_location("fluxo_dev", ROOT / "tools" / "fluxo_dev.py")
fluxo_dev = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fluxo_dev)


def test_pilot_set_is_frozen_and_stratified() -> None:
    ids = fluxo_dev.PILOT_IDS
    assert len(ids) == 12
    assert len(set(ids)) == 12
    assert sum("_s" in value for value in ids) == 4
    assert sum("_m" in value for value in ids) == 4
    assert sum("_h" in value for value in ids) == 4


def test_paid_pilot_budget_is_hard_limited_at_operator_layer(monkeypatch) -> None:
    with pytest.raises(fluxo_dev.DevError, match="<=5"):
        fluxo_dev.run_pilot(budget=5.01)


def test_doctor_never_returns_secret_values(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(fluxo_dev, "ROOT", tmp_path)
    monkeypatch.setattr(fluxo_dev, "server_is_fluxo", lambda *a, **k: False)
    (tmp_path / ".env").write_text(
        "OPENROUTER_API_KEY=secret-openrouter\nCOMPOSIO_API_KEY=secret-composio\n"
    )
    # py_compile is expected to fail because this artificial repo has no source files;
    # the important invariant is that the report exposes booleans, not values.
    report = fluxo_dev.doctor()
    text = str(report)
    assert "secret-openrouter" not in text
    assert "secret-composio" not in text
    assert report["openrouter_key"] is True
    assert report["composio_key"] is True
    assert report["candidate_catalog_valid"] is False
    assert report["candidate_catalog_diagnostic_code"] == "candidate_catalog_unavailable"
    assert report["ready_for_paid_pilot"] is False
