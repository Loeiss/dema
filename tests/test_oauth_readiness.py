"""OAuth readiness must never expose secrets or claim a partial setup is live."""
from __future__ import annotations

import importlib.util
import pathlib
from urllib.parse import parse_qs, urlparse

import pytest


ROOT = pathlib.Path(__file__).parent.parent


def _oauth():
    spec = importlib.util.spec_from_file_location("oauth_readiness", ROOT / "site" / "oauth.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _google_env(oauth, *, redirect="http://localhost:8800/api/oauth/google/callback"):
    return {
        "FLUXO_OAUTH_GOOGLE_CLIENT_ID": "public-id",
        "FLUXO_OAUTH_GOOGLE_CLIENT_SECRET": "secret-must-not-leak",
        "FLUXO_OAUTH_GOOGLE_REDIRECT_URI": redirect,
        "FLUXO_OAUTH_TOKEN_ENCRYPTION_KEY": oauth.Fernet.generate_key().decode("ascii"),
    }


def test_oauth_requires_callback_and_encryption_before_claiming_ready():
    oauth = _oauth()
    partial = oauth.public_oauth_status({
        "FLUXO_OAUTH_GOOGLE_CLIENT_ID": "public-id",
        "FLUXO_OAUTH_GOOGLE_CLIENT_SECRET": "secret-must-not-leak",
    })
    google = next(row for row in partial["providers"] if row["provider"] == "google")
    assert google == {"provider": "google", "label": "Google", "ready": False,
                      "mode": "n8n_credential"}
    assert "secret-must-not-leak" not in str(partial)

    ready = oauth.public_oauth_status(_google_env(oauth))
    assert next(row for row in ready["providers"] if row["provider"] == "google")["mode"] \
        == "fluxo_direct"
    assert ready["google_workspace_connected"] is False


def test_google_local_pilot_exchanges_once_and_stores_only_encrypted_token(tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_local_pilot(env, tmp_path)
    query = {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}
    assert query["redirect_uri"] == env["FLUXO_OAUTH_GOOGLE_REDIRECT_URI"]
    assert query["state"]

    monkeypatch.setattr(oauth, "_exchange_google_code", lambda code, values: {
        "access_token": "secret-access-token", "refresh_token": "secret-refresh-token",
    })
    # State is durable, so a freshly loaded callback would accept the same
    # authorization after a normal server restart.
    assert (tmp_path / "oauth_google_pending_states.json").exists()
    oauth.complete_google_local_pilot({"state": query["state"], "code": "google-code"},
                                      env, tmp_path)

    stored = (tmp_path / "oauth_google_local_pilot.json").read_text(encoding="utf-8")
    assert "secret-access-token" not in stored
    assert oauth.google_local_pilot_connected(tmp_path) is True

    try:
        oauth.complete_google_local_pilot({"state": query["state"], "code": "again"}, env, tmp_path)
    except oauth.OAuthConfigurationError:
        pass
    else:  # pragma: no cover - security invariant
        raise AssertionError("OAuth state must be one-time use")


def test_google_login_uses_minimal_scopes_and_never_persists_provider_tokens(
        tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_login(env, tmp_path)
    query = {key: values[0] for key, values in parse_qs(urlparse(url).query).items()}

    assert set(query["scope"].split()) == {"openid", "email", "profile"}
    assert query["prompt"] == "select_account"
    assert "access_type" not in query
    assert oauth.google_callback_owner({"state": query["state"]}, tmp_path) == "login"

    monkeypatch.setattr(oauth, "_exchange_google_code", lambda code, values: {
        "access_token": "transient-access-token",
        "id_token": "signed-google-id-token",
    })
    assert oauth.complete_google_login(
        {"state": query["state"], "code": "google-code"}, env, tmp_path,
    ) == "signed-google-id-token"
    assert not (tmp_path / "oauth_google_local_pilot.json").exists()
    assert not (tmp_path / "oauth_google_workspace_connections.json").exists()
    pending = (tmp_path / "oauth_google_pending_states.json").read_text(encoding="utf-8")
    assert query["state"] not in pending
    assert "transient-access-token" not in pending

    with pytest.raises(oauth.OAuthConfigurationError):
        oauth.complete_google_login(
            {"state": query["state"], "code": "again"}, env, tmp_path,
        )


def test_oauth_credential_types_map_to_their_consent_provider():
    oauth = _oauth()
    assert oauth.provider_for_credential("gmailOAuth2") == "google"
    assert oauth.provider_for_credential("notionOAuth2Api") == "notion"
    assert oauth.provider_for_credential("unknown") is None


def test_google_workspace_connection_is_bound_to_server_workspace(tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_workspace_connection("workspace-1", env, tmp_path)
    from urllib.parse import parse_qs, urlparse
    query = parse_qs(urlparse(url).query)
    monkeypatch.setattr(oauth, "_exchange_google_code", lambda code, values: {
        "access_token": "access", "refresh_token": "refresh", "expires_in": 3600,
    })
    assert oauth.complete_google_workspace_connection(
        {"state": query["state"][0], "code": "google-code"},
        expected_workspace_id="workspace-1", env=env, data_dir=tmp_path,
    ) == "workspace-1"
    assert oauth.google_workspace_connected("workspace-1", tmp_path)
    status = oauth.public_oauth_status(env, workspace_id="workspace-1", data_dir=tmp_path)
    assert status["google_workspace_connected"] is True
    assert "workspace-1" not in str(status)
    saved = (tmp_path / "oauth_google_workspace_connections.json").read_text(encoding="utf-8")
    assert "access" not in saved and "refresh" not in saved


def test_google_error_category_never_reflects_a_response_verbatim():
    oauth = _oauth()
    assert oauth._safe_google_error_category(b'{"error":"invalid_client"}') == "invalid_client"
    assert oauth._safe_google_error_category(b'{"error":"secret value leaked here"}') == "unknown"


def test_google_tls_context_keeps_certificate_verification_enabled():
    oauth = _oauth()
    assert oauth._google_tls_context().verify_mode.name == "CERT_REQUIRED"


def test_workspace_callback_rejects_cross_tenant_before_exchange_and_consumes_state(
        tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_workspace_connection("workspace-a", env, tmp_path)
    state = parse_qs(urlparse(url).query)["state"][0]
    exchanges: list[str] = []

    def exchange(code, _values):
        exchanges.append(code)
        return {"access_token": "must-not-be-written", "refresh_token": "refresh"}

    monkeypatch.setattr(oauth, "_exchange_google_code", exchange)

    try:
        oauth.complete_google_workspace_connection(
            {"state": state, "code": "stolen-code"},
            expected_workspace_id="workspace-b", env=env, data_dir=tmp_path,
        )
    except oauth.OAuthConfigurationError:
        pass
    else:  # pragma: no cover - security invariant
        raise AssertionError("A state from another workspace must be rejected")

    assert exchanges == []
    assert not (tmp_path / "oauth_google_workspace_connections.json").exists()
    assert state not in (tmp_path / "oauth_google_pending_states.json").read_text()

    # A rejected state is one-time: changing to the legitimate session cannot
    # replay the same callback URL.
    try:
        oauth.complete_google_workspace_connection(
            {"state": state, "code": "stolen-code"},
            expected_workspace_id="workspace-a", env=env, data_dir=tmp_path,
        )
    except oauth.OAuthConfigurationError:
        pass
    else:  # pragma: no cover - security invariant
        raise AssertionError("A rejected OAuth state must remain consumed")
    assert exchanges == []


def test_workspace_callback_without_session_workspace_writes_no_token(tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_workspace_connection("workspace-a", env, tmp_path)
    state = parse_qs(urlparse(url).query)["state"][0]
    exchanges: list[str] = []
    monkeypatch.setattr(
        oauth, "_exchange_google_code",
        lambda code, _values: exchanges.append(code) or {"access_token": "secret"},
    )

    try:
        oauth.complete_google_workspace_connection(
            {"state": state, "code": "google-code"},
            expected_workspace_id="", env=env, data_dir=tmp_path,
        )
    except oauth.OAuthConfigurationError:
        pass
    else:  # pragma: no cover - security invariant
        raise AssertionError("The workspace callback must require a session workspace")

    assert exchanges == []
    assert not (tmp_path / "oauth_google_workspace_connections.json").exists()
    assert state not in (tmp_path / "oauth_google_pending_states.json").read_text()


def test_workspace_callback_cannot_consume_a_local_pilot_state(tmp_path, monkeypatch):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_local_pilot(env, tmp_path)
    state = parse_qs(urlparse(url).query)["state"][0]
    exchanges: list[str] = []
    monkeypatch.setattr(
        oauth, "_exchange_google_code",
        lambda code, _values: exchanges.append(code) or {"access_token": "secret"},
    )

    try:
        oauth.complete_google_workspace_connection(
            {"state": state, "code": "google-code"},
            expected_workspace_id="workspace-a", env=env, data_dir=tmp_path,
        )
    except oauth.OAuthConfigurationError:
        pass
    else:  # pragma: no cover - security invariant
        raise AssertionError("A local-pilot state must not bind a workspace token")

    assert exchanges == []
    assert not (tmp_path / "oauth_google_workspace_connections.json").exists()


@pytest.mark.parametrize("provider_result", [
    {"error": "access_denied"},
    {},
])
def test_workspace_callback_error_or_missing_code_still_consumes_state(
        tmp_path, monkeypatch, provider_result):
    oauth = _oauth()
    env = _google_env(oauth)
    url = oauth.begin_google_workspace_connection("workspace-a", env, tmp_path)
    state = parse_qs(urlparse(url).query)["state"][0]
    exchanges: list[str] = []
    monkeypatch.setattr(
        oauth, "_exchange_google_code",
        lambda code, _values: exchanges.append(code) or {"access_token": "secret"},
    )

    callback = {"state": state, **provider_result}
    with pytest.raises(oauth.OAuthConfigurationError):
        oauth.complete_google_workspace_connection(
            callback, expected_workspace_id="workspace-a", env=env, data_dir=tmp_path,
        )

    assert exchanges == []
    assert state not in (tmp_path / "oauth_google_pending_states.json").read_text()
    assert not (tmp_path / "oauth_google_workspace_connections.json").exists()
