from __future__ import annotations

import json
import pathlib
import stat
import sys

import pytest

from eval import benchmark_session


def test_local_session_refuses_remote_url(tmp_path) -> None:
    with pytest.raises(benchmark_session.BenchmarkSessionError, match="localhost"):
        benchmark_session.ensure_local_session(
            base_url="https://example.com", session_file=tmp_path / "cookie",
            env={"FLUXO_IDENTITY_DB": str(tmp_path / "identity.sqlite3")},
        )


def test_local_session_file_is_private_and_workspace_is_reused(tmp_path) -> None:
    db = tmp_path / "identity.sqlite3"
    env = {"FLUXO_IDENTITY_DB": str(db)}
    first_file = tmp_path / "first.cookie"
    second_file = tmp_path / "second.cookie"
    first = benchmark_session.ensure_local_session(
        base_url="http://127.0.0.1:8800", session_file=first_file, env=env,
        prefer_existing_identity=False,
    )
    second = benchmark_session.ensure_local_session(
        base_url="http://127.0.0.1:8800", session_file=second_file, env=env,
        prefer_existing_identity=True,
    )
    assert first["workspace_id"] == second["workspace_id"]
    assert second["reused_existing_identity"] == "true"
    assert stat.S_IMODE(first_file.stat().st_mode) == 0o600
    assert benchmark_session.load_cookie_header(
        first_file, base_url="http://localhost:8800",
    ).startswith("fluxo_session=")


def test_cookie_loader_refuses_loose_permissions_and_remote_send(tmp_path) -> None:
    cookie = tmp_path / "cookie"
    cookie.write_text("fluxo_session=opaque-token\n")
    cookie.chmod(0o644)
    with pytest.raises(benchmark_session.BenchmarkSessionError, match="permissions"):
        benchmark_session.load_cookie_header(cookie, base_url="http://127.0.0.1:8800")
    cookie.chmod(0o600)
    with pytest.raises(benchmark_session.BenchmarkSessionError, match="distance"):
        benchmark_session.load_cookie_header(cookie, base_url="https://fluxo.example")


def test_authenticated_account_uses_zero_cost_auth_me(monkeypatch, tmp_path) -> None:
    cookie = tmp_path / "cookie"
    cookie.write_text("fluxo_session=opaque-token\n")
    cookie.chmod(0o600)
    seen = {}

    class Response:
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def read(self):
            return json.dumps({
                "authenticated": True,
                "account": {"workspace_id": "ws-1", "user_id": "u-1"},
            }).encode()

    def fake_urlopen(request, timeout=0):
        seen["url"] = request.full_url
        seen["cookie"] = request.headers.get("Cookie")
        return Response()

    monkeypatch.setattr(benchmark_session.urllib.request, "urlopen", fake_urlopen)
    account = benchmark_session.authenticated_account(
        base_url="http://127.0.0.1:8800", session_file=cookie,
    )
    assert account["workspace_id"] == "ws-1"
    assert seen == {
        "url": "http://127.0.0.1:8800/api/auth/me",
        "cookie": "fluxo_session=opaque-token",
    }
