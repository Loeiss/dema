"""Tests du banc de modèles : le budget affiché doit suivre les prix réels."""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.request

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


def test_muse_profile_compares_openrouter_muse_with_deepseek_and_sonnet():
    expected = [
        "deepseek/deepseek-v4-flash-0731",
        "deepseek/deepseek-v4-pro-0813",
        "meta/muse-spark-1.2",
        "anthropic/claude-sonnet-5",
    ]
    assert all(models == expected for models in model_bench.MUSE_CANDIDATES.values())
    assert model_bench.PRICES["deepseek/deepseek-v4-flash-0731"] == (0.08, 0.18)
    assert model_bench.PRICES["deepseek/deepseek-v4-pro-0813"] == (0.435, 0.87)
    assert model_bench.PRICES["deepseek/deepseek-v4-pro"] == (1.168, 2.336)
    assert model_bench.PRICES["meta/muse-spark-1.2"] == (1.25, 4.25)


def test_benchmark_calls_muse_on_direct_meta_contributor_route(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return json.dumps({
                "choices": [{"message": {"content": "MUSE_OK"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            }).encode()

    def fake_urlopen(req, **_kwargs):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data)
        return FakeResponse()

    monkeypatch.setenv("MODEL_API_KEY", "test-meta-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    usages: list[tuple] = []
    raw, _secs = model_bench.gen_openrouter(
        "test",
        "muse-spark-1.2-contributor",
        on_usage=lambda *args: usages.append(args),
        max_attempts=1,
    )

    assert raw == "MUSE_OK"
    assert captured["url"] == "https://api.meta.ai/v1/chat/completions"
    assert captured["body"]["max_completion_tokens"] == 16000
    assert "max_tokens" not in captured["body"]
    assert usages == [("muse-spark-1.2-contributor", 12, 3)]


def test_gpt56_profile_covers_all_tiers_and_reasoning_efforts(monkeypatch, tmp_path):
    expected = [
        "openai/gpt-5.6-luna",
        "openai/gpt-5.6-terra",
        "openai/gpt-5.6-sol",
    ]
    assert all(models == expected for models in model_bench.GPT56_CANDIDATES.values())
    calls: list[tuple[str, str | None]] = []

    def fake_gen(_prompt, model, **kwargs):
        calls.append((model, kwargs.get("reasoning_effort")))
        usage = kwargs.get("on_usage")
        if usage:
            usage(model, 10, 2)
        return '[{"q":"Quel fichier ?","opts":[]}]', 0.01

    monkeypatch.setattr(model_bench, "gen_openrouter", fake_gen)
    out = tmp_path / "gpt56.json"
    model_bench.run(
        ["questions"], str(out), models={"openai/gpt-5.6-luna"},
        tasks_per_role=1, live_prices=False, profile="gpt56",
        reasoning_efforts=["high", "max"],
    )
    rows = json.loads(out.read_text())
    assert calls == [
        ("openai/gpt-5.6-luna", "high"),
        ("openai/gpt-5.6-luna", "max"),
    ]
    assert [row["reasoning_effort"] for row in rows] == ["high", "max"]
    assert all(row["tokens"] == {
        "input": 10, "output": 2, "reasoning": 0,
    } for row in rows)


def test_generation_scorer_rejects_malformed_connections_without_crashing():
    raw = '{"nodes":[{"name":"Start","type":"n8n-nodes-base.manualTrigger"}],'
    raw += '"connections":{"Start":{"main":["not-a-link"]}}}'
    score, note = model_bench.score_generation(raw, "")
    assert score < 60
    assert "malformée" in note
