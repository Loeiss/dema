"""HTTP boundary tests: OAuth is bound to a server session, never localStorage."""
from __future__ import annotations

import importlib.util
import json
import pathlib
import threading
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler, urlopen


ROOT = pathlib.Path(__file__).parent.parent


def _server():
    spec = importlib.util.spec_from_file_location("srv_identity_http", ROOT / "site" / "server.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None


def test_google_login_sets_httponly_cookie_and_oauth_uses_its_workspace(monkeypatch):
    srv = _server()
    profile = {"user_id": "user-1", "workspace_id": "workspace-1",
               "email": "owner@example.test", "name": "Owner"}
    captured = {}
    monkeypatch.setattr(srv, "login_google", lambda *_a, **_kw: ("opaque-token", profile))
    monkeypatch.setattr(srv, "current_session", lambda token: profile if token == "opaque-token" else None)
    def begin(workspace_id):
        captured["workspace_id"] = workspace_id
        return "https://accounts.google.com/consent"
    monkeypatch.setattr(srv, "begin_google_workspace_connection", begin)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{httpd.server_port}"
    try:
        req = Request(f"{base}/api/auth/google", data=json.dumps({"credential": "id-token"}).encode(),
                      method="POST", headers={"Content-Type": "application/json"})
        with urlopen(req, timeout=5) as response:  # nosec B310: loopback test server
            cookie = response.headers["Set-Cookie"]
            assert "HttpOnly" in cookie and "SameSite=Lax" in cookie
            assert json.loads(response.read())["account"]["workspace_id"] == "workspace-1"
        opener = build_opener(_NoRedirect())
        req = Request(f"{base}/api/oauth/google/start", headers={"Cookie": cookie.split(";", 1)[0]})
        try:
            opener.open(req, timeout=5)
        except HTTPError as response:
            assert response.code == 302
            assert response.headers["Location"] == "https://accounts.google.com/consent"
        assert captured["workspace_id"] == "workspace-1"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_private_api_and_job_lookup_are_workspace_scoped():
    srv = _server()
    srv.JOBS["workspace-job"] = {"workspace_id": "workspace-a", "done": False}
    try:
        assert srv._workspace_job("workspace-job", "workspace-a") is not None
        assert srv._workspace_job("workspace-job", "workspace-b") is None

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), srv.H)
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        try:
            req = Request(f"http://127.0.0.1:{httpd.server_port}/api/profile", data=b"{}",
                          method="POST", headers={"Content-Type": "application/json"})
            try:
                urlopen(req, timeout=5)  # nosec B310: loopback test server
            except HTTPError as response:
                assert response.code == 401
                assert "connexion Fluxo requise" in response.read().decode()
        finally:
            httpd.shutdown()
            httpd.server_close()
    finally:
        srv.JOBS.pop("workspace-job", None)
