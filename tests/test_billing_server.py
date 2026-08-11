"""HTTP and worker integration tests for server-authoritative credits."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_billing_http", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _billing_env(monkeypatch, tmp_path, allowance=8_000):
    monkeypatch.setenv("FLUXO_IDENTITY_DB", str(tmp_path / "identity.sqlite3"))
    monkeypatch.setenv("FLUXO_MONTHLY_CREDITS", str(allowance))
    monkeypatch.setenv("FLUXO_CREDIT_RESERVATION_TTL_SECONDS", "3600")


def test_meter_stops_at_reserved_budget_but_not_at_job_minimum_on_init():
    srv = _server()
    job = {"log": "", "credit_budget": 100}
    meter = srv.BuildMeter(job)

    assert job["costs"]["total"] == srv.CR_BASE_PLAN == 20
    assert job.get("cancel") is not True
    meter.usage("gen", "test")(srv.FLASH, 0, 100_000)
    assert job["credit_exhausted"] is True
    assert job["cancel"] is True
    assert job["error"] == "budget de crédits atteint"
    assert job["log"].count("Budget de crédits atteint") == 1


def test_job_minima_are_high_enough_for_meter_initialisation(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=80)

    with pytest.raises(srv.InsufficientCredits):
        srv._reserve_job_budget("job-build", "workspace-1", "build")
    repair = srv._reserve_job_budget("job-repair", "workspace-1", "repair")
    assert repair["credit_budget"] == 80
    assert repair["credit_budget"] > srv.CR_BASE_PLAN


def test_finish_settles_once_and_refunds_unused_job_budget(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=1_000)
    state = {
        "workspace_id": "workspace-1",
        "costs": {"total": 125},
        **srv._reserve_job_budget("job-settle", "workspace-1", "repair"),
    }

    srv._settle_job_credits(state)
    srv._settle_job_credits(state)
    assert state["credit_usage"] == 125
    assert state["billing_status"] == {
        "period": state["billing_status"]["period"],
        "allowance": 1_000,
        "spent": 125,
        "reserved": 0,
        "available": 875,
    }


def test_worker_start_failure_releases_reservation(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=1_000)
    job = "job-no-thread"
    srv.JOBS[job] = {
        "workspace_id": "workspace-1",
        **srv._reserve_job_budget(job, "workspace-1", "repair"),
    }

    class BrokenThread:
        def start(self):
            raise RuntimeError("thread unavailable")

    monkeypatch.setattr(srv.threading, "Thread", lambda **_kwargs: BrokenThread())
    with pytest.raises(RuntimeError, match="thread unavailable"):
        srv._start_job_thread(job, lambda: None, ())

    assert job not in srv.JOBS
    assert srv.credit_status("workspace-1")["available"] == 1_000


def test_credits_route_is_authenticated_safe_and_build_returns_stable_402(
    monkeypatch, tmp_path
):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=99)
    profile = {"user_id": "user-1", "workspace_id": "workspace-1",
               "email": "owner@example.test", "name": "Owner"}
    monkeypatch.setattr(
        srv, "current_session", lambda token: profile if token == "session-token" else None
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    cookie = {"Cookie": f"{srv.SESSION_COOKIE}=session-token"}
    try:
        with urlopen(Request(f"{base}/api/credits", headers=cookie), timeout=5) as response:  # nosec B310
            payload = json.loads(response.read())
            assert response.headers["Cache-Control"] == "no-store"
            assert payload["ok"] is True
            assert payload["credits"]["allowance"] == payload["credits"]["available"] == 99
            assert "workspace_id" not in payload["credits"]

        request = Request(
            f"{base}/api/build",
            data=json.dumps({"ask": "test"}).encode(),
            method="POST",
            headers={"Content-Type": "application/json", **cookie},
        )
        with pytest.raises(HTTPError) as failure:
            urlopen(request, timeout=5)  # nosec B310: loopback test server
        assert failure.value.code == 402
        payload = json.loads(failure.value.read())
        assert payload["ok"] is False
        assert payload["error"] == "credits_insuffisants"
        assert payload["message"].startswith("Crédits insuffisants")
        assert payload["credits"]["available"] == 99
        assert not srv.JOBS

        with pytest.raises(HTTPError) as failure:
            urlopen(f"{base}/api/credits", timeout=5)  # nosec B310: loopback test server
        assert failure.value.code == 401
    finally:
        httpd.shutdown()
        httpd.server_close()
