"""Verified, cached OpenRouter prices with conservative offline fallbacks.

The public catalogue is configuration, never an execution authority.  Fetching
it cannot select a model or increase a budget.  Callers provide the exact model
allow-list and their reviewed fallback prices; this module only refreshes the
USD-per-million figures for those identifiers.
"""
from __future__ import annotations

import json
import os
import pathlib
import ssl
import tempfile
import time
from typing import Mapping
import urllib.request


CATALOG_URL = "https://openrouter.ai/api/v1/models"
DEFAULT_TTL_SECONDS = 6 * 60 * 60


class ModelPricingError(RuntimeError):
    """Raised when a catalogue or cache violates the pricing contract."""


def _tls_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover - system trust store fallback
        return ssl.create_default_context()


def _price(value: object) -> float:
    try:
        result = float(str(value)) * 1_000_000
    except (TypeError, ValueError) as exc:
        raise ModelPricingError("prix fournisseur invalide") from exc
    if not 0 < result <= 1_000:
        raise ModelPricingError("prix fournisseur hors limites")
    return result


def parse_catalog(payload: object, allowed_models: set[str]) -> dict[str, tuple[float, float]]:
    """Extract exact allow-listed input/output prices from the public payload."""
    if not isinstance(payload, Mapping) or not isinstance(payload.get("data"), list):
        raise ModelPricingError("catalogue OpenRouter invalide")
    found: dict[str, tuple[float, float]] = {}
    for row in payload["data"]:
        if not isinstance(row, Mapping):
            continue
        model = str(row.get("id") or "")
        if model not in allowed_models:
            continue
        pricing = row.get("pricing")
        if not isinstance(pricing, Mapping):
            continue
        found[model] = (_price(pricing.get("prompt")), _price(pricing.get("completion")))
    return found


def _atomic_private_write(path: pathlib.Path, payload: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, raw = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = pathlib.Path(raw)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=True, separators=(",", ":"))
        os.replace(tmp, path)
        path.chmod(0o600)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _read_cache(path: pathlib.Path, allowed_models: set[str], ttl_seconds: int) -> dict[str, tuple[float, float]]:
    if path.is_symlink() or not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(payload.get("fetched_at") or 0) > ttl_seconds:
            return {}
        rows = payload.get("prices") or {}
        result = {}
        for model, values in rows.items():
            if model in allowed_models and isinstance(values, list) and len(values) == 2:
                pin, pout = (float(values[0]), float(values[1]))
                if 0 < pin <= 1_000 and 0 < pout <= 1_000:
                    result[model] = (pin, pout)
        return result
    except (OSError, TypeError, ValueError, json.JSONDecodeError):
        return {}


def live_prices(
    fallbacks: Mapping[str, tuple[float, float]],
    *,
    cache_path: pathlib.Path,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
    timeout_seconds: float = 12.0,
) -> tuple[dict[str, tuple[float, float]], str]:
    """Return reviewed fallbacks overlaid with cached or freshly verified prices."""
    allowed = set(fallbacks)
    cached = _read_cache(cache_path, allowed, ttl_seconds)
    if cached:
        return {**fallbacks, **cached}, "openrouter-cache"
    request = urllib.request.Request(
        CATALOG_URL,
        headers={"Accept": "application/json", "User-Agent": "Fluxo-Pricing/1.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds, context=_tls_context()) as response:
            if response.status != 200:
                raise ModelPricingError("catalogue OpenRouter indisponible")
            payload = json.loads(response.read(8 * 1024 * 1024))
        refreshed = parse_catalog(payload, allowed)
        if refreshed:
            _atomic_private_write(cache_path, {
                "version": 1,
                "fetched_at": int(time.time()),
                "prices": {key: list(value) for key, value in sorted(refreshed.items())},
            })
            return {**fallbacks, **refreshed}, "openrouter-live"
    except (OSError, ValueError, json.JSONDecodeError, ModelPricingError):
        pass
    return dict(fallbacks), "reviewed-fallback"
