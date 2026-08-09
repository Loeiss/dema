"""Safe OAuth readiness metadata for the future embedded Fluxo connection flow.

This module intentionally does not run an OAuth exchange and never returns a
client secret.  It only tells the product whether a provider is properly
configured for a future ``Connect with …`` flow.  Until then n8n's normal
credential screen remains the truthful connection path.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any


PROVIDERS: dict[str, dict[str, str]] = {
    "google": {"label": "Google", "client_id_env": "FLUXO_OAUTH_GOOGLE_CLIENT_ID",
               "secret_env": "FLUXO_OAUTH_GOOGLE_CLIENT_SECRET"},
    "microsoft": {"label": "Microsoft", "client_id_env": "FLUXO_OAUTH_MICROSOFT_CLIENT_ID",
                  "secret_env": "FLUXO_OAUTH_MICROSOFT_CLIENT_SECRET"},
    "slack": {"label": "Slack", "client_id_env": "FLUXO_OAUTH_SLACK_CLIENT_ID",
              "secret_env": "FLUXO_OAUTH_SLACK_CLIENT_SECRET"},
    "notion": {"label": "Notion", "client_id_env": "FLUXO_OAUTH_NOTION_CLIENT_ID",
               "secret_env": "FLUXO_OAUTH_NOTION_CLIENT_SECRET"},
}

_CREDENTIAL_PROVIDER = {
    "gmailOAuth2": "google", "googleSheetsOAuth2Api": "google",
    "googleDriveOAuth2Api": "google", "googleCalendarOAuth2Api": "google",
    "microsoftOutlookOAuth2Api": "microsoft", "slackOAuth2Api": "slack",
    "notionOAuth2Api": "notion",
}


def provider_for_credential(credential_type: str) -> str | None:
    """Map an n8n OAuth credential type to the provider that owns consent."""
    return _CREDENTIAL_PROVIDER.get(str(credential_type))


def public_oauth_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Return public readiness only; no secret, id or redirect value is exposed.

    A provider is ready only with a public HTTPS base URL plus both server-side
    application values.  This prevents a local, partial configuration from
    looking like a real customer connection flow.
    """
    values = os.environ if env is None else env
    base_url = str(values.get("FLUXO_PUBLIC_BASE_URL") or "").rstrip("/")
    public_url_ok = base_url.startswith("https://")
    providers = []
    for key, spec in PROVIDERS.items():
        configured = bool(
            public_url_ok and values.get(spec["client_id_env"]) and values.get(spec["secret_env"])
        )
        providers.append({
            "provider": key,
            "label": spec["label"],
            "ready": configured,
            "mode": "fluxo_direct" if configured else "n8n_credential",
        })
    return {
        "ready": any(row["ready"] for row in providers),
        "providers": providers,
    }
