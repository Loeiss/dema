"""OAuth readiness must never expose secrets or claim a partial setup is live."""
from __future__ import annotations

import importlib.util
import pathlib


ROOT = pathlib.Path(__file__).parent.parent


def _oauth():
    spec = importlib.util.spec_from_file_location("oauth_readiness", ROOT / "site" / "oauth.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_oauth_requires_https_url_and_both_server_side_values():
    oauth = _oauth()
    partial = oauth.public_oauth_status({
        "FLUXO_PUBLIC_BASE_URL": "http://localhost:8800",
        "FLUXO_OAUTH_GOOGLE_CLIENT_ID": "public-id",
        "FLUXO_OAUTH_GOOGLE_CLIENT_SECRET": "secret-must-not-leak",
    })
    google = next(row for row in partial["providers"] if row["provider"] == "google")
    assert google == {"provider": "google", "label": "Google", "ready": False,
                      "mode": "n8n_credential"}
    assert "secret-must-not-leak" not in str(partial)

    ready = oauth.public_oauth_status({
        "FLUXO_PUBLIC_BASE_URL": "https://app.example.test",
        "FLUXO_OAUTH_GOOGLE_CLIENT_ID": "id",
        "FLUXO_OAUTH_GOOGLE_CLIENT_SECRET": "secret",
    })
    assert next(row for row in ready["providers"] if row["provider"] == "google")["mode"] \
        == "fluxo_direct"


def test_oauth_credential_types_map_to_their_consent_provider():
    oauth = _oauth()
    assert oauth.provider_for_credential("gmailOAuth2") == "google"
    assert oauth.provider_for_credential("notionOAuth2Api") == "notion"
    assert oauth.provider_for_credential("unknown") is None
