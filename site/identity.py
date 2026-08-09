"""Server-side identities, workspaces, and sessions for Fluxo pilots.

Browser storage is useful for drafts, but is never an authority for an OAuth
connection.  This module keeps the security boundary deliberately small:
Google verifies the account, a random opaque session lives in an HttpOnly
cookie, and the server maps that session to exactly one workspace.

SQLite is suitable for the local/pilot deployment only.  The schema uses UUIDs
and a single repository so a later Postgres migration does not alter the OAuth
or workflow contracts.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
import hashlib
import json
import os
import pathlib
import secrets
import sqlite3
import ssl
import time
import uuid
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ROOT = pathlib.Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
SESSION_COOKIE = "fluxo_session"
SESSION_TTL_SECONDS = 12 * 60 * 60
GOOGLE_TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"


class IdentityError(RuntimeError):
    """Raised when an identity assertion or a session is not acceptable."""


def _database_path(env: Mapping[str, str] | None = None) -> pathlib.Path:
    values = os.environ if env is None else env
    configured = str(values.get("FLUXO_IDENTITY_DB") or "").strip()
    return pathlib.Path(configured) if configured else DATA / "fluxo_identity.sqlite3"


def _connect(env: Mapping[str, str] | None = None) -> sqlite3.Connection:
    """Open the private identity database and ensure its minimal schema."""
    path = _database_path(env)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10, isolation_level=None)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    connection.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
          id TEXT PRIMARY KEY,
          email TEXT NOT NULL UNIQUE COLLATE NOCASE,
          display_name TEXT NOT NULL,
          created_at INTEGER NOT NULL,
          disabled INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS workspaces (
          id TEXT PRIMARY KEY,
          name TEXT NOT NULL,
          created_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS memberships (
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          role TEXT NOT NULL CHECK(role IN ('owner', 'member')),
          created_at INTEGER NOT NULL,
          PRIMARY KEY (user_id, workspace_id)
        );
        CREATE TABLE IF NOT EXISTS sessions (
          token_hash TEXT PRIMARY KEY,
          user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
          workspace_id TEXT NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
          created_at INTEGER NOT NULL,
          expires_at INTEGER NOT NULL,
          revoked_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
        """
    )
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return connection


def _tls_context() -> ssl.SSLContext:
    """Keep provider identity validation enabled on macOS and Linux."""
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _google_client_id(values: Mapping[str, str]) -> str:
    client_id = str(values.get("FLUXO_OAUTH_GOOGLE_CLIENT_ID") or "").strip()
    if not client_id:
        raise IdentityError("Connexion Google non configurée côté serveur.")
    return client_id


def verify_google_id_token(
    id_token: str,
    env: Mapping[str, str] | None = None,
    *,
    fetch: Callable[[str], Mapping[str, Any]] | None = None,
) -> dict[str, str]:
    """Validate a Google Identity assertion server-side and return safe claims.

    ``tokeninfo`` is Google's verification endpoint.  The browser-supplied JWT
    is never trusted locally: the issuer, audience, verified email and expiry
    are all checked from Google's validated response.
    """
    values = os.environ if env is None else env
    token = str(id_token or "").strip()
    if len(token) < 20 or len(token) > 20_000:
        raise IdentityError("Jeton de connexion Google invalide.")
    url = f"{GOOGLE_TOKENINFO_URL}?{urlencode({'id_token': token})}"
    try:
        payload = fetch(url) if fetch else json.loads(urlopen(  # nosec B310: fixed Google endpoint
            Request(url, headers={"Accept": "application/json"}), timeout=10,
            context=_tls_context()).read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise IdentityError("Google n'a pas pu vérifier la connexion.") from exc
    if not isinstance(payload, Mapping):
        raise IdentityError("Réponse Google de connexion invalide.")
    if str(payload.get("aud") or "") != _google_client_id(values):
        raise IdentityError("Cette connexion Google n'appartient pas à Fluxo.")
    if str(payload.get("iss") or "") not in {"accounts.google.com", "https://accounts.google.com"}:
        raise IdentityError("Émetteur de connexion Google invalide.")
    if str(payload.get("email_verified") or "").lower() not in {"true", "1"}:
        raise IdentityError("Google n'a pas vérifié cette adresse email.")
    try:
        if int(str(payload.get("exp") or "0")) <= int(time.time()):
            raise IdentityError("Cette connexion Google a expiré.")
    except ValueError as exc:
        raise IdentityError("Expiration de connexion Google invalide.") from exc
    email = str(payload.get("email") or "").strip().lower()
    if "@" not in email or len(email) > 254:
        raise IdentityError("Google n'a pas fourni d'adresse email valide.")
    name = str(payload.get("name") or email.split("@", 1)[0]).strip()[:120]
    return {"email": email, "name": name}


def _signup_permitted(values: Mapping[str, str], local_request: bool) -> bool:
    """Allow automatic creation locally; public production needs explicit opt-in."""
    return local_request or str(values.get("FLUXO_AUTH_ALLOW_GOOGLE_SIGNUP") or "").lower() in {
        "1", "true", "yes"
    }


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def login_google(
    id_token: str,
    env: Mapping[str, str] | None = None,
    *,
    local_request: bool = False,
    fetch: Callable[[str], Mapping[str, Any]] | None = None,
) -> tuple[str, dict[str, str]]:
    """Create an opaque session for a verified Google user and its workspace."""
    values = os.environ if env is None else env
    claims = verify_google_id_token(id_token, values, fetch=fetch)
    now = int(time.time())
    database = _connect(values)
    try:
        row = database.execute("SELECT id, disabled FROM users WHERE email = ?", (claims["email"],)).fetchone()
        if row is None:
            if not _signup_permitted(values, local_request):
                raise IdentityError("Les inscriptions Fluxo ne sont pas encore ouvertes.")
            user_id, workspace_id = str(uuid.uuid4()), str(uuid.uuid4())
            database.execute("BEGIN IMMEDIATE")
            database.execute("INSERT INTO users(id,email,display_name,created_at) VALUES(?,?,?,?)",
                             (user_id, claims["email"], claims["name"], now))
            database.execute("INSERT INTO workspaces(id,name,created_at) VALUES(?,?,?)",
                             (workspace_id, f"{claims['name']} · Fluxo", now))
            database.execute("INSERT INTO memberships(user_id,workspace_id,role,created_at) VALUES(?,?,?,?)",
                             (user_id, workspace_id, "owner", now))
            database.execute("COMMIT")
        else:
            if int(row["disabled"]):
                raise IdentityError("Ce compte Fluxo est désactivé.")
            user_id = str(row["id"])
            workspace = database.execute(
                "SELECT workspace_id FROM memberships WHERE user_id = ? ORDER BY created_at LIMIT 1", (user_id,)
            ).fetchone()
            if workspace is None:
                raise IdentityError("Aucun espace Fluxo n'est associé à ce compte.")
            workspace_id = str(workspace["workspace_id"])
        database.execute("DELETE FROM sessions WHERE expires_at <= ? OR revoked_at IS NOT NULL", (now,))
        token = secrets.token_urlsafe(48)
        database.execute(
            "INSERT INTO sessions(token_hash,user_id,workspace_id,created_at,expires_at) VALUES(?,?,?,?,?)",
            (_token_hash(token), user_id, workspace_id, now, now + SESSION_TTL_SECONDS),
        )
        return token, {"user_id": user_id, "workspace_id": workspace_id,
                       "email": claims["email"], "name": claims["name"]}
    except Exception:
        try:
            database.execute("ROLLBACK")
        except sqlite3.OperationalError:
            pass
        raise
    finally:
        database.close()


def current_session(token: str, env: Mapping[str, str] | None = None) -> dict[str, str] | None:
    """Resolve an opaque session without ever retaining its raw value server-side."""
    if not token:
        return None
    now = int(time.time())
    database = _connect(env)
    try:
        row = database.execute(
            """SELECT u.id AS user_id,u.email,u.display_name,s.workspace_id
               FROM sessions s JOIN users u ON u.id=s.user_id
               WHERE s.token_hash=? AND s.expires_at>? AND s.revoked_at IS NULL AND u.disabled=0""",
            (_token_hash(token), now),
        ).fetchone()
        if row is None:
            return None
        return {"user_id": str(row["user_id"]), "workspace_id": str(row["workspace_id"]),
                "email": str(row["email"]), "name": str(row["display_name"])}
    finally:
        database.close()


def logout(token: str, env: Mapping[str, str] | None = None) -> None:
    """Revoke exactly the presented session token."""
    if not token:
        return
    database = _connect(env)
    try:
        database.execute("UPDATE sessions SET revoked_at=? WHERE token_hash=? AND revoked_at IS NULL",
                         (int(time.time()), _token_hash(token)))
    finally:
        database.close()


def session_cookie(
    token: str, env: Mapping[str, str] | None = None, *, secure: bool | None = None,
) -> str:
    """Return a narrow, HttpOnly session cookie suitable for this deployment."""
    values = os.environ if env is None else env
    public = str(values.get("FLUXO_PUBLIC_BASE_URL") or "")
    cookie_secure = public.startswith("https://") if secure is None else secure
    suffix = "; Secure" if cookie_secure else ""
    return (f"{SESSION_COOKIE}={token}; Path=/; Max-Age={SESSION_TTL_SECONDS}; "
            f"HttpOnly; SameSite=Lax{suffix}")


def expired_session_cookie(
    env: Mapping[str, str] | None = None, *, secure: bool | None = None,
) -> str:
    """Expire only the Fluxo session cookie."""
    values = os.environ if env is None else env
    cookie_secure = str(values.get("FLUXO_PUBLIC_BASE_URL") or "").startswith("https://") if secure is None else secure
    suffix = "; Secure" if cookie_secure else ""
    return f"{SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax{suffix}"
