"""Repair events must be scoped to a build and joined to its final verdict."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import pair_log  # noqa: E402


def _server():
    spec = importlib.util.spec_from_file_location(
        "trace_server", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_unscoped_repairs_do_not_pollute_learning_data(tmp_path, monkeypatch):
    store = tmp_path / "pairs.jsonl"
    monkeypatch.setattr(pair_log, "STORE", store)
    pair_log._LOCAL.trace = None

    assert pair_log.record({"value": 1}, {"value": 2}, "test") is False
    assert not store.exists()


def test_repair_build_id_is_joinable_to_final_outcome(tmp_path, monkeypatch):
    store = tmp_path / "pairs.jsonl"
    outcomes = tmp_path / "outcomes.jsonl"
    monkeypatch.setattr(pair_log, "STORE", store)
    monkeypatch.setattr(pair_log, "OUTCOMES", outcomes)

    pair_log.begin_build("job-unique", "build", policy="cheap")
    assert pair_log.record({"value": 1}, {"value": 2}, "canonical_field") is True
    assert pair_log.record_outcome(
        "job-unique", "ready", deliverable=True, red_nodes=0, model="flash"
    ) is True

    repair = json.loads(store.read_text().strip())
    outcome = json.loads(outcomes.read_text().strip())
    assert repair["build_id"] == outcome["build_id"] == "job-unique"
    assert repair["repair_id"] == "job-unique:0001"
    assert outcome["final_outcome"] == "ready"
    assert outcome["deliverable"] is True
    assert outcome["repair_count"] == 1
    assert outcome["policy"] == "cheap"
    assert pair_log.current_build_id() is None
    assert pair_log.record_outcome("job-unique", "ready", deliverable=True) is False


def test_server_jobs_use_unique_ids_and_finalize_worker_trace(tmp_path, monkeypatch):
    server = _server()
    store = tmp_path / "pairs.jsonl"
    outcomes = tmp_path / "outcomes.jsonl"
    monkeypatch.setattr(pair_log, "STORE", store)
    monkeypatch.setattr(pair_log, "OUTCOMES", outcomes)
    pair_log._LOCAL.trace = None

    first = server._new_job_id("repair")
    second = server._new_job_id("repair")
    assert first.startswith("repair-") and first != second

    server._begin_job_trace(first, "repair")
    workflow = {"nodes": [{"name": "OK", "parameters": {"value": 1}}]}

    def _fix(candidate):
        candidate["nodes"][0]["parameters"]["value"] = 2
        return 1

    assert server._apply_traced_fix(workflow, _fix, "dataflow_fixture") == 1
    server._finish_job_trace(first, {
        "workflow": workflow,
        "exec": [{"node": "OK", "status": "ok"}],
        "error": None,
    }, "repair")

    outcome = json.loads(outcomes.read_text().strip())
    assert outcome["build_id"] == first
    assert outcome["kind"] == "repair"
    assert outcome["final_outcome"] == "ready"
    assert outcome["deliverable"] is True
    assert outcome["repair_count"] == 1
    repair = json.loads(store.read_text().strip())
    assert repair["build_id"] == first
    assert repair["cls"] == "dataflow_fixture"
