"""Regression tests for the public HTTP server security boundaries."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import ssl
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location(
        "srv_security_http", ROOT / "site" / "server.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_static_resolver_blocks_traversal_and_symlink_escape(monkeypatch, tmp_path):
    srv = _server()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("safe")
    secret = tmp_path / "secret.txt"
    secret.write_text("never serve this")
    (site / "escape.txt").symlink_to(secret)
    monkeypatch.setattr(srv, "SITE", site)

    assert srv._static_file("/index.html") == site / "index.html"
    assert srv._static_file("/../secret.txt") is None
    assert srv._static_file("/%2e%2e/secret.txt") is None
    assert srv._static_file("/escape.txt") is None
    assert srv._static_file("/bad%00name") is None


def test_static_http_route_fails_closed_on_encoded_traversal(monkeypatch, tmp_path):
    srv = _server()
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("safe")
    (tmp_path / "secret.txt").write_text("never serve this")
    monkeypatch.setattr(srv, "SITE", site)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_port}/%2e%2e/secret.txt"
        try:
            urlopen(url, timeout=5)  # nosec B310: loopback test server
        except HTTPError as response:
            assert response.code == 404
            assert response.read() == b"Not found"
        else:  # pragma: no cover - explicit security failure message
            raise AssertionError("directory traversal unexpectedly returned a file")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_product_tls_context_always_verifies_certificates():
    srv = _server()
    context = srv._verified_tls_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True

    forbidden = "_create_" + "unverified_context"
    product_sources = "\n".join(
        path.read_text() for path in (ROOT / "site").rglob("*.py")
    )
    assert forbidden not in product_sources


def test_client_ip_ignores_spoofed_forwarding_from_untrusted_peer(monkeypatch):
    srv = _server()
    monkeypatch.delenv("FLUXO_TRUSTED_PROXIES", raising=False)

    assert srv._safe_client_ip("203.0.113.10", "198.51.100.2") == "203.0.113.10"
    assert srv._safe_client_ip(
        "127.0.0.1", "invalid, 198.51.100.2, 2001:db8::7"
    ) == "2001:db8::7"


def test_client_ip_accepts_only_explicit_proxy_networks_and_last_valid_ip(monkeypatch):
    srv = _server()
    monkeypatch.setenv(
        "FLUXO_TRUSTED_PROXIES", "10.20.0.0/16, 2001:db8:abcd::/48, not-a-network"
    )

    assert srv._safe_client_ip(
        "10.20.1.8", "198.51.100.4, garbage, 203.0.113.9"
    ) == "203.0.113.9"
    assert srv._safe_client_ip("10.21.1.8", "198.51.100.4") == "10.21.1.8"
    assert srv._safe_client_ip("not-an-ip", "198.51.100.4") == "unknown"


def test_setup_guides_no_longer_use_shared_workflow_files():
    """The build path calls the deterministic library and stores no customer copy."""
    source = (ROOT / "site" / "server.py").read_text()
    assert "pm_fast.json" not in source
    assert "pm_repair.json" not in source
    assert "pm_mod.json" not in source

    srv = _server()
    workflow = {"name": "Workspace A", "nodes": []}
    before = set((ROOT / "eval" / "outputs").glob("**/pm_*.json"))
    rendered = srv.build_guide(workflow)
    assert "Workspace A" in rendered
    assert set((ROOT / "eval" / "outputs").glob("**/pm_*.json")) == before


@pytest.mark.parametrize("url", [
    "http://public.example.test",
    "https://127.0.0.1:5678",
    "https://[::1]:5678",
    "https://169.254.169.254/latest/meta-data",
    "https://service.internal",
    "https://user:password@example.com",
])
def test_byo_n8n_rejects_non_https_private_and_credentialed_origins(monkeypatch, url):
    srv = _server()
    monkeypatch.setattr(
        srv, "_open_n8n_no_redirect",
        lambda *_args, **_kwargs: pytest.fail("a rejected destination reached the network"),
    )
    status, payload = srv.n8n_api(url, "client-key", "GET", "/workflows?limit=1")
    assert status == 0
    assert "refus" in payload["message"]


def test_byo_n8n_rejects_dns_resolving_to_private_or_mixed_addresses(monkeypatch):
    srv = _server()

    def private_dns(*_args, **_kwargs):
        return [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("10.0.0.8", 443)),
        ]

    monkeypatch.setattr("socket.getaddrinfo", private_dns)
    monkeypatch.setattr(
        srv, "_open_n8n_no_redirect",
        lambda *_args, **_kwargs: pytest.fail("mixed DNS reached the network"),
    )
    status, _payload = srv.n8n_api(
        "https://n8n.example.test", "client-key", "GET", "/workflows?limit=1"
    )
    assert status == 0


@pytest.mark.parametrize("path", [
    "/workflows/../../credentials",
    "/workflows/id?redirect=http://127.0.0.1",
    "/executions?id=1",
    "/credentials/id/extra",
    "//attacker.example/api/v1/workflows",
])
def test_n8n_api_rejects_path_and_identifier_injection(monkeypatch, path):
    srv = _server()
    monkeypatch.setattr(
        "socket.getaddrinfo",
        lambda *_args, **_kwargs: [(2, 1, 6, "", ("93.184.216.34", 443))],
    )
    monkeypatch.setattr(
        srv, "_open_n8n_no_redirect",
        lambda *_args, **_kwargs: pytest.fail("an invalid API path reached the network"),
    )
    status, _payload = srv.n8n_api(
        "https://n8n.example.test", "client-key", "GET", path
    )
    assert status == 0


def test_private_n8n_requires_exact_server_owned_url_and_secret(monkeypatch):
    srv = _server()
    monkeypatch.setenv("FLUXO_ALLOW_PRIVATE_N8N", "1")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_URL", "http://n8n.internal:5678/home/workflows")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_API_KEY", "server-only-key")

    assert srv._private_n8n_pair_allowed(
        "http://n8n.internal:5678", "server-only-key"
    ) is True
    assert srv._private_n8n_pair_allowed(
        "http://n8n.internal:5678", "wrong-key"
    ) is False
    assert srv._private_n8n_pair_allowed(
        "http://other.internal:5678", "server-only-key"
    ) is False


def test_managed_private_deploy_has_no_post_effect_editor_failure(monkeypatch):
    srv = _server()
    monkeypatch.setenv("FLUXO_ALLOW_PRIVATE_N8N", "1")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_URL", "http://n8n.internal:5678")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_API_KEY", "server-only-key")
    monkeypatch.setattr(srv, "_deterministic_reheal", lambda _wf: 0)
    monkeypatch.setattr(
        srv, "bind_managed_workspace_credentials",
        lambda *_args, **_kwargs: {"ok": True, "actions": [], "missing": []},
    )
    calls = []

    def api(_url, _key, method, path, _body=None):
        calls.append((method, path))
        if method == "GET":
            return 200, {"data": []}
        if method == "POST" and path == "/workflows":
            return 201, {"id": "wf-private"}
        return 200, {}

    monkeypatch.setattr(srv, "n8n_api", api)
    result = srv.deploy_to_n8n(
        "http://n8n.internal:5678", "server-only-key",
        {"name": "Managed", "nodes": [], "connections": {}},
        managed_workspace_id="workspace-1",
    )

    assert result["ok"] is True and result["active"] is True
    assert result["id"] == "wf-private"
    assert "editor" not in result
    assert ("POST", "/workflows/wf-private/activate") in calls


def test_private_n8n_update_computes_editor_before_the_write(monkeypatch, tmp_path):
    srv = _server()
    monkeypatch.setenv("FLUXO_ALLOW_PRIVATE_N8N", "1")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_URL", "http://n8n.internal:5678")
    monkeypatch.setenv("FLUXO_MANAGED_N8N_API_KEY", "server-only-key")
    monkeypatch.setenv("FLUXO_IDENTITY_DB", str(tmp_path / "identity.sqlite3"))
    monkeypatch.setattr(srv, "_deterministic_reheal", lambda _wf: 0)
    monkeypatch.setattr(srv, "_client_cred_index", lambda *_args: {})
    monkeypatch.setattr(srv, "_fix_service_substitution", lambda *_args: 0)
    monkeypatch.setattr(srv, "reconcile_credentials", lambda *_args: [])
    writes = []

    def api(_url, _key, method, path, _body=None):
        if method == "PUT":
            writes.append(path)
        return 200, {}

    monkeypatch.setattr(srv, "n8n_api", api)
    httpd, base, cookie = _authenticated_server(srv, monkeypatch)
    try:
        request = Request(
            f"{base}/api/n8n-update", method="POST",
            data=json.dumps({
                "n8n_url": "http://n8n.internal:5678",
                "api_key": "server-only-key",
                "id": "wf-private",
                "workflow": {"name": "Updated", "nodes": [], "connections": {}},
            }).encode(),
            headers={"Content-Type": "application/json", **cookie},
        )
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["ok"] is True
        assert payload["editor"] == "http://n8n.internal:5678/workflow/wf-private"
        assert writes == ["/workflows/wf-private"]
    finally:
        httpd.shutdown()
        httpd.server_close()


def _authenticated_server(srv, monkeypatch, workspace="workspace-1"):
    profile = {
        "user_id": "user-1", "workspace_id": workspace,
        "email": "owner@example.test", "name": "Owner",
    }
    monkeypatch.setattr(
        srv, "current_session", lambda token: profile if token == "session-token" else None
    )
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_port}", {
        "Cookie": f"{srv.SESSION_COOKIE}=session-token"
    }


def test_google_callback_requires_session_and_passes_its_workspace(monkeypatch):
    srv = _server()
    calls = []
    monkeypatch.setattr(
        srv, "complete_google_workspace_connection",
        lambda query, *, expected_workspace_id: calls.append((query, expected_workspace_id)),
    )
    httpd, base, cookie = _authenticated_server(srv, monkeypatch)
    try:
        with pytest.raises(HTTPError) as unauthenticated:
            urlopen(f"{base}/api/oauth/google/callback?state=s&code=c", timeout=5)
        assert unauthenticated.value.code == 401
        assert calls == []

        request = Request(
            f"{base}/api/oauth/google/callback?state=s&code=c", headers=cookie
        )
        with urlopen(request, timeout=5) as response:
            assert response.status == 200
        assert calls == [({"state": "s", "code": "c"}, "workspace-1")]
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_transcription_refuses_zero_balance_before_provider(monkeypatch, tmp_path):
    srv = _server()
    monkeypatch.setenv("FLUXO_IDENTITY_DB", str(tmp_path / "identity.sqlite3"))
    monkeypatch.setenv("FLUXO_MONTHLY_CREDITS", "0")
    provider_calls = []
    monkeypatch.setattr(
        srv, "_transcribe",
        lambda *_args, **_kwargs: provider_calls.append(True) or ("text", None),
    )
    httpd, base, cookie = _authenticated_server(srv, monkeypatch)
    try:
        request = Request(
            f"{base}/api/transcribe?lang=fr", data=b"audio", method="POST",
            headers={"Content-Type": "audio/webm", **cookie},
        )
        with pytest.raises(HTTPError) as failure:
            urlopen(request, timeout=5)
        assert failure.value.code == 402
        assert json.loads(failure.value.read())["error"] == "credits_insuffisants"
        assert provider_calls == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_transcription_settles_fixed_server_charge_and_returns_balance(monkeypatch, tmp_path):
    srv = _server()
    monkeypatch.setenv("FLUXO_IDENTITY_DB", str(tmp_path / "identity.sqlite3"))
    monkeypatch.setenv("FLUXO_MONTHLY_CREDITS", "100")
    monkeypatch.setenv("FLUXO_TRANSCRIBE_CREDITS", "20")
    monkeypatch.setenv("GROQ_API_KEY", "configured")
    monkeypatch.setattr(srv, "_transcribe", lambda *_args, **_kwargs: ("bonjour", None))
    httpd, base, cookie = _authenticated_server(srv, monkeypatch)
    try:
        request = Request(
            f"{base}/api/transcribe?lang=fr", data=b"audio", method="POST",
            headers={"Content-Type": "audio/webm", **cookie},
        )
        with urlopen(request, timeout=5) as response:
            payload = json.loads(response.read())
        assert payload["text"] == "bonjour"
        assert payload["billing_status"]["spent"] == 20
        assert payload["billing_status"]["available"] == 80
        assert srv.credit_status("workspace-1")["spent"] == 20
    finally:
        httpd.shutdown()
        httpd.server_close()
