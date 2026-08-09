"""Security invariants for Fluxo server-side pilot identities."""
from __future__ import annotations

import importlib.util
import pathlib
import time

import pytest


ROOT = pathlib.Path(__file__).parent.parent


def _identity():
    spec = importlib.util.spec_from_file_location("fluxo_identity_test", ROOT / "site" / "identity.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _env(tmp_path):
    return {
        "FLUXO_IDENTITY_DB": str(tmp_path / "identity.sqlite3"),
        "FLUXO_OAUTH_GOOGLE_CLIENT_ID": "fluxo-client.apps.googleusercontent.com",
        "FLUXO_PUBLIC_BASE_URL": "https://app.fluxo.test",
    }


def _claims(url):
    assert "id_token=" in url
    return {"aud": "fluxo-client.apps.googleusercontent.com", "iss": "https://accounts.google.com",
            "email_verified": "true", "email": "owner@example.test", "name": "Owner",
            "exp": str(int(time.time()) + 300)}


def test_google_login_creates_server_workspace_and_opaque_session(tmp_path):
    identity = _identity()
    token, profile = identity.login_google("valid-google-id-token", _env(tmp_path), local_request=True, fetch=_claims)

    assert profile["email"] == "owner@example.test"
    assert token not in (tmp_path / "identity.sqlite3").read_bytes().decode("latin1")
    assert identity.current_session(token, _env(tmp_path))["workspace_id"] == profile["workspace_id"]
    cookie = identity.session_cookie(token, _env(tmp_path))
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Secure" in cookie


def test_cookie_can_be_explicitly_insecure_for_localhost(tmp_path):
    """The local HTTP pilot must not receive a cookie browsers will reject."""
    identity = _identity()
    cookie = identity.session_cookie("token", _env(tmp_path), secure=False)
    expired = identity.expired_session_cookie(_env(tmp_path), secure=False)

    assert "; Secure" not in cookie
    assert "; Secure" not in expired


def test_public_google_signup_is_closed_without_explicit_opt_in(tmp_path):
    identity = _identity()
    with pytest.raises(identity.IdentityError, match="inscriptions"):
        identity.login_google("valid-google-id-token", _env(tmp_path), local_request=False, fetch=_claims)


def test_google_identity_rejects_wrong_client_and_logout_revokes_only_session(tmp_path):
    identity = _identity()
    env = _env(tmp_path)
    bad = lambda url: {**_claims(url), "aud": "another-client"}
    with pytest.raises(identity.IdentityError, match="n'appartient pas"):
        identity.login_google("valid-google-id-token", env, local_request=True, fetch=bad)

    token, _ = identity.login_google("valid-google-id-token", env, local_request=True, fetch=_claims)
    assert identity.current_session(token, env)
    identity.logout(token, env)
    assert identity.current_session(token, env) is None
