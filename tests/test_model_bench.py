"""Tests du banc de modèles : le budget affiché doit suivre les prix réels."""
from __future__ import annotations

import pathlib
import sys

HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))

import model_bench  # noqa: E402


def test_live_price_catalog_overrides_only_valid_known_models():
    fallback = {
        "cheap": (1.0, 2.0),
        "unchanged": (3.0, 4.0),
    }
    payload = {
        "data": [
            {"id": "cheap", "pricing": {"prompt": "0.00000014", "completion": "0.00000028"}},
            {"id": "unknown", "pricing": {"prompt": "0", "completion": "0"}},
            {"id": "unchanged", "pricing": {"prompt": "not-a-number", "completion": "0.2"}},
        ]
    }
    assert model_bench.prices_from_openrouter_catalog(payload, fallback) == {
        "cheap": (0.14, 0.28),
        "unchanged": (3.0, 4.0),
    }


def test_model_bench_checkpoint_is_atomic_and_creates_parent(tmp_path):
    out = tmp_path / "nested" / "bench.json"
    model_bench._write_results(str(out), [{"model": "flash", "avg": 100}])
    assert out.read_text() == '[\n {\n  "model": "flash",\n  "avg": 100\n }\n]'
    assert not out.with_suffix(".json.tmp").exists()


def test_efficiency_profile_uses_paid_recent_candidates_with_price_fallbacks():
    generation = model_bench.EFFICIENCY_CANDIDATES["generation"]
    assert "qwen/qwen3.5-flash-02-23" in generation
    assert "openai/gpt-oss-120b" in generation
    assert all(":free" not in model for model in generation)
    assert all(model in model_bench.PRICES for role in model_bench.EFFICIENCY_CANDIDATES.values()
               for model in role)


def test_generation_scorer_rejects_malformed_connections_without_crashing():
    raw = '{"nodes":[{"name":"Start","type":"n8n-nodes-base.manualTrigger"}],'
    raw += '"connections":{"Start":{"main":["not-a-link"]}}}'
    score, note = model_bench.score_generation(raw, "")
    assert score < 60
    assert "malformée" in note
