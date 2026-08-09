"""OAuth readiness must never expose secrets or claim a partial setup is live."""
from __future__ import annotations

import importlib.util
import pathlib
from urllib.parse import parse_qs, urlparse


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


def test_oauth_credential_types_map_to_their_consent_provider():
    oauth = _oauth()
    assert oauth.provider_for_credential("gmailOAuth2") == "google"
    assert oauth.provider_for_credential("notionOAuth2Api") == "notion"
    assert oauth.provider_for_credential("unknown") is None


def test_google_error_category_never_reflects_a_response_verbatim():
    oauth = _oauth()
    assert oauth._safe_google_error_category(b'{"error":"invalid_client"}') == "invalid_client"
    assert oauth._safe_google_error_category(b'{"error":"secret value leaked here"}') == "unknown"


def test_google_tls_context_keeps_certificate_verification_enabled():
    oauth = _oauth()
    assert oauth._google_tls_context().verify_mode.name == "CERT_REQUIRED"
