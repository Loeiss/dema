"""Experimental Muse role routing must stay isolated from production generation."""
from __future__ import annotations

import pathlib
import sys


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))
sys.path.insert(0, str(HERE / "site"))

import server  # noqa: E402


def test_muse_policy_does_not_change_full_graph_ladder():
    assert server._build_ladder(False, False, "muse_roles_v1") == server.BUILD_LADDER
    assert server._build_ladder(True, False, "muse_roles_v1") == [
        server.GLM,
        server.SONNET,
        server.KIMI_K3,
    ]


def test_muse_policy_routes_only_proven_specialist_roles():
    for role in ("plan", "code_repair", "config_repair", "critic"):
        assert server._role_model("muse_roles_v1", role, server.FLASH) == server.MUSE
    assert server._role_model("muse_roles_v1", "full_generation", server.FLASH) == server.FLASH
    assert server._role_model("current", "plan", server.FLASH) == server.FLASH


def test_code_gap_uses_muse_only_under_experimental_policy(monkeypatch):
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
    assert calls == [server.MUSE]

