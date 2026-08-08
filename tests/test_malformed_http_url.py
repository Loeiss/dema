"""Regression tests for fake HTTP origins produced for tenant-specific services."""
from __future__ import annotations

import pathlib
import sys
import time


HERE = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(HERE / "eval"))
sys.path.insert(0, str(HERE / "site"))

from prod_lint import lint  # noqa: E402
import server  # noqa: E402


def test_missing_origin_is_blocked_and_never_invented(monkeypatch):
    """A Shopify node must not retain or regenerate ``https:///admin/...``."""
    wf = {"nodes": [{
        "name": "Fetch Shopify order",
        "type": "n8n-nodes-base.httpRequest",
        "parameters": {"url": "https:///admin/api/2023-07/orders.json"},
    }], "connections": {}}

    issues = lint(wf)
    assert any(x["sev"] == "haut" and x["cls"] == "config" for x in issues)
    assert server._clear_malformed_http_origins(wf) == 1
    assert wf["nodes"][0]["parameters"]["url"] == ""
    assert server._clear_malformed_http_origins(wf) == 0  # idempotent
    assert server._needs_client_domain(wf["nodes"][0])
    assert not server._malformed_http_origin("https://shop.example.com/admin/api")

    generated = []
    monkeypatch.setattr(server, "_gen_capped", lambda *args, **kwargs: generated.append(args) or "{}")
    filled, changed = server._fill_config_gaps(
        wf,
        [{"node": "Fetch Shopify order", "msg": "adresse à interroger manquante"}],
        "Récupère les commandes Shopify", "", lambda _msg: None,
    )
    assert (filled, changed) == (0, False)
    assert generated == []


def test_expensive_generation_timeout_escalates_instead_of_repeating_provider():
    """A costly full-workflow timeout must hand off to the next ladder model."""
    assert server._generation_attempts(server.FLASH) == 2
    assert server._generation_attempts(server.GLM) == 1
    assert server._generation_attempts(server.SONNET) == 1


def test_generation_cap_uses_remaining_build_budget():
    cap = server._generation_cap(time.time() + 5)
    assert 0 < cap <= 5
    assert server._generation_cap(None) == 450


def test_generation_timeout_keeps_parseable_partial(monkeypatch):
    """A delayed provider footer must not erase a complete workflow already streamed."""
    partial = ('{"nodes":[{"name":"Start",'
               '"type":"n8n-nodes-base.manualTrigger"}],"connections":{}}')

    def fake_call(_prompt, _model, **kwargs):
        cancelled = kwargs["should_cancel"]
        while not cancelled():
            time.sleep(0.001)
        return partial

    monkeypatch.setattr(server, "_or_call", fake_call)
    assert server._gen_capped("prompt", server.FLASH, cap=0.01) == partial
