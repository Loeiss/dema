"""OOMOL hosted ProjectConnector adapter for managed OAuth.

OOMOL's public Project API currently exposes OAuth link creation and request
status, but not a documented list/delete endpoint.  Fluxo persists only opaque
request/account references to reuse connected accounts.  Deletion stays
fail-closed until OOMOL publishes that lifecycle endpoint.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
import pathlib
import sqlite3
import ssl
import threading
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from eval.managed_action_catalog import ManagedActionCatalog, ManagedCatalogError

from .managed_auth import canonical_from_provider, provider_app


API_ORIGIN = "https://connector.oomol.com/v1"
MAX_RESPONSE_BYTES = 2_000_000
Transport = Callable[[str, str, Mapping[str, str], bytes | None, float], tuple[int, Any]]
_LINK_HOSTS = {
    "gmail": {"accounts.google.com", "connector.oomol.com"},
    "googledrive": {"accounts.google.com", "connector.oomol.com"},
    "googlesheets": {"accounts.google.com", "connector.oomol.com"},
    "hubspot": {"app.hubspot.com", "api.hubapi.com", "connector.oomol.com"},
    "notion": {"api.notion.com", "www.notion.so", "connector.oomol.com"},
    "slack": {"slack.com", "connector.oomol.com"},
}


class OOMOLConfigurationError(RuntimeError):
    """Raised for unsafe or incomplete OOMOL configuration."""


class OOMOLAPIError(RuntimeError):
    """Secret-free provider error."""

    def __init__(self, category: str, status_code: int | None = None):
        self.category = category
        self.status_code = status_code
        super().__init__(f"OOMOL indisponible ({category})")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _environment(value: Any) -> str:
    result = str(value or "development").strip().lower()
    if result not in {"development", "production"}:
        raise OOMOLConfigurationError("OOMOL_ENVIRONMENT invalide")
    return result


def _public_origin(value: Any, environment: str) -> str:
    origin = str(value or "").strip().rstrip("/")
    parsed = urlsplit(origin)
    local = (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    try:
        port = parsed.port
    except ValueError as exc:
        raise OOMOLConfigurationError("origine Fluxo invalide") from exc
    if (
        not origin or parsed.scheme not in {"http", "https"} or not parsed.hostname
        or parsed.username or parsed.password or parsed.query or parsed.fragment
        or parsed.path not in {"", "/"} or (port is not None and not 1 <= port <= 65535)
        or (parsed.scheme != "https" and not (environment == "development" and local))
        or "\\" in origin or any(ord(char) < 32 for char in origin)
    ):
        raise OOMOLConfigurationError("origine Fluxo HTTPS requise")
    return origin


@dataclass(frozen=True)
class OOMOLConfig:
    project_api_key: str = field(repr=False)
    environment: str
    public_base_url: str
    database_path: pathlib.Path

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "OOMOLConfig":
        values = os.environ if env is None else env
        key = str(values.get("OOMOL_PROJECT_API_KEY") or "").strip()
        if not key.startswith("oo_proj_") or len(key) > 2_000 or any(ord(char) < 33 for char in key):
            raise OOMOLConfigurationError("OOMOL_PROJECT_API_KEY absente ou invalide")
        environment = _environment(values.get("OOMOL_ENVIRONMENT"))
        configured = str(values.get("FLUXO_OOMOL_CONNECTION_DB") or "").strip()
        if configured:
            path = pathlib.Path(configured)
        else:
            identity = str(values.get("FLUXO_IDENTITY_DB") or "").strip()
            path = pathlib.Path(identity).with_name("fluxo_oomol_connections.sqlite3") if identity else pathlib.Path(__file__).resolve().parents[2] / "data" / "fluxo_oomol_connections.sqlite3"
        return cls(key, environment, _public_origin(values.get("FLUXO_PUBLIC_BASE_URL"), environment), path)


def public_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    values = os.environ if env is None else env
    try:
        config = OOMOLConfig.from_env(values)
    except OOMOLConfigurationError:
        raw = str(values.get("OOMOL_ENVIRONMENT") or "development").lower()
        return {
            "provider": "oomol", "label": "OOMOL", "ready": False,
            "environment": raw if raw in {"development", "production"} else "invalid",
            "mode": "managed_auth", "connect": True, "accounts": True,
            "disconnect": False, "execution_certified": False,
        }
    return {
        "provider": "oomol", "label": "OOMOL", "ready": True,
        "environment": config.environment, "mode": "managed_auth",
        "connect": True, "accounts": True, "disconnect": False,
        "execution_certified": False,
    }


def _transport(method: str, url: str, headers: Mapping[str, str], body: bytes | None, timeout: float) -> tuple[int, Any]:
    request = Request(url, data=body, method=method, headers=dict(headers))
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310: pinned HTTPS origin
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise OOMOLAPIError("response_too_large", response.status)
            try:
                return int(response.status), json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                raise OOMOLAPIError("invalid_response", response.status) from exc
    except HTTPError as exc:
        category = "auth" if exc.code in {401, 403} else "rate_limit" if exc.code == 429 else "not_found" if exc.code == 404 else "upstream"
        raise OOMOLAPIError(category, int(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise OOMOLAPIError("network") from None


def _external_user_id(workspace_id: str) -> str:
    value = str(workspace_id or "").strip()
    if not value or len(value) > 200:
        raise ValueError("workspace_id invalide")
    return "fxo_" + hashlib.sha256(f"fluxo:oomol:v1:{value}".encode()).hexdigest()


def _safe_authorization_url(value: Any, service: str) -> str:
    link = str(value or "").strip()
    parsed = urlsplit(link)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (
        not link or len(link) > 25_000 or parsed.scheme != "https"
        or parsed.username or parsed.password or parsed.port not in {None, 443}
        or host not in _LINK_HOSTS.get(service, set()) or parsed.fragment
        or "\\" in link or any(ord(char) < 32 for char in link)
    ):
        raise OOMOLAPIError("invalid_connect_link")
    return link


class _ReferenceStore:
    """Persist opaque OOMOL request refs; never credentials or provider output."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self._lock = threading.Lock()

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("""
            CREATE TABLE IF NOT EXISTS oomol_connection_refs (
              request_id TEXT PRIMARY KEY,
              workspace_digest TEXT NOT NULL,
              app TEXT NOT NULL,
              account_id TEXT,
              status TEXT NOT NULL,
              created_at INTEGER NOT NULL DEFAULT (unixepoch())
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS oomol_refs_workspace ON oomol_connection_refs(workspace_digest)")
        for candidate in (self.path, self.path.with_name(self.path.name + "-wal"), self.path.with_name(self.path.name + "-shm")):
            if candidate.exists():
                try:
                    candidate.chmod(0o600)
                except OSError:
                    pass
        return db

    def save(self, workspace_digest: str, app: str, request_id: str, status: str, account_id: str | None = None) -> None:
        with self._lock, self._connect() as db:
            db.execute(
                "INSERT INTO oomol_connection_refs(request_id,workspace_digest,app,account_id,status) VALUES(?,?,?,?,?) "
                "ON CONFLICT(request_id) DO UPDATE SET account_id=excluded.account_id,status=excluded.status",
                (request_id, workspace_digest, app, account_id, status),
            )

    def rows(self, workspace_digest: str, app: str | None = None) -> list[sqlite3.Row]:
        with self._lock, self._connect() as db:
            if app is None:
                return list(db.execute("SELECT * FROM oomol_connection_refs WHERE workspace_digest=? ORDER BY created_at", (workspace_digest,)))
            return list(db.execute("SELECT * FROM oomol_connection_refs WHERE workspace_digest=? AND app=? ORDER BY created_at", (workspace_digest, app)))


class OOMOLProvider:
    """Direct Python client for the documented hosted ProjectConnector wire API."""

    def __init__(self, config: OOMOLConfig, *, transport: Transport | None = None,
                 timeout: float = 20.0, store: _ReferenceStore | None = None,
                 catalog: ManagedActionCatalog | None = None):
        self.config = config
        self._transport = transport or _transport
        self._timeout = timeout
        self._store = store or _ReferenceStore(config.database_path)
        self._catalog = catalog or ManagedActionCatalog()

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "OOMOLProvider":
        return cls(OOMOLConfig.from_env(env), **kwargs)

    def public_status(self) -> dict[str, Any]:
        return public_status({
            "OOMOL_PROJECT_API_KEY": self.config.project_api_key,
            "OOMOL_ENVIRONMENT": self.config.environment,
            "FLUXO_PUBLIC_BASE_URL": self.config.public_base_url,
            "FLUXO_OOMOL_CONNECTION_DB": str(self.config.database_path),
        })

    def _request(self, method: str, path: str, *, payload: Mapping[str, Any] | None = None) -> Any:
        headers = {"Accept": "application/json", "Authorization": f"Bearer {self.config.project_api_key}"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(dict(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        status, response = self._transport(method, API_ORIGIN + path, headers, body, self._timeout)
        if not 200 <= int(status) < 300 or not isinstance(response, Mapping):
            raise OOMOLAPIError("request_rejected", int(status))
        data = response.get("data", response)
        if not isinstance(data, Mapping):
            raise OOMOLAPIError("invalid_response", int(status))
        return data

    def create_connect_link(self, workspace_id: str, app: str) -> str:
        external = _external_user_id(workspace_id)
        native = provider_app("oomol", app)
        data = self._request("POST", "/saas/connected-accounts/link", payload={
            "userId": external, "service": native,
            "returnUri": f"{self.config.public_base_url}/profil.html?integration=connected&vault=oomol",
        })
        if str(data.get("externalUserId") or "") != external or str(data.get("service") or "") != native:
            raise OOMOLAPIError("ownership_mismatch")
        request_id = str(data.get("id") or "")
        if not request_id or len(request_id) > 240:
            raise OOMOLAPIError("invalid_connection_request")
        self._store.save(external, native, request_id, str(data.get("status") or "initiated"), None)
        return _safe_authorization_url(data.get("authorizationUrl"), native)

    def list_accounts(self, workspace_id: str, app: str | None = None) -> list[dict[str, Any]]:
        external = _external_user_id(workspace_id)
        native = provider_app("oomol", app) if app is not None else None
        result = []
        for row in self._store.rows(external, native):
            data = self._request("GET", f"/saas/connection-requests/{quote(str(row['request_id']), safe='')}")
            if str(data.get("externalUserId") or "") != external or str(data.get("service") or "") != str(row["app"]):
                continue
            status = str(data.get("status") or "").lower()
            account_id = str(data.get("connectedAccountId") or "") or None
            self._store.save(external, str(row["app"]), str(row["request_id"]), status, account_id)
            if status != "connected" or not account_id or canonical_from_provider("oomol", row["app"]) is None:
                continue
            result.append({
                "id": account_id, "name": "Compte autorisé", "app": str(row["app"]),
                "healthy": True, "dead": False, "disconnect_supported": False,
            })
        return result

    def delete_account(self, workspace_id: str, account_id: str) -> None:
        # The hosted ProjectConnector SDK (audited 2026-08-11) has no public
        # revoke/delete method. Never pretend a local forget revoked OAuth.
        raise NotImplementedError("déconnexion OOMOL non publiée : gérez-la dans OOMOL")

    def effect_for_action(self, component_key: str, component_version: str) -> str | None:
        """Return only an operator-reviewed effect."""
        try:
            return self._catalog.require("oomol", component_key, component_version).effect.value
        except ManagedCatalogError:
            return None

    def action_is_idempotent(self, component_key: str, component_version: str) -> bool:
        try:
            return self._catalog.require("oomol", component_key, component_version).idempotent
        except ManagedCatalogError:
            return False

    def action_delivery_semantics(self, component_key: str, component_version: str) -> str | None:
        """Return the operator-reviewed retry contract for this write."""
        try:
            return self._catalog.require(
                "oomol", component_key, component_version,
            ).write_delivery_semantics
        except ManagedCatalogError:
            return None

    def execute_action(
        self, workspace_id: str, component_key: str, component_version: str,
        account_ref: str | None, inputs: Mapping[str, Any],
    ) -> Any:
        """Execute one reviewed hosted ProjectConnector action."""
        contract = self._catalog.require("oomol", component_key, component_version)
        if not account_ref:
            raise OOMOLAPIError("account_required")
        native_app = provider_app("oomol", contract.app)
        accounts = self.list_accounts(workspace_id, contract.app)
        if account_ref not in {
            str(account["id"]) for account in accounts
            if str(account.get("app") or "") == native_app and account.get("healthy") is True
        }:
            raise OOMOLAPIError("account_not_owned", 403)
        data = self._request(
            "POST", f"/saas/actions/{quote(contract.provider_action, safe='')}",
            payload={
                "userId": _external_user_id(workspace_id),
                "service": native_app,
                "connectedAccountId": account_ref,
                "input": contract.validate_inputs(inputs),
            },
        )
        if str(data.get("actionId") or "") != contract.provider_action:
            raise OOMOLAPIError("action_contract_changed")
        return data.get("output")
