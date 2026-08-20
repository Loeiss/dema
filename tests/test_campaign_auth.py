from __future__ import annotations

import io
import json
import urllib.error

import pytest

from eval import campaign


def _cookie(tmp_path):
    path = tmp_path / "cookie"
    path.write_text("fluxo_session=opaque-token\n")
    path.chmod(0o600)
    return path


def test_post_attaches_cookie_only_through_local_session_loader(monkeypatch, tmp_path) -> None:
    cookie = _cookie(tmp_path)
    monkeypatch.setattr(campaign, "B", "http://127.0.0.1:8800")
    monkeypatch.setattr(campaign, "SESSION_FILE", cookie)
    seen = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self):
            return b'{"ok": true}'

    def fake_urlopen(request, timeout=0):
        seen["cookie"] = request.headers.get("Cookie")
        seen["url"] = request.full_url
        return Response()

    monkeypatch.setattr(campaign.urllib.request, "urlopen", fake_urlopen)
    assert campaign.post("/api/test", {"x": 1}) == {"ok": True}
    assert seen["cookie"] == "fluxo_session=opaque-token"
    assert seen["url"].endswith("/api/test")


def test_post_maps_401_to_safe_campaign_http_error(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(campaign, "B", "http://127.0.0.1:8800")
    monkeypatch.setattr(campaign, "SESSION_FILE", _cookie(tmp_path))

    def fake_urlopen(request, timeout=0):
        del request, timeout
        raise urllib.error.HTTPError(
            "http://127.0.0.1:8800/api/build", 401, "Unauthorized", {},
            io.BytesIO(b'{"error":"connexion Fluxo requise"}'),
        )

    monkeypatch.setattr(campaign.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(campaign.CampaignHTTPError) as caught:
        campaign.post("/api/build", {})
    assert caught.value.status == 401
    assert caught.value.code == "connexion Fluxo requise"
    assert "Unauthorized" not in str(caught.value)


def test_run_preflights_before_loading_or_writing_campaign(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(campaign, "B", "http://127.0.0.1:8800")
    monkeypatch.setattr(campaign, "SESSION_FILE", None)
    results = tmp_path / "results.jsonl"
    state = tmp_path / "state.json"
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({"id": "x", "prompt": "noop", "split": "dev"}) + "\n")
    with pytest.raises(campaign.BenchmarkSessionError, match="session Fluxo"):
        campaign.run(1.0, False, corpus_path=corpus, results_path=results, state_path=state,
                     split="dev", require_auth=True)
    assert not results.exists()
    assert not state.exists()


def test_runtime_preflight_blocks_missing_candidate_catalog(monkeypatch) -> None:
    monkeypatch.setattr(campaign, "post", lambda _path, _body: {
        "ok": True,
        "direct_build_enabled": True,
        "candidate_catalog_ready": False,
        "candidate_actions_count": 0,
        "diagnostic_code": "candidate_catalog_unavailable",
    })
    with pytest.raises(campaign.BenchmarkSessionError, match="candidate_catalog_unavailable"):
        campaign.preflight_runtime()


def test_runtime_preflight_accepts_complete_direct_diagnostics(monkeypatch) -> None:
    identity = campaign.runtime_source_identity(campaign.HERE.parent)
    monkeypatch.setattr(campaign, "post", lambda _path, _body: {
        "ok": True,
        "direct_build_enabled": True,
        "candidate_catalog_ready": True,
        "candidate_actions_count": 47371,
        "diagnostic_code": None,
        "runtime_commit": identity["commit"],
        "runtime_source_bundle_sha256": identity["source_bundle_sha256"],
        "benchmark_telemetry_schema_version": (
            campaign.BENCHMARK_TELEMETRY_SCHEMA_VERSION
        ),
        "benchmark_telemetry_fields": list(campaign.BENCHMARK_TELEMETRY_FIELDS),
    })
    assert campaign.preflight_runtime()["candidate_actions_count"] == 47371


def test_runtime_preflight_blocks_stale_server_telemetry(monkeypatch) -> None:
    monkeypatch.setattr(campaign, "post", lambda _path, _body: {
        "direct_build_enabled": True,
        "candidate_catalog_ready": True,
        "candidate_actions_count": 47371,
        "benchmark_telemetry_schema_version": 1,
        "benchmark_telemetry_fields": [],
    })
    with pytest.raises(campaign.BenchmarkSessionError, match="télémétrie incompatible"):
        campaign.preflight_runtime()


def test_runtime_preflight_blocks_stale_local_source_bundle(monkeypatch) -> None:
    identity = campaign.runtime_source_identity(campaign.HERE.parent)
    monkeypatch.setattr(campaign, "post", lambda _path, _body: {
        "direct_build_enabled": True,
        "candidate_catalog_ready": True,
        "candidate_actions_count": 47371,
        "runtime_commit": identity["commit"],
        "runtime_source_bundle_sha256": "sha256:stale",
        "benchmark_telemetry_schema_version": (
            campaign.BENCHMARK_TELEMETRY_SCHEMA_VERSION
        ),
        "benchmark_telemetry_fields": list(campaign.BENCHMARK_TELEMETRY_FIELDS),
    })
    with pytest.raises(campaign.BenchmarkSessionError, match="code chargé différent"):
        campaign.preflight_runtime()


def test_local_campaign_guard_is_private_and_removed(tmp_path) -> None:
    marker = tmp_path / ".campaign_on"
    with campaign.local_campaign_guard(True, path=marker):
        assert marker.is_file()
        assert marker.stat().st_mode & 0o077 == 0
    assert not marker.exists()


def test_run_preserves_direct_runtime_terminal_evidence(monkeypatch, tmp_path, capsys) -> None:
    results = tmp_path / "results.jsonl"
    state = tmp_path / "state.json"
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({
        "id": "unsupported-1", "prompt": "Use an unavailable app",
        "split": "dev", "complexity": "simple",
    }) + "\n")
    monkeypatch.setattr(campaign, "HERE", tmp_path)

    def fake_post(path, body, timeout=60):
        del body, timeout
        if path == "/api/build":
            return {"job": "job-1"}
        assert path == "/api/status"
        return {
            "done": True,
            "quality_status": "direct_runtime_unsupported",
            "runtime_kind": "managed",
            "deliverable": False,
            "draft_available": False,
            "needs_input": False,
            "workflow": {},
            "exec": [],
            "costs": {"total": 20, "provider_usd_estimate": 0},
            "managed_stage": "capability_selection",
            "candidate_catalog_ready": True,
            "capability_diagnostic_code": "capability_gap",
            "required_apps": ["slack"],
            "certified_operations": ["slack.send_message"],
            "candidate_actions": ["composio:stripe:STRIPE_TRIGGER@v1"],
            "missing_capabilities": ["stripe event trigger"],
            "missing_connections": ["slack"],
        }

    monkeypatch.setattr(campaign, "post", fake_post)
    campaign.run(
        4.0, False, corpus_path=corpus, results_path=results,
        state_path=state, split="dev",
    )

    row = json.loads(results.read_text().strip())
    assert row["job_id"] == "job-1"
    assert row["status"] == "direct_runtime_unsupported"
    assert row["runtime_kind"] == "managed"
    assert row["client"] == "echec"
    assert row["nodes"] == 0
    assert row["managed_stage"] == "capability_selection"
    assert row["required_apps"] == ["slack"]
    assert row["missing_capabilities"] == ["stripe event trigger"]
    assert row["missing_connections"] == ["slack"]

    campaign.report(results)
    output = capsys.readouterr().out
    assert "simple    0/1 verts" in output


def test_local_synthetic_campaign_marks_build_request_and_reports_logic(
    monkeypatch, tmp_path, capsys,
) -> None:
    results = tmp_path / "results.jsonl"
    state = tmp_path / "state.json"
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({
        "id": "synthetic-1", "prompt": "List messages then archive them",
        "split": "dev", "complexity": "simple",
    }) + "\n")
    monkeypatch.setattr(campaign, "HERE", tmp_path)
    requests = []

    def fake_post(path, body, timeout=60):
        del timeout
        if path == "/api/build":
            requests.append(body)
            return {"job": "job-synthetic"}
        return {
            "done": True, "quality_status": "client_resource_required",
            "runtime_kind": "managed", "deliverable": False,
            "draft_available": True, "needs_input": True,
            "workflow": {"nodes": [{"name": "read"}], "connections": {}},
            "exec": [{"step_id": "read", "status": "succeeded"}],
            "costs": {"total": 20}, "managed_stage": "synthetic_ready",
            "benchmark_sandbox_complete": True,
            "missing_connections": ["gmail"],
        }

    monkeypatch.setattr(campaign, "post", fake_post)
    campaign.run(
        4.0, False, corpus_path=corpus, results_path=results,
        state_path=state, split="dev", synthetic_benchmark=True,
    )
    assert requests[0]["benchmark_mode"] == "synthetic"
    assert json.loads(results.read_text())["benchmark_sandbox_complete"] is True
    campaign.report(results)
    assert "LOGIQUE BENCHMARK VALIDÉE : 1/1" in capsys.readouterr().out


def test_campaign_records_planning_repairs_fallback_and_familiarity(
    monkeypatch, tmp_path,
) -> None:
    results = tmp_path / "results.jsonl"
    state = tmp_path / "state.json"
    corpus = tmp_path / "corpus.jsonl"
    corpus.write_text(json.dumps({
        "id": "telemetry-1", "prompt": "Do it", "split": "holdout",
        "complexity": "simple", "tools": ["Slack", "New App"],
    }) + "\n")
    familiarity = tmp_path / "familiarity.json"
    familiarity.write_text(json.dumps({"known_apps": ["slack"]}))
    monkeypatch.setattr(campaign, "HERE", tmp_path)

    def fake_post(path, body, timeout=60):
        del body, timeout
        if path == "/api/build":
            return {"job": "job-telemetry"}
        return {
            "done": True, "quality_status": "ready", "runtime_kind": "managed",
            "workflow": {"nodes": [{"name": "step"}], "connections": {}},
            "exec": [], "costs": {"total": 10},
            "planning_attempts": 3, "repair_count": 2,
            "managed_plan_fallback": "synthetic_contract_graph",
            "managed_plan_path": "synthetic_contract_fallback",
        }

    monkeypatch.setattr(campaign, "post", fake_post)
    campaign.run(
        4.0, False, corpus_path=corpus, results_path=results,
        state_path=state, split="holdout",
        app_familiarity_manifest=familiarity,
    )
    row = json.loads(results.read_text())
    assert row["planning_attempts"] == 3
    assert row["repair_count"] == 2
    assert row["managed_plan_fallback"] == "synthetic_contract_graph"
    assert row["managed_plan_path"] == "synthetic_contract_fallback"
    assert row["app_familiarity"] == "little_known"
    assert row["apps"] == ["Slack", "New App"]
