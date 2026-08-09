"""Tests for the read-only engine improvement control plane."""

from __future__ import annotations

import importlib.util
import json
import pathlib


ROOT = pathlib.Path(__file__).parent.parent


def _pipeline():
    spec = importlib.util.spec_from_file_location(
        "improvement_pipeline", ROOT / "eval" / "improvement_pipeline.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_jsonl_loader_skips_malformed_rows(tmp_path):
    pipeline = _pipeline()
    path = tmp_path / "rows.jsonl"
    path.write_text('{"id":"a"}\nnot-json\n[1,2]\n{"id":"b"}\n')

    assert [row["id"] for row in pipeline.load_jsonl(path)] == ["a", "b"]


def test_latest_campaign_result_wins():
    pipeline = _pipeline()
    rows = [
        {"id": "doc", "client": "echec"},
        {"id": "rev", "client": "conditionnel"},
        {"id": "doc", "client": "client_pret"},
    ]

    latest = {row["id"]: row for row in pipeline.latest_by_id(rows)}

    assert latest["doc"]["client"] == "client_pret"
    assert latest["rev"]["client"] == "conditionnel"


def test_repair_events_are_joined_to_append_only_final_outcomes():
    pipeline = _pipeline()
    stats = pipeline.repair_outcome_stats(
        [
            {"repair_id": "a:1", "build_id": "a"},
            {"repair_id": "a:2", "build_id": "a"},
            {"repair_id": "b:1", "build_id": "b"},
            {"repair_id": "legacy"},
        ],
        [
            {"build_id": "a", "final_outcome": "ready", "deliverable": True},
            {"build_id": "b", "final_outcome": "draft", "deliverable": False},
        ],
    )

    assert stats == {
        "pairs": 4,
        "outcome_linked": 3,
        "ready_linked": 2,
        "build_outcomes": 2,
    }


def test_snapshot_can_read_the_server_telemetry_directory(tmp_path):
    """A report from a clone must see the product server's learning evidence."""
    pipeline = _pipeline()
    data_dir = tmp_path / "server-data"
    data_dir.mkdir()
    (data_dir / "repair_pairs.jsonl").write_text(
        '{"build_id":"b1","cls":"schema"}\n', encoding="utf-8"
    )
    (data_dir / "repair_outcomes.jsonl").write_text(
        '{"build_id":"b1","deliverable":true,"red_nodes":0}\n', encoding="utf-8"
    )
    (data_dir / "delivery_quality.jsonl").write_text(
        '{"build_id":"b1","deliverable":true}\n', encoding="utf-8"
    )
    results = tmp_path / "dev.jsonl"
    results.write_text("", encoding="utf-8")

    # The corpus/coverage modules use repository fixtures; only telemetry is
    # selected through this explicit directory.
    snapshot = pipeline.build_snapshot(results, data_dir)

    assert snapshot["telemetry"]["data_dir"] == str(data_dir.resolve())
    assert snapshot["repairs"]["build_outcomes"] == 1
    assert snapshot["repairs"]["ready_linked"] == 1
    assert snapshot["delivery"] == {"builds": 1, "ready": 1, "drafts": 0}


def test_report_makes_evidence_gates_explicit():
    pipeline = _pipeline()
    snapshot = {
        "corpus": {"dev": 6, "holdout": 6, "families": ["a", "b", "c"]},
        "dev": {"evaluated": 5, "missing": ["eco"],
                "outcomes": {"client_pret": 1}, "client_ready_rate": 0.2},
        "failures": {"lessons": 10, "issues": 20, "top": [
            {"count": 12, "pct": 60, "label": "flux de données", "gap": False}
        ]},
        "repairs": {"pairs": 9, "outcome_linked": 0, "ready_linked": 0},
        "delivery": {"builds": 4, "ready": 1, "drafts": 3},
        "holdout_observations": 1,
    }

    report = pipeline.render_markdown(snapshot)

    assert "5/6" in report
    assert "20%" in report
    assert "flux de données" in report
    assert "Modèle par rôle" in report
    assert "Holdout" in report
    assert "Canary produit" in report


def test_repair_router_requires_multiple_clean_final_builds():
    router_spec = importlib.util.spec_from_file_location(
        "repair_router", ROOT / "eval" / "repair_router.py"
    )
    router = importlib.util.module_from_spec(router_spec)
    router_spec.loader.exec_module(router)

    rows = [
        {"cls": "dataflow", "build_id": "a"},
        {"cls": "dataflow", "build_id": "b"},
        {"cls": "dataflow", "build_id": "c"},
        {"cls": "syntax", "build_id": "d"},
    ]
    outcomes = [
        {"build_id": key, "deliverable": True, "red_nodes": 0}
        for key in ("a", "b", "c")
    ] + [{"build_id": "d", "deliverable": True, "red_nodes": 0}]

    stats = router.repair_class_stats(rows, outcomes)
    assert next(row for row in stats if row["cls"] == "dataflow")["validated"] is True
    assert next(row for row in stats if row["cls"] == "syntax")["validated"] is False
    assert router.route_repair("OAuth credential missing", "dataflow", stats)["action"] \
        == "request_or_reconcile_client_resource"
    assert router.route_repair("Cannot read undefined", "dataflow", stats)["action"] \
        == "apply_validated_deterministic_repair"
    assert router.classify_issue("HTTP 429 rate limit") == "external_dependency"
    assert router.classify_issue("parameter required is missing") == "engine"
