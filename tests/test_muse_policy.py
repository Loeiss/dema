"""Experimental Muse role routing must stay isolated from production generation."""
from __future__ import annotations

import json
import pathlib
import sys
import urllib.request


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))
sys.path.insert(0, str(HERE / "site"))

import server  # noqa: E402


def test_deepseek_production_checkpoint_is_pinned_to_0731():
    assert server.FLASH == "deepseek/deepseek-v4-flash-0731"
    assert server.DSPRO == "deepseek/deepseek-v4-pro-0813"
    assert server.BUILD_LADDER[:2] == [server.FLASH, server.FLASH]


def test_muse_production_policy_uses_openrouter(monkeypatch):
    captured: dict = {}
    usages: list[tuple] = []

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter([
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                b'data: {"choices":[],"usage":{"prompt_tokens":10,'
                b'"completion_tokens":2}}\n',
                b'data: [DONE]\n',
            ])

    def fake_urlopen(req, **_kwargs):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data)
        captured["auth"] = req.get_header("Authorization")
        return FakeResponse()

    monkeypatch.setenv("OPENROUTER_API_KEY", "test-openrouter-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    raw = server._or_call(
        "répare ce nœud",
        server.MUSE,
        on_usage=lambda *args: usages.append(args),
    )

    assert raw == "ok"
    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert captured["body"]["model"] == "meta/muse-spark-1.2"
    assert captured["body"]["max_tokens"] == 16000
    assert captured["auth"] == "Bearer test-openrouter-key"
    assert usages == [(server.MUSE, 10, 2)]


def test_muse_contributor_direct_route_remains_available_for_later(monkeypatch):
    captured: dict = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def __iter__(self):
            return iter([
                b'data: {"choices":[{"delta":{"content":"ok"}}]}\n',
                b'data: [DONE]\n',
            ])

    def fake_urlopen(req, **_kwargs):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data)
        return FakeResponse()

    monkeypatch.setenv("MODEL_API_KEY", "test-meta-key")
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    assert server._or_call("test", server.MUSE_CONTRIBUTOR) == "ok"
    assert captured["url"] == "https://api.meta.ai/v1/chat/completions"
    assert captured["body"]["model"] == "muse-spark-1.2-contributor"
    assert captured["body"]["max_completion_tokens"] == 16000


def test_muse_contributor_missing_key_fails_before_network(monkeypatch):
    errors: list[str] = []
    monkeypatch.delenv("MODEL_API_KEY", raising=False)
    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("network called")),
    )
    assert server._or_call(
        "test", server.MUSE_CONTRIBUTOR, on_error=errors.append
    ) == ""
    assert errors == ["clé MODEL_API_KEY absente du fichier .env"]


def test_build_meter_records_role_model_provider_tokens_and_cost():
    job: dict = {}
    meter = server.BuildMeter(job)
    meter.usage("fix", "config_repair")(server.MUSE, 1000, 2000)

    assert job["costs"]["model_trace"] == [{
        "phase": "fix",
        "role": "config_repair",
        "model_id": "meta/muse-spark-1.2",
        "label": "Spécialiste (Muse via OpenRouter)",
        "provider": "openrouter",
        "input_tokens": 1000,
        "output_tokens": 2000,
        "usd_estimate": 0.00975,
    }]
    assert job["costs"]["provider_usd_estimate"] == 0.00975


def test_muse_policy_does_not_change_full_graph_ladder():
    assert server._build_ladder(False, False, "muse_roles_v1") == server.BUILD_LADDER
    assert server._build_ladder(True, False, "muse_roles_v1") == [
        server.GLM,
        server.SONNET,
        server.KIMI_K3,
    ]


def test_muse_policy_routes_only_proven_specialist_roles():
    assert server._role_model("muse_roles_v1", "config_repair", server.FLASH) == server.MUSE
    assert server._role_model("muse_roles_v1", "code_repair", server.DSPRO) == server.FLASH
    assert server._role_model("muse_roles_v1", "critic", server.FLASH) == server.DSPRO
    assert server._role_model("muse_roles_v1", "plan", server.FLASH, "hard") == server.DSPRO
    assert server._role_model("muse_roles_v1", "full_generation", server.FLASH) == server.FLASH
    assert server._role_model("current", "plan", server.FLASH, "medium") == server.FLASH


def test_code_gap_uses_flash_after_role_benchmark(monkeypatch):
    calls: list[str] = []

    def fake_gen(_prompt, model, **_kwargs):
        calls.append(model)
        return "const items = $input.all(); return items.map(i => ({json: i.json}));"

    monkeypatch.setattr(server, "_gen_capped", fake_gen)
    wf = {
        "nodes": [{
            "name": "Normaliser",
            "type": "n8n-nodes-base.code",
            "parameters": {"jsCode": "return [];"},
        }],
        "connections": {},
    }
    filled, changed = server._fill_config_gaps(
        wf,
        [{"node": "Normaliser", "msg": "le code ne traite pas les entrées"}],
        "Normalise les données",
        "",
        lambda _message: None,
        role_policy="muse_roles_v1",
    )
    assert (filled, changed) == (1, True)
    assert calls == [server.FLASH]
