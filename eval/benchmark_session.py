"""Local-only authenticated session helper for Fluxo evaluation harnesses.

Production Fluxo routes are protected by the same HttpOnly session boundary as the
browser.  Evaluation scripts run outside a browser, so they need an authenticated
cookie too.  This module creates that cookie *only for a loopback server* by using
the existing pilot identity store and the same ``login_google`` session creation
code exercised by the identity tests.

Nothing here adds a public bypass to ``site/server.py``.  The raw session token is
written to one mode-0600 local file, never to Git, and the SQLite identity store
continues to retain only its hash.
"""
from __future__ import annotations

import json
import hashlib
import os
import pathlib
import secrets
import stat
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
DEFAULT_SESSION_FILE = ROOT / "data" / "fluxo_benchmark_session.cookie"
LOCAL_BENCHMARK_CLIENT_ID = "fluxo-local-benchmark.apps.invalid"


class BenchmarkSessionError(RuntimeError):
    """Raised when a local benchmark session cannot be created or validated."""


def is_loopback_base_url(base_url: str) -> bool:
    """Return whether ``base_url`` points directly at the local machine.

    Authentication cookies created by this module are deliberately never attached
    to a remote URL, even when the caller supplies one accidentally.
    """
    try:
        parsed = urllib.parse.urlsplit(str(base_url or ""))
    except ValueError:
        return False
    return parsed.scheme == "http" and (parsed.hostname or "").lower() in {
        "127.0.0.1", "localhost", "::1",
    }


def _load_dotenv(path: pathlib.Path, env: dict[str, str]) -> None:
    """Load simple KEY=VALUE entries without overwriting the process environment."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip("'\"")
        if key and key not in env:
            env[key] = value


def _private_write(path: pathlib.Path, text: str) -> None:
    """Atomically write a local secret file as mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.is_symlink():
        raise BenchmarkSessionError("le fichier de session ne peut pas être un lien symbolique")
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.write("\n")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def _existing_identity(identity: Any, values: Mapping[str, str]) -> tuple[str, str] | None:
    """Return the first active local pilot identity without exposing it to stdout."""
    database = identity._connect(values)  # local eval helper; same store as server
    try:
        row = database.execute(
            "SELECT email,display_name FROM users WHERE disabled=0 ORDER BY created_at LIMIT 1"
        ).fetchone()
    finally:
        database.close()
    if row is None:
        return None
    return str(row["email"]), str(row["display_name"])


def ensure_local_session(
    *,
    base_url: str = "http://127.0.0.1:8800",
    session_file: pathlib.Path = DEFAULT_SESSION_FILE,
    env: Mapping[str, str] | None = None,
    prefer_existing_identity: bool = True,
) -> dict[str, str]:
    """Create a valid Fluxo session for a loopback benchmark client.

    If the local identity database already contains a pilot user, the new session
    reuses that user's existing workspace.  This matters because managed provider
    accounts and billing state are workspace-scoped.  On a fresh repository a
    dedicated ``benchmark@localhost.invalid`` workspace is created instead.

    The Google token verifier is replaced only inside this local process via the
    dependency-injection hook already used by ``tests/test_identity.py``.  No HTTP
    endpoint or production authentication rule is weakened.
    """
    if not is_loopback_base_url(base_url):
        raise BenchmarkSessionError("la création automatique de session est réservée à localhost")

    values = dict(os.environ if env is None else env)
    _load_dotenv(ROOT / ".env", values)
    values.setdefault("FLUXO_OAUTH_GOOGLE_CLIENT_ID", LOCAL_BENCHMARK_CLIENT_ID)
    # Force a stable local-only audience for the injected verifier; this value is
    # never written back to .env and never changes the running server configuration.
    values["FLUXO_OAUTH_GOOGLE_CLIENT_ID"] = LOCAL_BENCHMARK_CLIENT_ID

    if str(SITE) not in sys.path:
        sys.path.insert(0, str(SITE))
    import identity  # noqa: PLC0415 - path is configured deliberately above

    existing = _existing_identity(identity, values) if prefer_existing_identity else None
    benchmark_tag = hashlib.sha256(
        str(session_file.resolve()).encode("utf-8")
    ).hexdigest()[:12]
    email, name = existing or (
        f"benchmark+{benchmark_tag}@localhost.invalid", "Fluxo Benchmark",
    )
    now = int(time.time())

    def verified_claims(_url: str) -> dict[str, str]:
        return {
            "aud": LOCAL_BENCHMARK_CLIENT_ID,
            "iss": "https://accounts.google.com",
            "email_verified": "true",
            "email": email,
            "name": name,
            "exp": str(now + 600),
        }

    # The token needs only to satisfy the length guard because the injected fetch
    # returns the already-validated synthetic local claim set above.
    synthetic_assertion = "local-benchmark-" + secrets.token_urlsafe(32)
    token, profile = identity.login_google(
        synthetic_assertion,
        values,
        local_request=True,
        fetch=verified_claims,
    )
    _private_write(session_file, f"{identity.SESSION_COOKIE}={token}")
    return {
        "user_id": str(profile["user_id"]),
        "workspace_id": str(profile["workspace_id"]),
        "session_file": str(session_file),
        "reused_existing_identity": "true" if existing else "false",
    }


def load_cookie_header(
    session_file: pathlib.Path,
    *,
    base_url: str,
) -> str:
    """Read a private cookie file, refusing remote transmission or loose modes."""
    if not is_loopback_base_url(base_url):
        raise BenchmarkSessionError("un cookie benchmark local ne peut pas être envoyé à distance")
    try:
        info = session_file.lstat()
    except FileNotFoundError as exc:
        raise BenchmarkSessionError("session benchmark absente") from exc
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise BenchmarkSessionError("fichier de session benchmark invalide")
    if info.st_mode & 0o077:
        raise BenchmarkSessionError("permissions de session trop larges; utilisez chmod 600")
    value = session_file.read_text(encoding="utf-8").strip()
    if not value.startswith("fluxo_session=") or ";" in value or "\n" in value:
        raise BenchmarkSessionError("format de session benchmark invalide")
    return value


def authenticated_account(
    *,
    base_url: str,
    session_file: pathlib.Path,
    timeout: int = 5,
) -> dict[str, Any]:
    """Validate the cookie against the zero-cost ``/api/auth/me`` endpoint."""
    cookie = load_cookie_header(session_file, base_url=base_url)
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/auth/me",
        headers={"Cookie": cookie, "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # nosec B310: loopback-only
            payload = json.loads(response.read().decode("utf-8"))
    except (OSError, ValueError, urllib.error.HTTPError) as exc:
        raise BenchmarkSessionError("le serveur Fluxo local n'a pas validé la session") from exc
    if payload.get("authenticated") is not True or not isinstance(payload.get("account"), dict):
        raise BenchmarkSessionError("session Fluxo expirée ou refusée")
    return dict(payload["account"])


def main() -> int:
    import argparse  # noqa: PLC0415

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8800")
    parser.add_argument("--session-file", type=pathlib.Path, default=DEFAULT_SESSION_FILE)
    parser.add_argument("--check", action="store_true",
                        help="valide une session existante sans en créer une")
    args = parser.parse_args()
    if args.check:
        account = authenticated_account(base_url=args.base_url, session_file=args.session_file)
        print(json.dumps({"authenticated": True, "workspace_id": account.get("workspace_id")},
                         sort_keys=True))
    else:
        info = ensure_local_session(base_url=args.base_url, session_file=args.session_file)
        print(json.dumps({"session_ready": True, **info}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
