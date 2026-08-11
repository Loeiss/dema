"""Minimal, reversible Pipedream Connect adapter for Fluxo.

The adapter deliberately owns no customer OAuth credential. Pipedream keeps the
credential and Fluxo stores only opaque account references inside its neutral
automation IR. Every user identity is derived from the authenticated Fluxo
workspace on the server; callers cannot supply an ``external_user_id``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import ssl
import threading
import time
from typing import Any, Callable, Iterable, Mapping
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener


API_ORIGIN = "https://api.pipedream.com"
# Pipedream documents granular Connect scopes, but its live action discovery
# endpoints currently return 403 with ``connect:actions:*`` while accepting
# ``connect:*``. This remains bounded to the Connect project (never the
# workspace-wide ``*`` scope) and is still narrowed again by Fluxo's exact
# read-action allow-list before any action can run.
SERVER_SCOPE = "connect:*"
CONNECT_SCOPE = "connect:accounts:read connect:accounts:write"
CONNECT_TTL_SECONDS = 600
MAX_RESPONSE_BYTES = 2_000_000

_PROJECT_RE = re.compile(r"^proj_[A-Za-z0-9]+$")
_ACCOUNT_RE = re.compile(r"^apn_[A-Za-z0-9_-]{1,180}$")
_APP_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,99}$")
_COMPONENT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,180}$")
_VERSION_RE = re.compile(r"^[0-9]+(?:\.[0-9]+){1,3}(?:-[0-9A-Za-z.-]+)?$")
_DYNAMIC_PROPS_RE = re.compile(r"^[A-Za-z0-9_-]{1,200}$")
_UNPINNED = {"latest", "current", "stable", "next", "main", "master", "head"}

Transport = Callable[
    [str, str, Mapping[str, str], bytes | None, float],
    tuple[int, Any],
]


class PipedreamConfigurationError(RuntimeError):
    """Raised for an incomplete or unsafe server-side configuration."""


class PipedreamAPIError(RuntimeError):
    """Secret-free error raised at the provider boundary."""

    def __init__(self, category: str, status_code: int | None = None):
        self.category = category
        self.status_code = status_code
        super().__init__(f"Pipedream indisponible ({category})")


class _NoRedirect(HTTPRedirectHandler):
    """API calls must never forward bearer headers to a redirected host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401, ANN001
        return None


def _safe_environment(value: Any) -> str:
    environment = str(value or "development").strip().lower()
    if environment not in {"development", "production"}:
        raise PipedreamConfigurationError("PIPEDREAM_ENVIRONMENT doit valoir development ou production")
    return environment


def _public_origin(value: Any, environment: str) -> str:
    origin = str(value or "").strip().rstrip("/")
    parsed = urlsplit(origin)
    try:
        parsed_port = parsed.port
    except ValueError as exc:
        raise PipedreamConfigurationError("FLUXO_PUBLIC_BASE_URL contient un port invalide") from exc
    local = (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    if (
        not origin
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or "\\" in origin
        or any(ord(char) < 32 for char in origin)
        or parsed.path not in {"", "/"}
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
        or parsed_port is not None and not 1 <= parsed_port <= 65535
        or (parsed.scheme != "https" and not (environment == "development" and local))
    ):
        raise PipedreamConfigurationError(
            "FLUXO_PUBLIC_BASE_URL doit être une origine HTTPS exacte (HTTP local permis en développement)"
        )
    return origin


@dataclass(frozen=True)
class PipedreamConfig:
    """Validated server-only configuration."""

    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    project_id: str = field(repr=False)
    environment: str
    public_base_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "PipedreamConfig":
        """Load and validate settings without ever echoing a secret."""
        values = env if env is not None else os.environ
        client_id = str(values.get("PIPEDREAM_CLIENT_ID") or "").strip()
        client_secret = str(values.get("PIPEDREAM_CLIENT_SECRET") or "").strip()
        project_id = str(values.get("PIPEDREAM_PROJECT_ID") or "").strip()
        environment = _safe_environment(values.get("PIPEDREAM_ENVIRONMENT"))
        if not client_id or len(client_id) > 300:
            raise PipedreamConfigurationError("PIPEDREAM_CLIENT_ID absent ou invalide")
        if not client_secret or len(client_secret) > 1000:
            raise PipedreamConfigurationError("PIPEDREAM_CLIENT_SECRET absent ou invalide")
        if not _PROJECT_RE.fullmatch(project_id):
            raise PipedreamConfigurationError("PIPEDREAM_PROJECT_ID absent ou invalide")
        return cls(
            client_id=client_id,
            client_secret=client_secret,
            project_id=project_id,
            environment=environment,
            public_base_url=_public_origin(values.get("FLUXO_PUBLIC_BASE_URL"), environment),
        )


def public_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Return a browser-safe readiness summary, never project or client IDs."""
    values = env if env is not None else os.environ
    try:
        config = PipedreamConfig.from_env(values)
        _read_action_allowlist(values.get("PIPEDREAM_READ_ACTIONS"))
    except PipedreamConfigurationError:
        raw_environment = str(values.get("PIPEDREAM_ENVIRONMENT") or "development").lower()
        environment = raw_environment if raw_environment in {"development", "production"} else "invalid"
        return {
            "provider": "pipedream",
            "label": "Applications connectées",
            "ready": False,
            "environment": environment,
            "mode": "managed_auth",
        }
    return {
        "provider": "pipedream",
        "label": "Applications connectées",
        "ready": True,
        "environment": config.environment,
        "mode": "managed_auth",
    }


def _default_transport(
    method: str,
    url: str,
    headers: Mapping[str, str],
    body: bytes | None,
    timeout: float,
) -> tuple[int, Any]:
    """Perform one verified-TLS JSON call with redirects disabled."""
    request = Request(url, data=body, method=method, headers=dict(headers))
    opener = build_opener(
        _NoRedirect(),
        HTTPSHandler(context=ssl.create_default_context()),
    )
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310: fixed HTTPS host
            raw = response.read(MAX_RESPONSE_BYTES + 1)
            if len(raw) > MAX_RESPONSE_BYTES:
                raise PipedreamAPIError("response_too_large", response.status)
            try:
                payload = json.loads(raw or b"{}")
            except (TypeError, json.JSONDecodeError) as exc:
                raise PipedreamAPIError("invalid_response", response.status) from exc
            return int(response.status), payload
    except HTTPError as exc:
        category = (
            "auth" if exc.code in {401, 403}
            else "rate_limit" if exc.code == 429
            else "not_found" if exc.code == 404
            else "upstream" if exc.code >= 500
            else "request_rejected"
        )
        raise PipedreamAPIError(category, int(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        # urllib exceptions can contain request details. The fixed endpoint is
        # safe, but retaining the provider exception as ``__cause__`` creates a
        # future logging footgun if headers or query parameters ever change.
        raise PipedreamAPIError("network") from None


def _workspace_external_id(workspace_id: str) -> str:
    """Create a stable opaque Pipedream user ID from a server workspace UUID."""
    if not isinstance(workspace_id, str) or not workspace_id.strip() or len(workspace_id) > 200:
        raise ValueError("workspace_id invalide")
    digest = hashlib.sha256(f"fluxo:pipedream:v1:{workspace_id.strip()}".encode()).hexdigest()
    return f"fxw_{digest}"


def _trusted_connect_link(value: Any) -> str:
    link = str(value or "").strip()
    if not link or len(link) > 25_000 or "\\" in link \
            or any(ord(char) < 32 for char in link):
        raise PipedreamAPIError("invalid_connect_link")
    try:
        parsed = urlsplit(link)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        params = parse_qsl(
            parsed.query,
            keep_blank_values=True,
            max_num_fields=50,
        )
        port = parsed.port
    except (TypeError, ValueError):
        raise PipedreamAPIError("invalid_connect_link") from None
    values: dict[str, list[str]] = {}
    for key, item in params:
        values.setdefault(key, []).append(item)
    apps = values.get("app", [])
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or port not in {None, 443}
        or hostname != "pipedream.com"
        or parsed.path != "/_static/connect.html"
        or parsed.fragment
        or len(values.get("token", [])) != 1
        or not values["token"][0]
        or len(values["token"][0]) > 20_000
        or values.get("connectLink") != ["true"]
        or len(apps) > 1
        or (apps and not _APP_RE.fullmatch(apps[0]))
    ):
        raise PipedreamAPIError("invalid_connect_link")
    return link


def _app_slug(value: Any) -> str:
    """Return one exact Pipedream app slug suitable for a Connect Link."""
    app = str(value or "").strip()
    if not _APP_RE.fullmatch(app):
        raise ValueError("app doit être un identifiant Pipedream explicite")
    return app


def _connect_link_for_app(value: Any, app: Any) -> str:
    """Bind a trusted Connect Link to an exact app without string concatenation."""
    link = _trusted_connect_link(value)
    slug = _app_slug(app)
    parsed = urlsplit(link)
    query = [(key, item) for key, item in parse_qsl(
        parsed.query, keep_blank_values=True,
    ) if key != "app"]
    query.append(("app", slug))
    bound = urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urlencode(query, doseq=True),
        parsed.fragment,
    ))
    return _trusted_connect_link(bound)


def _pinned_component(component_key: str, version: str) -> tuple[str, str]:
    key = str(component_key or "").strip()
    pinned = str(version or "").strip()
    if not _COMPONENT_RE.fullmatch(key):
        raise ValueError("component_key invalide")
    if pinned.lower() in _UNPINNED or not _VERSION_RE.fullmatch(pinned):
        raise ValueError("component_version doit être une version exacte")
    return key, pinned


def _read_action_allowlist(value: Any) -> frozenset[tuple[str, str]]:
    """Parse exact, audited read contracts from a server-only setting."""
    contracts: set[tuple[str, str]] = set()
    for raw in str(value or "").split(","):
        item = raw.strip()
        if not item:
            continue
        if "@" not in item:
            raise PipedreamConfigurationError(
                "PIPEDREAM_READ_ACTIONS doit contenir composant@version exacte"
            )
        component_key, version = item.rsplit("@", 1)
        try:
            contracts.add(_pinned_component(component_key, version))
        except ValueError as exc:
            raise PipedreamConfigurationError(
                "PIPEDREAM_READ_ACTIONS contient un contrat invalide"
            ) from exc
    return frozenset(contracts)


def _contains_auth_reference(value: Any) -> bool:
    if isinstance(value, Mapping):
        for key, item in value.items():
            if re.sub(r"[^a-z0-9]", "", str(key).lower()) == "authprovisionid":
                return True
            if _contains_auth_reference(item):
                return True
    elif isinstance(value, (list, tuple)):
        return any(_contains_auth_reference(item) for item in value)
    return False


class PipedreamProvider:
    """Server-side Pipedream Connect client with workspace ownership checks."""

    def __init__(
        self,
        config: PipedreamConfig,
        *,
        transport: Transport | None = None,
        clock: Callable[[], float] = time.time,
        timeout: float = 20.0,
        read_action_allowlist: Iterable[tuple[str, str]] | None = None,
    ):
        self.config = config
        self._transport = transport or _default_transport
        self._clock = clock
        self._timeout = timeout
        configured_contracts = (
            _read_action_allowlist(os.environ.get("PIPEDREAM_READ_ACTIONS"))
            if read_action_allowlist is None
            else frozenset(_pinned_component(key, version)
                           for key, version in read_action_allowlist)
        )
        self._read_actions = configured_contracts
        self._token = ""
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

    @classmethod
    def from_env(
        cls,
        env: Mapping[str, str] | None = None,
        **kwargs: Any,
    ) -> "PipedreamProvider":
        """Build a provider from validated environment values."""
        values = env if env is not None else os.environ
        if "read_action_allowlist" not in kwargs:
            kwargs["read_action_allowlist"] = _read_action_allowlist(
                values.get("PIPEDREAM_READ_ACTIONS")
            )
        return cls(PipedreamConfig.from_env(values), **kwargs)

    def public_status(self) -> dict[str, Any]:
        """Return this configured instance's non-secret status."""
        return {
            "provider": "pipedream",
            "label": "Applications connectées",
            "ready": True,
            "environment": self.config.environment,
            "mode": "managed_auth",
        }

    def effect_for_action(self, component_key: str, component_version: str) -> str | None:
        """Return a trusted effect only for an exact contract audited by Fluxo."""
        key, version = _pinned_component(component_key, component_version)
        return "read" if (key, version) in self._read_actions else None

    def _request(
        self,
        method: str,
        path: str,
        *,
        query: Mapping[str, Any] | None = None,
        payload: Mapping[str, Any] | None = None,
        authenticated: bool = True,
    ) -> Any:
        url = f"{API_ORIGIN}{path}"
        if query:
            url += "?" + urlencode({key: value for key, value in query.items() if value is not None})
        headers = {"Accept": "application/json"}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        if authenticated:
            headers["Authorization"] = f"Bearer {self._server_access_token()}"
            headers["x-pd-environment"] = self.config.environment
        body = None if payload is None else json.dumps(
            dict(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":")
        ).encode("utf-8")
        status, response = self._transport(method, url, headers, body, self._timeout)
        if not 200 <= int(status) < 300:
            raise PipedreamAPIError("request_rejected", int(status))
        if not isinstance(response, (dict, list)):
            raise PipedreamAPIError("invalid_response", int(status))
        return response

    def _server_access_token(self) -> str:
        now = self._clock()
        if self._token and now < self._token_expires_at:
            return self._token
        with self._token_lock:
            now = self._clock()
            if self._token and now < self._token_expires_at:
                return self._token
            response = self._request(
                "POST",
                "/v1/oauth/token",
                payload={
                    "grant_type": "client_credentials",
                    "client_id": self.config.client_id,
                    "client_secret": self.config.client_secret,
                    "scope": SERVER_SCOPE,
                },
                authenticated=False,
            )
            token = str(response.get("access_token") or "") if isinstance(response, dict) else ""
            try:
                expires_in = int(response.get("expires_in") or 3600)
            except (TypeError, ValueError):
                expires_in = 3600
            if not token or len(token) > 10_000:
                raise PipedreamAPIError("invalid_token_response")
            self._token = token
            self._token_expires_at = now + max(1, expires_in - 60)
            return token

    @property
    def _connect_path(self) -> str:
        return f"/v1/connect/{self.config.project_id}"

    def create_connect_token(self, workspace_id: str, app: str) -> dict[str, str]:
        """Create a ten-minute account-only Connect token for one app/workspace."""
        app_slug = _app_slug(app)
        response = self._request(
            "POST",
            f"{self._connect_path}/tokens",
            payload={
                "external_user_id": _workspace_external_id(workspace_id),
                "allowed_origins": [self.config.public_base_url],
                "expires_in": CONNECT_TTL_SECONDS,
                "scope": CONNECT_SCOPE,
                "success_redirect_uri": f"{self.config.public_base_url}/profil.html?integration=connected",
                "error_redirect_uri": f"{self.config.public_base_url}/profil.html?integration=error",
                "allow_progressive_scopes": False,
            },
        )
        if not isinstance(response, dict):
            raise PipedreamAPIError("invalid_response")
        token = str(response.get("token") or "")
        expires_at = str(response.get("expires_at") or "")
        link = _connect_link_for_app(response.get("connect_link_url"), app_slug)
        if not token or len(token) > 20_000 or not expires_at:
            raise PipedreamAPIError("invalid_connect_token")
        return {"token": token, "expires_at": expires_at, "connect_link_url": link}

    def create_connect_link(self, workspace_id: str, app: str) -> str:
        """Return an app-bound hosted link; the server token remains private."""
        return self.create_connect_token(workspace_id, app)["connect_link_url"]

    @staticmethod
    def _public_account(raw: Mapping[str, Any], external_id: str) -> dict[str, Any] | None:
        if str(raw.get("external_id") or "") != external_id:
            return None
        account_id = str(raw.get("id") or "")
        if not _ACCOUNT_RE.fullmatch(account_id):
            return None
        app = raw.get("app") if isinstance(raw.get("app"), Mapping) else {}
        app_slug = str(app.get("name_slug") or "")[:100]
        app_label = str(app.get("name") or app_slug or "Application")[:120]
        return {
            "id": account_id,
            "name": str(raw.get("name") or "Compte autorisé")[:160],
            "app": app_slug,
            "app_label": app_label,
            "healthy": raw.get("healthy") is True,
            "dead": raw.get("dead") is True,
            "authorized_scopes": [
                str(scope)[:160] for scope in (raw.get("authorized_scopes") or [])
                if isinstance(scope, str)
            ][:100],
        }

    def list_accounts(self, workspace_id: str, app: str | None = None) -> list[dict[str, Any]]:
        """List only secret-free accounts belonging to the workspace."""
        external_id = _workspace_external_id(workspace_id)
        if app is not None and not _COMPONENT_RE.fullmatch(str(app)):
            raise ValueError("app invalide")
        response = self._request(
            "GET",
            f"{self._connect_path}/accounts",
            query={
                "external_user_id": external_id,
                "app": app,
                "include_credentials": "false",
                "limit": 100,
            },
        )
        rows = response.get("data") if isinstance(response, dict) else None
        if not isinstance(rows, list):
            raise PipedreamAPIError("invalid_response")
        public: list[dict[str, Any]] = []
        for raw in rows:
            if isinstance(raw, Mapping):
                account = self._public_account(raw, external_id)
                if account is not None:
                    public.append(account)
        return public

    def delete_account(self, workspace_id: str, account_id: str) -> None:
        """Delete an account only after proving workspace ownership."""
        if not _ACCOUNT_RE.fullmatch(str(account_id or "")):
            raise ValueError("account_id invalide")
        owned = {account["id"] for account in self.list_accounts(workspace_id)}
        if account_id not in owned:
            raise LookupError("compte introuvable dans cet espace")
        self._request("DELETE", f"{self._connect_path}/accounts/{quote(account_id, safe='')}")

    def list_actions(self, app: str, *, limit: int = 100) -> list[dict[str, Any]]:
        """Discover public action definitions; no account data is involved."""
        if not _COMPONENT_RE.fullmatch(str(app or "")):
            raise ValueError("app invalide")
        response = self._request(
            "GET",
            f"{self._connect_path}/actions",
            query={"app": app, "registry": "public", "limit": min(max(int(limit), 1), 100)},
        )
        rows = response.get("data") if isinstance(response, dict) else None
        if not isinstance(rows, list):
            raise PipedreamAPIError("invalid_response")
        return [dict(row) for row in rows if isinstance(row, Mapping)]

    def retrieve_action(self, component_key: str, component_version: str) -> dict[str, Any]:
        """Retrieve one exact action version."""
        key, version = _pinned_component(component_key, component_version)
        response = self._request(
            "GET",
            f"{self._connect_path}/actions/{quote(key, safe='')}",
            query={"version": version},
        )
        if not isinstance(response, dict):
            raise PipedreamAPIError("invalid_response")
        definition = response.get("data") or response
        if not isinstance(definition, Mapping):
            raise PipedreamAPIError("invalid_response")
        result = dict(definition)
        if str(result.get("key") or result.get("id") or "") != key \
                or str(result.get("version") or "") != version:
            raise PipedreamAPIError("component_contract_mismatch")
        return result

    @staticmethod
    def _app_prop_name(definition: Mapping[str, Any]) -> str | None:
        props = definition.get("configurable_props") or definition.get("configurableProps") or []
        for prop in props if isinstance(props, list) else []:
            if not isinstance(prop, Mapping):
                continue
            prop_type = str(prop.get("type") or "").lower()
            name = str(prop.get("name") or "")
            if (prop_type == "app" or prop_type.endswith("_app")) and _COMPONENT_RE.fullmatch(name):
                return name
        return None

    def execute_action(
        self,
        workspace_id: str,
        component_key: str,
        component_version: str,
        account_ref: str | None,
        inputs: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Execute one pinned action after enforcing account ownership.

        This method is intentionally not exposed as a public HTTP route. The
        sandbox router calls it only for steps classified as ``read``.
        """
        key, version = _pinned_component(component_key, component_version)
        if self.effect_for_action(key, version) != "read":
            # Pipedream annotations are hints, not a security boundary. Refuse
            # before account lookup or actions/run unless Fluxo audited this
            # exact component version as read-only.
            raise PipedreamAPIError("unverified_action_effect")
        if not isinstance(inputs, Mapping):
            raise ValueError("inputs doit être un objet")
        if _contains_auth_reference(inputs):
            raise ValueError("authProvisionId doit venir du coffre Fluxo")
        try:
            configured_props = json.loads(json.dumps(dict(inputs), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ValueError("inputs JSON invalides") from exc
        dynamic_props_id = configured_props.pop("_dynamic_props_id", None)
        if dynamic_props_id is not None and not _DYNAMIC_PROPS_RE.fullmatch(str(dynamic_props_id)):
            raise ValueError("dynamic_props_id invalide")

        definition = self.retrieve_action(key, version)
        annotations = definition.get("annotations")
        if not isinstance(annotations, Mapping) \
                or annotations.get("readOnlyHint") is not True \
                or annotations.get("destructiveHint") is not False:
            raise PipedreamAPIError("action_read_contract_changed")
        app_prop = self._app_prop_name(definition)
        if account_ref is not None:
            if not _ACCOUNT_RE.fullmatch(str(account_ref)):
                raise ValueError("account_ref invalide")
            owned = {account["id"] for account in self.list_accounts(workspace_id)}
            if account_ref not in owned:
                raise LookupError("compte introuvable dans cet espace")
            if not app_prop:
                raise PipedreamAPIError("action_account_contract")
            configured_props[app_prop] = {"authProvisionId": account_ref}
        elif app_prop:
            raise ValueError("cette action exige un compte connecté")

        payload: dict[str, Any] = {
            "id": key,
            "version": version,
            "external_user_id": _workspace_external_id(workspace_id),
            "configured_props": configured_props,
        }
        if dynamic_props_id is not None:
            payload["dynamic_props_id"] = dynamic_props_id
        response = self._request("POST", f"{self._connect_path}/actions/run", payload=payload)
        if not isinstance(response, dict):
            raise PipedreamAPIError("invalid_response")
        return {
            "exports": response.get("exports"),
            "os": response.get("os"),
            "ret": response.get("ret"),
            "stash_id": response.get("stash_id"),
        }
