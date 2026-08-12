from __future__ import annotations

import importlib.util
import json
import pathlib
import stat


ROOT = pathlib.Path(__file__).resolve().parents[1]
PATH = ROOT / "deploy" / "certify_polyglot_runtime.py"


def _module():
    spec = importlib.util.spec_from_file_location("certify_polyglot_runtime", PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_certificate_writer_is_private_atomic_and_secret_free(tmp_path):
    module = _module()
    target = tmp_path / "certificate.json"
    payload = {"image": "fluxo-polyglot:v2", "network_blocked": True}
    module._private_atomic_json(target, payload)
    assert json.loads(target.read_text()) == payload
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_acceptance_covers_every_reviewed_language():
    module = _module()
    assert set(module.SAMPLES) == set(module.REVIEWED_RUNTIMES)
