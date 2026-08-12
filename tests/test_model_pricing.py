from __future__ import annotations

import json
import pathlib
import stat
import sys

import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import model_pricing  # noqa: E402


def test_catalog_is_allowlisted_and_converted_to_per_million() -> None:
    payload = {"data": [
        {"id": "allowed/model", "pricing": {"prompt": "0.000001", "completion": "0.000004"}},
        {"id": "untrusted/model", "pricing": {"prompt": "0.9", "completion": "0.9"}},
    ]}
    assert model_pricing.parse_catalog(payload, {"allowed/model"}) == {
        "allowed/model": (1.0, 4.0),
    }


def test_invalid_or_free_price_does_not_override_reviewed_fallback() -> None:
    with pytest.raises(model_pricing.ModelPricingError):
        model_pricing.parse_catalog({"data": [{
            "id": "a", "pricing": {"prompt": "0", "completion": "0.000001"},
        }]}, {"a"})


def test_live_refresh_writes_private_cache(monkeypatch, tmp_path) -> None:
    payload = json.dumps({"data": [{
        "id": "a", "pricing": {"prompt": "0.0000005", "completion": "0.000003"},
    }]}).encode()

    class Response:
        status = 200
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def read(self, _limit): return payload

    monkeypatch.setattr(model_pricing.urllib.request, "urlopen", lambda *a, **k: Response())
    cache = tmp_path / "prices.json"
    prices, source = model_pricing.live_prices({"a": (9, 9)}, cache_path=cache)
    assert prices["a"] == (0.5, 3.0)
    assert source == "openrouter-live"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600


def test_network_failure_keeps_conservative_fallback(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(model_pricing.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(OSError()))
    prices, source = model_pricing.live_prices({"a": (2, 8)}, cache_path=tmp_path / "p.json")
    assert prices == {"a": (2, 8)}
    assert source == "reviewed-fallback"
