"""Atomic credit-ledger invariants for the Fluxo pilot."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import importlib.util
import pathlib
import stat

import pytest


ROOT = pathlib.Path(__file__).parent.parent


def _billing():
    spec = importlib.util.spec_from_file_location("fluxo_billing_test", ROOT / "site" / "billing.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env(tmp_path, allowance=1_000):
    return {
        "FLUXO_IDENTITY_DB": str(tmp_path / "identity.sqlite3"),
        "FLUXO_MONTHLY_CREDITS": str(allowance),
    }


def _timestamp(year, month, day=1):
    return int(datetime(year, month, day, tzinfo=timezone.utc).timestamp())


def test_reserve_settle_refunds_unused_budget_and_is_idempotent(tmp_path):
    billing = _billing()
    env = _env(tmp_path)
    now = _timestamp(2026, 8)

    assert billing.credit_status("workspace-1", env, now=now) == {
        "period": "2026-08", "allowance": 1_000, "spent": 0, "reserved": 0, "available": 1_000,
    }
    reserved = billing.reserve_credits("workspace-1", "job-1", 400, env, now=now)
    assert reserved["reserved"] == 400 and reserved["available"] == 600
    assert billing.reserve_credits("workspace-1", "job-1", 400, env, now=now) == reserved

    settled = billing.settle_credits("workspace-1", "job-1", 125, env, now=now)
    assert settled["spent"] == 125
    assert settled["reserved"] == 0
    assert settled["available"] == 875
    assert billing.settle_credits("workspace-1", "job-1", 125, env, now=now) == settled
    with pytest.raises(billing.BillingError, match="autre montant"):
        billing.settle_credits("workspace-1", "job-1", 126, env, now=now)


def test_release_is_idempotent_and_settle_after_release_is_rejected(tmp_path):
    billing = _billing()
    env = _env(tmp_path)
    now = _timestamp(2026, 8)

    billing.reserve_credits("workspace-1", "job-release", 300, env, now=now)
    released = billing.release_credits("workspace-1", "job-release", env, now=now)
    assert released["spent"] == 0 and released["reserved"] == 0 and released["available"] == 1_000
    assert billing.release_credits("workspace-1", "job-release", env, now=now) == released
    with pytest.raises(billing.BillingError, match="libérée"):
        billing.settle_credits("workspace-1", "job-release", 0, env, now=now)


def test_insufficient_reservation_rolls_back_and_ids_are_tenant_bound(tmp_path):
    billing = _billing()
    env = _env(tmp_path, allowance=250)
    now = _timestamp(2026, 8)

    with pytest.raises(billing.InsufficientCredits, match="Crédits insuffisants"):
        billing.reserve_credits("workspace-1", "job-too-large", 251, env, now=now)
    assert billing.credit_status("workspace-1", env, now=now)["available"] == 250

    billing.reserve_credits("workspace-1", "job-owned", 100, env, now=now)
    with pytest.raises(billing.BillingError, match="déjà utilisé"):
        billing.reserve_credits("workspace-2", "job-owned", 100, env, now=now)
    with pytest.raises(billing.BillingError, match="introuvable"):
        billing.release_credits("workspace-2", "job-owned", env, now=now)


def test_new_utc_month_gets_a_fresh_allowance_without_mutating_history(tmp_path):
    billing = _billing()
    env = _env(tmp_path)
    august = _timestamp(2026, 8, 31)
    september = _timestamp(2026, 9, 1)

    billing.reserve_credits("workspace-1", "job-august", 500, env, now=august)
    billing.settle_credits("workspace-1", "job-august", 300, env, now=august)
    assert billing.credit_status("workspace-1", env, now=august)["available"] == 700
    assert billing.credit_status("workspace-1", env, now=september) == {
        "period": "2026-09", "allowance": 1_000, "spent": 0, "reserved": 0, "available": 1_000,
    }
    assert billing.credit_status("workspace-1", env, now=august)["spent"] == 300


def test_concurrent_reservations_cannot_overspend(tmp_path):
    billing = _billing()
    env = _env(tmp_path, allowance=500)
    now = _timestamp(2026, 8)
    billing.credit_status("workspace-1", env, now=now)  # Initialise schema before contention.

    def attempt(index):
        try:
            billing.reserve_credits("workspace-1", f"job-{index}", 100, env, now=now)
            return True
        except billing.InsufficientCredits:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        outcomes = list(pool.map(attempt, range(12)))

    assert sum(outcomes) == 5
    status = billing.credit_status("workspace-1", env, now=now)
    assert status["spent"] == 0
    assert status["reserved"] == 500
    assert status["available"] == 0


def test_job_reservation_atomically_uses_available_up_to_cap_and_requires_floor(tmp_path):
    billing = _billing()
    env = _env(tmp_path, allowance=1_000)
    now = _timestamp(2026, 8)

    first, status = billing.reserve_available_credits(
        "workspace-1", "job-first", 800, env, minimum=20, now=now
    )
    assert first == 800 and status["available"] == 200
    second, status = billing.reserve_available_credits(
        "workspace-1", "job-second", 800, env, minimum=20, now=now
    )
    assert second == 200 and status["available"] == 0
    assert billing.reserve_available_credits(
        "workspace-1", "job-second", 800, env, minimum=20, now=now
    )[0] == 200
    with pytest.raises(billing.InsufficientCredits):
        billing.reserve_available_credits(
            "workspace-1", "job-third", 800, env, minimum=20, now=now
        )


def test_abandoned_reservation_is_atomically_released_after_server_ttl(tmp_path):
    billing = _billing()
    env = _env(tmp_path) | {"FLUXO_CREDIT_RESERVATION_TTL_SECONDS": "10"}
    started = _timestamp(2026, 8)

    billing.reserve_credits("workspace-1", "job-crashed", 700, env, now=started)
    before_expiry = billing.credit_status("workspace-1", env, now=started + 9)
    assert before_expiry["reserved"] == 700 and before_expiry["available"] == 300

    after_expiry = billing.credit_status("workspace-1", env, now=started + 11)
    assert after_expiry["reserved"] == 0 and after_expiry["available"] == 1_000
    # The refunded balance is immediately reservable by a new job, while the
    # abandoned id cannot be resurrected by a delayed duplicate request.
    billing.reserve_credits("workspace-1", "job-retry", 1_000, env, now=started + 11)
    with pytest.raises(billing.BillingError, match="terminée"):
        billing.reserve_credits("workspace-1", "job-crashed", 700, env, now=started + 11)


def test_database_is_private_and_status_contains_no_workspace_identifier(tmp_path):
    billing = _billing()
    env = _env(tmp_path)
    status = billing.credit_status("workspace-opaque", env, now=_timestamp(2026, 8))

    mode = stat.S_IMODE((tmp_path / "identity.sqlite3").stat().st_mode)
    assert mode == 0o600
    assert "workspace_id" not in status
    assert set(status) == {"period", "allowance", "spent", "reserved", "available"}


def test_invalid_config_amounts_and_pii_shaped_ids_are_rejected(tmp_path):
    billing = _billing()
    now = _timestamp(2026, 8)
    with pytest.raises(billing.BillingError, match="entier"):
        billing.credit_status("workspace-1", _env(tmp_path) | {"FLUXO_MONTHLY_CREDITS": "many"}, now=now)
    with pytest.raises(billing.BillingError, match="opaque"):
        billing.credit_status("owner@example.test", _env(tmp_path), now=now)
    with pytest.raises(billing.BillingError, match="strictement positif"):
        billing.reserve_credits("workspace-1", "job-zero", 0, _env(tmp_path), now=now)
