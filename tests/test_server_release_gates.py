"""Release gates for managed deployment and every paid LLM path."""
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
        "srv_release_gates", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _billing_env(monkeypatch, tmp_path, allowance=8_000):
    monkeypatch.setenv("FLUXO_IDENTITY_DB", str(tmp_path / "identity.sqlite3"))
    monkeypatch.setenv("FLUXO_MONTHLY_CREDITS", str(allowance))
    monkeypatch.setenv("FLUXO_CREDIT_RESERVATION_TTL_SECONDS", "3600")


def _post(base: str, path: str, body: dict, cookie: dict):
    request = Request(
        f"{base}{path}",
        data=json.dumps(body).encode(),
        method="POST",
        headers={"Content-Type": "application/json", **cookie},
    )
    with urlopen(request, timeout=5) as response:  # nosec B310: loopback server
        return response.status, json.loads(response.read())


def _http_server(srv, monkeypatch):
    profile = {
        "user_id": "user-1",
        "workspace_id": "workspace-1",
        "email": "owner@example.test",
        "name": "Owner",
    }
    monkeypatch.setattr(
        srv, "current_session", lambda token: profile if token == "session-token" else None
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}", {
        "Cookie": f"{srv.SESSION_COOKIE}=session-token"
    }


def test_managed_deploy_requires_owned_deliverable_job_and_uses_server_copy(
    monkeypatch, tmp_path
):
    srv = _server()
    _billing_env(monkeypatch, tmp_path)
    srv.JOBS.clear()
    deployed = []
    monkeypatch.setattr(srv, "managed_n8n_config", lambda: {"url": "https://n8n.test", "key": "x"})
    monkeypatch.setattr(srv, "workflow_uses_managed_google", lambda _wf: False)

    def fake_deploy(_url, _key, workflow, managed_workspace_id=None):
        deployed.append((workflow, managed_workspace_id))
        workflow["nodes"][0]["name"] = "mutated only inside deploy"
        return {"ok": True, "id": "managed-1", "active": True}

    monkeypatch.setattr(srv, "deploy_to_n8n", fake_deploy)
    monkeypatch.setattr(srv, "record_managed_workspace_workflow", lambda *_args: None)
    httpd, base, cookie = _http_server(srv, monkeypatch)
    try:
        with pytest.raises(HTTPError) as missing:
            _post(base, "/api/deploy-managed", {"workflow": {"nodes": [{}]}}, cookie)
        assert missing.value.code == 400
        assert not deployed

        srv.JOBS["job-other"] = {
            "workspace_id": "workspace-other",
            "deliverable": True,
            "workflow": {"nodes": [{"name": "other"}], "connections": {}},
        }
        with pytest.raises(HTTPError) as foreign:
            _post(base, "/api/deploy-managed", {"job": "job-other"}, cookie)
        assert foreign.value.code == 404
        assert not deployed

        srv.JOBS["job-draft"] = {
            "workspace_id": "workspace-1",
            "deliverable": False,
            "workflow": {"nodes": [{"name": "draft"}], "connections": {}},
        }
        with pytest.raises(HTTPError) as draft:
            _post(base, "/api/deploy-managed", {"job": "job-draft"}, cookie)
        assert draft.value.code == 409
        assert not deployed

        server_workflow = {
            "name": "Certified",
            "nodes": [{"name": "server node", "type": "n8n-nodes-base.manualTrigger"}],
            "connections": {},
        }
        srv.JOBS["job-ready"] = {
            "workspace_id": "workspace-1",
            "deliverable": True,
            "workflow": server_workflow,
        }
        status, payload = _post(
            base,
            "/api/deploy-managed",
            {
                "job": "job-ready",
                "workflow": {
                    "name": "client substitution",
                    "nodes": [{"name": "malicious browser node"}],
                    "connections": {},
                },
            },
            cookie,
        )
        assert status == 200 and payload["ok"] is True
        assert deployed[0][0]["name"] == "Certified"
        assert deployed[0][1] == "workspace-1"
        assert server_workflow["nodes"][0]["name"] == "server node"
    finally:
        httpd.shutdown()
        httpd.server_close()
        srv.JOBS.clear()


def test_repair_uses_measured_meter_deadline_and_bounded_passes(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=1_000)
    monkeypatch.setenv("FLUXO_REPAIR_MAX_PASSES", "4")
    monkeypatch.setenv("FLUXO_REPAIR_LLM_MAX_CALLS", "3")
    job = "repair-metered"
    state = {
        "workspace_id": "workspace-1",
        "log": "",
        "done": False,
        "workflow": {},
        "exec": [],
        **srv._reserve_job_budget(job, "workspace-1", "repair"),
    }
    srv.JOBS[job] = state
    monkeypatch.setattr(srv, "_begin_job_trace", lambda *_args, **_kwargs: None)
    monkeypatch.setattr(srv, "_finish_job_trace",
                        lambda _job, current, _kind: srv._settle_job_credits(current))
    monkeypatch.setattr(srv, "repair", lambda workflow, _issues: (workflow, []))
    monkeypatch.setattr(srv, "validate", lambda *_args: [])
    captured = {}

    def fake_chain(workflow, _log, **kwargs):
        captured.update(kwargs)
        kwargs["meter"].usage("fix", "test-repair")(srv.FLASH, 1_000, 1_000)
        return [
            {"node": "Start", "status": "ok", "msg": "ok"},
            {"node": "End", "status": "skip", "msg": "skip"},
        ]

    monkeypatch.setattr(srv, "_chain_verify_repair", fake_chain)
    workflow = {
        "name": "Repair",
        "nodes": [{"name": "Start", "type": "n8n-nodes-base.manualTrigger"}],
        "connections": {},
    }
    try:
        srv.run_repair(job, workflow, [])
        expected = srv._credits_llm(srv.FLASH, 1_000, 1_000) + 2 * srv.CR_PER_NODE_VERIF
        assert captured["max_fix"] == 4
        assert callable(captured["cancelled"])
        assert captured["deadline"] > 0
        assert state["done"] is True
        assert state["costs"]["plan"] == 0
        assert state["costs"]["total"] == expected
        assert state["credit_usage"] == expected
        assert srv.credit_status("workspace-1")["spent"] == expected
        assert state["costs"] != {"gen": 0, "verif": 30, "fix": 0}
    finally:
        srv.JOBS.pop(job, None)


def test_sync_llm_request_is_atomic_metered_and_call_capped(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=1_000)
    monkeypatch.setenv("FLUXO_SYNC_LLM_MAX_CALLS", "1")
    calls = []

    def fake_provider(_prompt, model, on_usage=None, **_kwargs):
        calls.append(model)
        on_usage(model, 1_000, 1_000)
        return "ok"

    monkeypatch.setattr(srv, "_or_call", fake_provider)

    def operation():
        return (srv._gen_capped("one", srv.FLASH),
                srv._gen_capped("two", srv.FLASH))

    result, state = srv._run_metered_llm_request("workspace-1", "/api/plan", operation)
    expected = srv._credits_llm(srv.FLASH, 1_000, 1_000)
    assert result == ("ok", "")
    assert calls == [srv.FLASH]
    assert state["costs"]["total"] == expected
    assert state["credit_usage"] == expected
    assert srv.credit_status("workspace-1")["spent"] == expected


def test_sync_llm_http_response_returns_settled_public_balance(monkeypatch, tmp_path):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=1_000)

    def fake_provider(_prompt, model, on_usage=None, **_kwargs):
        on_usage(model, 1_000, 1_000)
        return "Plan vérifié"

    monkeypatch.setattr(srv, "_or_call", fake_provider)
    httpd, base, cookie = _http_server(srv, monkeypatch)
    try:
        status, payload = _post(
            base,
            "/api/plan",
            {"ask": "Créer un suivi quotidien", "answers": ""},
            cookie,
        )
        expected = srv._credits_llm(srv.FLASH, 1_000, 1_000)
        assert status == 200
        assert payload["text"] == "Plan vérifié"
        assert payload["billing_status"]["spent"] == expected
        assert payload["billing_status"]["available"] == 1_000 - expected
        assert "credit_reservation_id" not in payload
        assert "credit_budget" not in payload
        assert "workspace_id" not in payload
    finally:
        httpd.shutdown()
        httpd.server_close()


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/api/questions", {"ask": "Une automatisation"}),
        ("/api/plan", {"ask": "Une automatisation", "answers": ""}),
        ("/api/connectors", {"ask": "Une automatisation", "answers": ""}),
        ("/api/source-check", {"ask": "Une automatisation", "answers": ""}),
        ("/api/export-make", {"workflow": {"nodes": [], "connections": {}}}),
        ("/api/make-deploy", {"workflow": {}, "config": {"token": "test"}}),
        ("/api/modify-questions", {"workflow": {}, "instruction": "change"}),
    ],
)
def test_every_synchronous_llm_route_refuses_before_provider_when_out_of_credits(
    monkeypatch, tmp_path, path, body
):
    srv = _server()
    _billing_env(monkeypatch, tmp_path, allowance=0)
    provider_calls = []
    monkeypatch.setattr(srv, "_or_call",
                        lambda *_args, **_kwargs: provider_calls.append(True) or "")
    httpd, base, cookie = _http_server(srv, monkeypatch)
    try:
        with pytest.raises(HTTPError) as failure:
            _post(base, path, body, cookie)
        assert failure.value.code == 402
        payload = json.loads(failure.value.read())
        assert payload["error"] == "credits_insuffisants"
        assert payload["credits"]["available"] == 0
        assert not provider_calls
    finally:
        httpd.shutdown()
        httpd.server_close()
