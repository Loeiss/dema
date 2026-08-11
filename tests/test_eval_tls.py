"""Regression tests for the evaluation clients' shared TLS policy."""
from __future__ import annotations

import ast
import pathlib
import ssl
import sys


ROOT = pathlib.Path(__file__).parent.parent
EVAL = ROOT / "eval"
sys.path.insert(0, str(EVAL))

import tls_context  # noqa: E402


def test_verified_context_requires_certificate_and_hostname_validation():
    context = tls_context.verified_tls_context()

    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_certifi_bundle_is_preferred_when_available(monkeypatch):
    calls: list[dict] = []

    class Context:
        verify_mode = ssl.CERT_NONE
        check_hostname = False

    def create_default_context(**kwargs):
        calls.append(kwargs)
        return Context()

    monkeypatch.setattr(tls_context, "_certifi_ca_file", lambda: "/trusted/cacert.pem")
    monkeypatch.setattr(tls_context.ssl, "create_default_context", create_default_context)

    context = tls_context.verified_tls_context()

    assert calls == [{"purpose": ssl.Purpose.SERVER_AUTH,
                      "cafile": "/trusted/cacert.pem"}]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_system_store_is_used_when_certifi_is_unavailable(monkeypatch):
    calls: list[dict] = []

    class Context:
        verify_mode = ssl.CERT_NONE
        check_hostname = False

    def create_default_context(**kwargs):
        calls.append(kwargs)
        return Context()

    monkeypatch.setattr(tls_context, "_certifi_ca_file", lambda: None)
    monkeypatch.setattr(tls_context.ssl, "create_default_context", create_default_context)

    context = tls_context.verified_tls_context()

    assert calls == [{"purpose": ssl.Purpose.SERVER_AUTH}]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_eval_sources_never_construct_an_unverified_ssl_context():
    offenders: list[str] = []
    for path in EVAL.rglob("*.py"):
        tree = ast.parse(path.read_text(), filename=str(path))
        if any(
            isinstance(node, ast.Attribute)
            and node.attr == "_create_unverified_context"
            for node in ast.walk(tree)
        ):
            offenders.append(str(path.relative_to(ROOT)))

    assert offenders == []
