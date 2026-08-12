"""OAuth configuration plus secure Google connections for Fluxo workspaces.

The legacy local-pilot helper remains for the existing managed-n8n smoke test.
Customer connections are instead bound to a server-side workspace session. No
client secret or access token is exposed to the browser, and token persistence
always requires application-level encryption.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
import os
import pathlib
import secrets
import ssl
import threading
import time
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

try:
    from cryptography.fernet import Fernet
except ImportError:  # pragma: no cover - tested through configuration failure
    Fernet = None  # type: ignore[assignment,misc]


ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_CALLBACK_PATH = "/api/oauth/google/callback"
_STATE_TTL_SECONDS = 10 * 60
_STATE_LOCK = threading.Lock()
_GOOGLE_DEFAULT_SCOPES = (
    "openid", "email", "profile",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.file",
    "https://www.googleapis.com/auth/calendar.events",
)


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


class OAuthConfigurationError(RuntimeError):
    """Raised when OAuth would be unsafe or incomplete to begin."""


def _google_redirect_uri(values: Mapping[str, str]) -> str:
    """Return the exact callback registered in Google Cloud for this server."""
    explicit = str(values.get("FLUXO_OAUTH_GOOGLE_REDIRECT_URI") or "").rstrip("/")
    if explicit:
        return explicit
    base = str(values.get("FLUXO_PUBLIC_BASE_URL") or "").rstrip("/")
    return f"{base}{GOOGLE_CALLBACK_PATH}" if base else ""


def _valid_callback_uri(uri: str) -> bool:
    """Accept HTTPS callbacks and the one permitted local-development shape."""
    parsed = urlparse(uri)
    if parsed.scheme == "https" and parsed.netloc:
        return parsed.path == GOOGLE_CALLBACK_PATH
    return parsed.scheme == "http" and parsed.hostname == "localhost" \
        and parsed.path == GOOGLE_CALLBACK_PATH


def _google_scopes(values: Mapping[str, str]) -> tuple[str, ...]:
    """Return a configurable, deduplicated set of scopes for the pilot."""
    raw = str(values.get("FLUXO_OAUTH_GOOGLE_SCOPES") or "").split()
    return tuple(dict.fromkeys(raw or _GOOGLE_DEFAULT_SCOPES))


def google_is_configured(env: Mapping[str, str] | None = None) -> bool:
    """Return whether the direct Google flow can run without unsafe fallback."""
    values = os.environ if env is None else env
    return bool(
        values.get("FLUXO_OAUTH_GOOGLE_CLIENT_ID")
        and values.get("FLUXO_OAUTH_GOOGLE_CLIENT_SECRET")
        and values.get("FLUXO_OAUTH_TOKEN_ENCRYPTION_KEY")
        and _valid_callback_uri(_google_redirect_uri(values))
        and Fernet is not None
    )


def _fernet(values: Mapping[str, str]) -> Any:
    """Create the vault cipher or fail closed when its key is unavailable."""
    if Fernet is None:
        raise OAuthConfigurationError("Le paquet cryptography est requis pour chiffrer OAuth.")
    key = str(values.get("FLUXO_OAUTH_TOKEN_ENCRYPTION_KEY") or "")
    try:
        return Fernet(key.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise OAuthConfigurationError("Clé de chiffrement OAuth absente ou invalide.") from exc


def _require_google_config(env: Mapping[str, str] | None = None) -> Mapping[str, str]:
    """Validate all values needed before redirecting a user to Google."""
    values = os.environ if env is None else env
    if not google_is_configured(values):
        raise OAuthConfigurationError(
            "Google OAuth exige client_id, secret, clé de chiffrement et callback exact."
        )
    _fernet(values)
    return values


def _state_path(data_dir: pathlib.Path | None = None) -> pathlib.Path:
    """Return the durable, token-free pending-state journal path."""
    return (data_dir or DATA) / "oauth_google_pending_states.json"


def _load_pending_states(data_dir: pathlib.Path | None = None) -> dict[str, dict[str, Any]]:
    """Load only well-formed pending states; this file contains no token or secret."""
    try:
        raw = json.loads(_state_path(data_dir).read_text(encoding="utf-8"))
        return {str(key): value for key, value in raw.items() if isinstance(value, dict)} \
            if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_pending_states(states: Mapping[str, dict[str, Any]],
                         data_dir: pathlib.Path | None = None) -> None:
    """Atomically persist one-time states so a process restart cannot lose them."""
    _atomic_write(_state_path(data_dir), json.dumps(dict(states), separators=(",", ":")) + "\n")


def _purge_expired_states(states: dict[str, dict[str, Any]], now: int) -> None:
    for state, record in list(states.items()):
        if int(record.get("expires_at") or 0) <= now:
            states.pop(state, None)


def begin_google_local_pilot(env: Mapping[str, str] | None = None,
                             data_dir: pathlib.Path | None = None) -> str:
    """Create a short-lived CSRF state and return the official Google consent URL.

    The owner is intentionally fixed to ``local_pilot``.  Accepting an owner
    from localStorage before server authentication exists would permit tenant
    token mix-ups, so that feature is deferred rather than guessed.
    """
    return _begin_google_connection("local_pilot", env, data_dir)


def begin_google_workspace_connection(workspace_id: str,
                                     env: Mapping[str, str] | None = None,
                                     data_dir: pathlib.Path | None = None) -> str:
    """Begin Google consent for an authenticated Fluxo workspace only."""
    owner = str(workspace_id or "").strip()
    if not owner or len(owner) > 128:
        raise OAuthConfigurationError("Espace Fluxo invalide pour la connexion Google.")
    return _begin_google_connection(f"workspace:{owner}", env, data_dir)


def begin_google_login(env: Mapping[str, str] | None = None,
                       data_dir: pathlib.Path | None = None) -> str:
    """Begin a server-side Google login when GIS/FedCM is unavailable."""
    return _begin_google_connection(
        "login", env, data_dir, scopes=("openid", "email", "profile"),
        offline=False,
    )


def _begin_google_connection(owner: str, env: Mapping[str, str] | None = None,
                             data_dir: pathlib.Path | None = None, *,
                             scopes: tuple[str, ...] | None = None,
                             offline: bool = True) -> str:
    """Persist a one-time state bound to a server-owned connection owner."""
    values = _require_google_config(env)
    now = int(time.time())
    state = secrets.token_urlsafe(32)
    with _STATE_LOCK:
        pending = _load_pending_states(data_dir)
        _purge_expired_states(pending, now)
        pending[state] = {
            "owner": owner, "expires_at": now + _STATE_TTL_SECONDS,
        }
        _save_pending_states(pending, data_dir)
    params = {
        "client_id": str(values["FLUXO_OAUTH_GOOGLE_CLIENT_ID"]),
        "redirect_uri": _google_redirect_uri(values),
        "response_type": "code",
        "scope": " ".join(scopes or _google_scopes(values)),
        "state": state,
        "prompt": "consent" if offline else "select_account",
    }
    if offline:
        params["access_type"] = "offline"
        params["include_granted_scopes"] = "true"
    return f"{GOOGLE_AUTH_URL}?{urlencode(params)}"


def google_callback_owner(query: Mapping[str, str],
                          data_dir: pathlib.Path | None = None) -> str | None:
    """Return only the pending state's route owner, never credentials or tokens."""
    state = str(query.get("state") or "")
    if not state or len(state) > 512:
        return None
    with _STATE_LOCK:
        pending = _load_pending_states(data_dir)
        _purge_expired_states(pending, int(time.time()))
        record = pending.get(state)
    owner = record.get("owner") if isinstance(record, dict) else None
    return str(owner) if isinstance(owner, str) else None


def _vault_path(data_dir: pathlib.Path | None = None) -> pathlib.Path:
    return (data_dir or DATA) / "oauth_google_local_pilot.json"


def _workspace_vault_path(data_dir: pathlib.Path | None = None) -> pathlib.Path:
    """Return the encrypted, per-workspace Google connection vault path."""
    return (data_dir or DATA) / "oauth_google_workspace_connections.json"


def _atomic_write(path: pathlib.Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _safe_google_error_category(raw: bytes) -> str:
    """Extract only a short provider category, never an OAuth code or secret."""
    try:
        category = str((json.loads(raw.decode("utf-8")) or {}).get("error") or "unknown")
    except Exception:  # noqa: BLE001
        category = "unknown"
    return category if category.replace("_", "").isalnum() and len(category) <= 40 else "unknown"


def _google_tls_context() -> ssl.SSLContext:
    """Use certifi on macOS Python when its system trust store is not linked.

    Normal Linux deployments use the system default.  The fallback deliberately
    remains verified; OAuth must never disable certificate validation.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _exchange_google_code(code: str, values: Mapping[str, str]) -> dict[str, Any]:
    """Exchange the one-time authorization code server-to-server."""
    form = urlencode({
        "code": code,
        "client_id": str(values["FLUXO_OAUTH_GOOGLE_CLIENT_ID"]),
        "client_secret": str(values["FLUXO_OAUTH_GOOGLE_CLIENT_SECRET"]),
        "redirect_uri": _google_redirect_uri(values),
        "grant_type": "authorization_code",
    }).encode("utf-8")
    request = Request(GOOGLE_TOKEN_URL, data=form, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    })
    try:
        with urlopen(request, timeout=20, context=_google_tls_context()) as response:  # nosec B310: fixed Google endpoint
            payload = json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        category = _safe_google_error_category(exc.read())
        raise OAuthConfigurationError(
            f"Google a rejeté l'échange OAuth (HTTP {exc.code}, {category})."
        ) from exc
    except URLError as exc:
        raise OAuthConfigurationError("Google est momentanément inaccessible pour l'échange OAuth.") from exc
    except Exception as exc:  # noqa: BLE001
        raise OAuthConfigurationError("Google n'a pas accepté l'échange OAuth.") from exc
    if not isinstance(payload, dict) or not payload.get("access_token"):
        raise OAuthConfigurationError("Google n'a renvoyé aucun access token.")
    return payload


def complete_google_local_pilot(query: Mapping[str, str],
                                env: Mapping[str, str] | None = None,
                                data_dir: pathlib.Path | None = None) -> None:
    """Validate state, exchange Google code and encrypt the local pilot token."""
    _record, ciphertext = _complete_google_connection(
        query, expected_owner="local_pilot", env=env, data_dir=data_dir,
    )
    _atomic_write(_vault_path(data_dir), json.dumps({"v": 1, "ciphertext": ciphertext}) + "\n")


def complete_google_login(query: Mapping[str, str],
                          env: Mapping[str, str] | None = None,
                          data_dir: pathlib.Path | None = None) -> str:
    """Consume a login state and return only Google's signed ID token."""
    values = _require_google_config(env)
    _record, ciphertext = _complete_google_connection(
        query, expected_owner="login", env=values, data_dir=data_dir,
    )
    try:
        payload = json.loads(_fernet(values).decrypt(ciphertext.encode("ascii")))
        token = str(payload["token"]["id_token"])
    except Exception as exc:  # noqa: BLE001
        raise OAuthConfigurationError("Google n'a renvoyé aucune identité vérifiable.") from exc
    if not token or len(token) > 20_000:
        raise OAuthConfigurationError("Google n'a renvoyé aucune identité vérifiable.")
    return token


def complete_google_workspace_connection(query: Mapping[str, str],
                                         *, expected_workspace_id: str,
                                         env: Mapping[str, str] | None = None,
                                         data_dir: pathlib.Path | None = None) -> str:
    """Complete consent and persist a token encrypted under its workspace owner.

    ``expected_workspace_id`` must come from the authenticated HttpOnly session,
    never from the callback query or browser storage.  The pending state is
    consumed and its owner is compared before Google sees the authorization
    code, closing login-CSRF and cross-workspace token binding.

    The caller gets only the workspace identifier.  The token stays encrypted
    and is never returned to HTTP handlers or browser JavaScript.
    """
    workspace_id = str(expected_workspace_id or "").strip()
    expected_owner = f"workspace:{workspace_id}" if workspace_id and len(workspace_id) <= 128 else ""
    _record, ciphertext = _complete_google_connection(
        query, expected_owner=expected_owner, env=env, data_dir=data_dir,
    )
    path = _workspace_vault_path(data_dir)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        stored = {"v": 1, "connections": {}}
    connections = stored.get("connections") if isinstance(stored, dict) else None
    if not isinstance(connections, dict):
        connections = {}
    connections[workspace_id] = {"ciphertext": ciphertext}
    _atomic_write(path, json.dumps({"v": 1, "connections": connections}, separators=(",", ":")) + "\n")
    return workspace_id


def _complete_google_connection(query: Mapping[str, str],
                                *, expected_owner: str,
                                env: Mapping[str, str] | None = None,
                                data_dir: pathlib.Path | None = None) -> tuple[dict[str, Any], str]:
    """Consume state, verify its opaque owner, then exchange and encrypt.

    A known state is one-time even when the callback is denied, incomplete, or
    presented under another workspace.  This prevents a rejected callback URL
    from being replayed after changing sessions.
    """
    values = _require_google_config(env)
    state = str(query.get("state") or "")
    if not state or len(state) > 512:
        raise OAuthConfigurationError("État OAuth expiré ou invalide : recommencez la connexion.")
    with _STATE_LOCK:
        pending = _load_pending_states(data_dir)
        _purge_expired_states(pending, int(time.time()))
        record = pending.pop(state, None)
        _save_pending_states(pending, data_dir)
    if not record:
        raise OAuthConfigurationError("État OAuth expiré ou invalide : recommencez la connexion.")
    actual_owner = record.get("owner")
    owner_matches = bool(
        expected_owner
        and isinstance(actual_owner, str)
        and secrets.compare_digest(
            actual_owner.encode("utf-8"), expected_owner.encode("utf-8"),
        )
    )
    if not owner_matches:
        raise OAuthConfigurationError(
            "Cette autorisation Google n'appartient pas à cet espace Fluxo."
        )
    if query.get("error"):
        raise OAuthConfigurationError("Autorisation Google refusée ou annulée.")
    code = str(query.get("code") or "")
    if not code or len(code) > 20_000:
        raise OAuthConfigurationError("Retour OAuth Google incomplet.")
    token = _exchange_google_code(code, values)
    plaintext = json.dumps({
        "provider": "google", "owner": record["owner"],
        "connected_at": int(time.time()), "token": token,
    }, separators=(",", ":")).encode("utf-8")
    ciphertext = _fernet(values).encrypt(plaintext).decode("ascii")
    return record, ciphertext


def google_local_pilot_connected(data_dir: pathlib.Path | None = None) -> bool:
    """Return only whether the encrypted local pilot vault exists and is non-empty."""
    path = _vault_path(data_dir)
    try:
        return bool(json.loads(path.read_text(encoding="utf-8")).get("ciphertext"))
    except Exception:  # noqa: BLE001
        return False


def google_workspace_connected(workspace_id: str,
                               data_dir: pathlib.Path | None = None) -> bool:
    """Return whether an encrypted Google connection exists for one workspace."""
    try:
        raw = json.loads(_workspace_vault_path(data_dir).read_text(encoding="utf-8"))
        connection = (raw.get("connections") or {}).get(str(workspace_id))
        return bool(isinstance(connection, dict) and connection.get("ciphertext"))
    except Exception:  # noqa: BLE001
        return False


def google_local_pilot_n8n_credential_data(
        env: Mapping[str, str] | None = None,
        data_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """Build native n8n OAuth credential data from the encrypted pilot vault.

    This is deliberately a server-only bridge.  It never returns data to an HTTP
    caller and the caller must pass the result directly to n8n's credential API,
    where n8n encrypts it with its own instance key.  Keeping the conversion here
    prevents the browser from ever seeing either Google token or client secret.
    """
    try:
        sealed = json.loads(_vault_path(data_dir).read_text(encoding="utf-8"))
        return _google_n8n_credential_data_from_ciphertext(str(sealed["ciphertext"]), env)
    except (KeyError, TypeError, json.JSONDecodeError, OSError) as exc:
        raise OAuthConfigurationError("Connexion Google chiffrée introuvable ou illisible.") from exc


def google_workspace_n8n_credential_data(
        workspace_id: str, env: Mapping[str, str] | None = None,
        data_dir: pathlib.Path | None = None) -> dict[str, Any]:
    """Build native n8n data from exactly one workspace's encrypted connection.

    The workspace identifier enters only at this server-side boundary.  It is
    never accepted from the browser during a sync and it is never included in
    the returned credential material.
    """
    try:
        raw = json.loads(_workspace_vault_path(data_dir).read_text(encoding="utf-8"))
        connection = (raw.get("connections") or {}).get(str(workspace_id))
        if not isinstance(connection, dict):
            raise KeyError("workspace")
        return _google_n8n_credential_data_from_ciphertext(str(connection["ciphertext"]), env)
    except (KeyError, TypeError, json.JSONDecodeError, OSError) as exc:
        raise OAuthConfigurationError("Connexion Google chiffrée introuvable ou illisible.") from exc


def _google_n8n_credential_data_from_ciphertext(
        ciphertext: str, env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Decrypt one private vault record solely to hand it to n8n's write API."""
    values = _require_google_config(env)
    try:
        plaintext = _fernet(values).decrypt(ciphertext.encode("ascii"))
        record = json.loads(plaintext.decode("utf-8"))
        token = record.get("token") if isinstance(record, dict) else None
    except Exception as exc:  # noqa: BLE001
        raise OAuthConfigurationError("Connexion Google chiffrée introuvable ou illisible.") from exc
    if not isinstance(token, dict) or not token.get("access_token") or not token.get("refresh_token"):
        raise OAuthConfigurationError(
            "Google n'a pas fourni de jeton de renouvellement durable : reconnectez le compte."
        )

    # n8n stores OAuth responses under oauthTokenData and adds this expiry marker
    # after its own callback.  We reproduce that documented internal shape so n8n
    # will refresh the token itself before a later workflow execution.
    oauth_token = {
        key: token[key] for key in ("access_token", "refresh_token", "token_type", "scope")
        if isinstance(token.get(key), str) and token.get(key)
    }
    try:
        expires = int(token.get("expires_in") or 0)
    except (TypeError, ValueError):
        expires = 0
    if expires > 0:
        connected_at = int(record.get("connected_at") or time.time())
        oauth_token["n8n_expires_at"] = str((connected_at + expires) * 1000)
    # The public n8n API validates against its exported credential schema.  The
    # UI-only ``customScopes`` fields are intentionally absent from that schema;
    # the refresh token already carries the exact scopes granted by Google.
    return {
        "serverUrl": "",
        "clientId": str(values["FLUXO_OAUTH_GOOGLE_CLIENT_ID"]),
        "clientSecret": str(values["FLUXO_OAUTH_GOOGLE_CLIENT_SECRET"]),
        "sendAdditionalBodyProperties": False,
        "additionalBodyProperties": "",
        "oauthTokenData": oauth_token,
    }


def public_oauth_status(
    env: Mapping[str, str] | None = None, *, workspace_id: str | None = None,
    data_dir: pathlib.Path | None = None,
) -> dict[str, Any]:
    """Return public readiness only; no secret, id or redirect value is exposed.

    A provider is ready only with a public HTTPS base URL plus both server-side
    application values.  This prevents a local, partial configuration from
    looking like a real customer connection flow.
    """
    values = os.environ if env is None else env
    providers = []
    for key, spec in PROVIDERS.items():
        configured = (google_is_configured(values) if key == "google" else bool(
            str(values.get("FLUXO_PUBLIC_BASE_URL") or "").startswith("https://")
            and values.get(spec["client_id_env"]) and values.get(spec["secret_env"])
        ))
        providers.append({
            "provider": key,
            "label": spec["label"],
            "ready": configured,
            "mode": "fluxo_direct" if configured else "n8n_credential",
        })
    # This is deliberately only a boolean.  A browser must never learn a vault
    # path, token timestamp, provider account, or any encrypted blob.
    workspace_connected = bool(
        workspace_id and google_workspace_connected(workspace_id, data_dir)
    )
    return {
        "ready": any(row["ready"] for row in providers),
        "providers": providers,
        "google_local_pilot_connected": google_local_pilot_connected(data_dir),
        "google_workspace_connected": workspace_connected,
    }
