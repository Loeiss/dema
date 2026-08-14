"""Provider-neutral managed OAuth metadata and validation for Fluxo.

The browser uses canonical Fluxo app ids.  Provider-specific slugs never become
an authority: the server maps them through this reviewed table and rejects any
unknown app.  This also makes a future provider migration explicit instead of
silently moving a customer's credential to another vault.
"""
from __future__ import annotations

import re
from typing import Any, Mapping
from urllib.parse import parse_qs, urlsplit


PROVIDERS = ("composio", "oomol", "pipedream")
PILOT_APPS = (
    "google_drive",
    "google_sheets",
    "gmail",
    "hubspot",
    "notion",
    "slack",
)
APP_LABELS = {
    "google_drive": "Google Drive",
    "google_sheets": "Google Sheets",
    "gmail": "Gmail",
    "hubspot": "HubSpot",
    "notion": "Notion",
    "slack": "Slack",
}
PROVIDER_APP_SLUGS = {
    "pipedream": {
        "google_drive": "google_drive",
        "google_sheets": "google_sheets",
        "gmail": "gmail",
        "hubspot": "hubspot",
        "notion": "notion",
        "slack": "slack",
    },
    "composio": {
        "google_drive": "googledrive",
        "google_sheets": "googlesheets",
        "gmail": "gmail",
        "hubspot": "hubspot",
        "notion": "notion",
        "slack": "slack",
    },
    "oomol": {
        "google_drive": "googledrive",
        "google_sheets": "googlesheets",
        "gmail": "gmail",
        "hubspot": "hubspot",
        "notion": "notion",
        "slack": "slack",
    },
}

_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_APP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")
_OOMOL_AUTH_HOSTS = {
    "google_drive": {"accounts.google.com", "connector.oomol.com"},
    "google_sheets": {"accounts.google.com", "connector.oomol.com"},
    "gmail": {"accounts.google.com", "connector.oomol.com"},
    "hubspot": {"app.hubspot.com", "api.hubapi.com", "connector.oomol.com"},
    "notion": {"api.notion.com", "www.notion.so", "connector.oomol.com"},
    "slack": {"slack.com", "connector.oomol.com"},
}


def provider_name(value: Any) -> str:
    """Validate a supported provider name."""
    provider = str(value or "").strip().lower()
    if not _PROVIDER_RE.fullmatch(provider) or provider not in PROVIDERS:
        raise ValueError("fournisseur d’intégrations invalide")
    return provider


def canonical_app(value: Any) -> str:
    """Validate a Fluxo app id from the reviewed pilot catalog."""
    app = str(value or "").strip().lower()
    if not _APP_RE.fullmatch(app) or app not in PILOT_APPS:
        raise ValueError("application à connecter invalide")
    return app


def composio_app(value: Any) -> str:
    """Validate a Composio toolkit slug, including the long-tail catalog.

    The slug is only an identifier used to start OAuth.  It does not grant the
    corresponding tools permission to execute; execution remains controlled by
    the private reviewed action catalog.
    """
    app = str(value or "").strip().lower()
    if not _APP_RE.fullmatch(app):
        raise ValueError("application Composio invalide")
    # Browser-facing account records use Fluxo's canonical names (for example
    # ``google_drive``), while Composio Connect expects its toolkit slug
    # (``googledrive``).  Accept both at this boundary so reconnecting a
    # listed account cannot silently target a nonexistent toolkit.
    return PROVIDER_APP_SLUGS["composio"].get(app, app)


def provider_app(provider: Any, app: Any) -> str:
    """Map one canonical app to the exact provider slug."""
    provider_id = provider_name(provider)
    app_id = canonical_app(app)
    try:
        return PROVIDER_APP_SLUGS[provider_id][app_id]
    except KeyError as exc:
        raise ValueError("application non disponible chez ce fournisseur") from exc


def canonical_from_provider(provider: Any, app: Any) -> str | None:
    """Reverse a provider slug without guessing unknown values."""
    provider_id = provider_name(provider)
    raw = str(app or "").strip().lower()
    for canonical, native in PROVIDER_APP_SLUGS[provider_id].items():
        if raw == native:
            return canonical
    return None


def public_account(provider: str, raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """Apply the final browser allow-list to a provider account object."""
    provider_id = provider_name(provider)
    account_id = str(raw.get("id") or "")
    if not account_id or len(account_id) > 240 or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,239}", account_id):
        return None
    canonical = canonical_from_provider(provider_id, raw.get("app"))
    if canonical is None:
        if provider_id != "composio":
            return None
        try:
            canonical = composio_app(raw.get("app"))
        except ValueError:
            return None
    return {
        "id": account_id,
        "provider": provider_id,
        "name": str(raw.get("name") or "Compte autorisé")[:160],
        "app": canonical,
        "app_label": APP_LABELS.get(canonical, str(raw.get("app_label") or canonical).replace("_", " ").title())[:160],
        "healthy": raw.get("healthy") is True,
        "dead": raw.get("dead") is True,
        "disconnect_supported": raw.get("disconnect_supported") is True,
    }


def safe_connect_link(provider: Any, app: Any, value: Any) -> bool:
    """Revalidate a provider-returned authorization URL at the HTTP boundary."""
    provider_id = provider_name(provider)
    app_id = composio_app(app) if provider_id == "composio" else canonical_app(app)
    raw = str(value or "").strip()
    if not raw or len(raw) > 25_000 or "\\" in raw or any(ord(char) < 32 for char in raw):
        return False
    try:
        parsed = urlsplit(raw)
        host = (parsed.hostname or "").lower().rstrip(".")
        if (
            parsed.scheme != "https" or parsed.username or parsed.password
            or parsed.port not in {None, 443} or parsed.fragment
        ):
            return False
        if provider_id == "composio":
            return host == "connect.composio.dev" and parsed.path.startswith("/link/")
        if provider_id == "oomol":
            return host in _OOMOL_AUTH_HOSTS[app_id]
        params = parse_qs(parsed.query, keep_blank_values=True, max_num_fields=50)
        return (
            host == "pipedream.com" and parsed.path == "/_static/connect.html"
            and len(params.get("token", [])) == 1 and bool(params["token"][0])
            and len(params["token"][0]) <= 20_000
            and params.get("connectLink") == ["true"]
            and params.get("app") == [provider_app("pipedream", app_id)]
        )
    except (KeyError, TypeError, ValueError):
        return False
