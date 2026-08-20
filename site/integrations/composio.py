"""Composio Managed Auth adapter with strict workspace isolation.

Fluxo never requests or returns credential state.  It uses Composio Connect
Links, lists accounts by an opaque workspace-derived user id, and verifies that
same owner again before deletion.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
import re
import ssl
import threading
from typing import Any, Callable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from eval.automation_ir import Effect
from eval.managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
from eval.managed_trigger_catalog import ManagedTriggerCatalog
from eval.action_catalog_sync import CatalogSyncError, candidate_contract_metadata
from eval.semantic_contracts import SemanticContractError, validate_read_semantics

from .managed_auth import canonical_from_provider, composio_app, provider_app


API_ORIGIN = "https://backend.composio.dev"
MAX_RESPONSE_BYTES = 2_000_000
Transport = Callable[[str, str, Mapping[str, str], bytes | None, float], tuple[int, Any]]
SecretValidator = Callable[[str, float], Mapping[str, Any]]

_TELEGRAM_TOKEN_RE = re.compile(r"^[1-9][0-9]{4,19}:[A-Za-z0-9_-]{20,200}$")
_CATALOG_CURSOR_RE = re.compile(r"^[A-Za-z0-9_=-]{1,512}$")
_MAX_CONNECTED_ACCOUNT_PAGES = 25


class ComposioConfigurationError(RuntimeError):
    """Raised for unsafe or incomplete server configuration."""


class ComposioAPIError(RuntimeError):
    """Secret-free provider error."""

    def __init__(self, category: str, status_code: int | None = None):
        self.category = category
        self.status_code = status_code
        super().__init__(f"Composio indisponible ({category})")


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _environment(value: Any) -> str:
    environment = str(value or "development").strip().lower()
    if environment not in {"development", "production"}:
        raise ComposioConfigurationError("COMPOSIO_ENVIRONMENT invalide")
    return environment


def _public_origin(value: Any, environment: str) -> str:
    origin = str(value or "").strip().rstrip("/")
    parsed = urlsplit(origin)
    local = (parsed.hostname or "").lower() in {"localhost", "127.0.0.1", "::1"}
    try:
        port = parsed.port
    except ValueError as exc:
        raise ComposioConfigurationError("origine Fluxo invalide") from exc
    if (
        not origin or parsed.username or parsed.password or parsed.query or parsed.fragment
        or parsed.path not in {"", "/"} or parsed.scheme not in {"http", "https"}
        or not parsed.hostname or (port is not None and not 1 <= port <= 65535)
        or (parsed.scheme != "https" and not (environment == "development" and local))
        or "\\" in origin or any(ord(char) < 32 for char in origin)
    ):
        raise ComposioConfigurationError("origine Fluxo HTTPS requise")
    return origin


@dataclass(frozen=True)
class ComposioConfig:
    api_key: str = field(repr=False)
    environment: str
    public_base_url: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "ComposioConfig":
        values = os.environ if env is None else env
        key = str(values.get("COMPOSIO_API_KEY") or "").strip()
        if not key or len(key) > 2_000 or any(ord(char) < 33 for char in key):
            raise ComposioConfigurationError("COMPOSIO_API_KEY absente ou invalide")
        environment = _environment(values.get("COMPOSIO_ENVIRONMENT"))
        return cls(key, environment, _public_origin(values.get("FLUXO_PUBLIC_BASE_URL"), environment))


def public_status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    try:
        config = ComposioConfig.from_env(env)
    except ComposioConfigurationError:
        raw = str((os.environ if env is None else env).get("COMPOSIO_ENVIRONMENT") or "development").lower()
        return {
            "provider": "composio", "label": "Composio", "ready": False,
            "environment": raw if raw in {"development", "production"} else "invalid",
            "mode": "managed_auth", "connect": True, "accounts": True,
            "disconnect": True, "execution_certified": False,
        }
    return {
        "provider": "composio", "label": "Composio", "ready": True,
        "environment": config.environment, "mode": "managed_auth",
        "connect": True, "accounts": True, "disconnect": True,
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
                raise ComposioAPIError("response_too_large", response.status)
            try:
                return int(response.status), json.loads(raw or b"{}")
            except json.JSONDecodeError as exc:
                raise ComposioAPIError("invalid_response", response.status) from exc
    except HTTPError as exc:
        category = "auth" if exc.code in {401, 403} else "rate_limit" if exc.code == 429 else "not_found" if exc.code == 404 else "upstream"
        raise ComposioAPIError(category, int(exc.code)) from None
    except (URLError, TimeoutError, OSError):
        raise ComposioAPIError("network") from None


def _validate_telegram_token(token: str, timeout: float) -> Mapping[str, Any]:
    """Validate a BotFather token without persisting or reflecting it.

    Telegram necessarily places the bot token in the API path.  The request is
    made directly over verified TLS, without redirects, and neither the URL nor
    Telegram's response is ever logged or returned to the browser.
    """
    if not _TELEGRAM_TOKEN_RE.fullmatch(token):
        raise ComposioAPIError("invalid_credentials", 400)
    try:
        import certifi
        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        context = ssl.create_default_context()
    request = Request(
        f"https://api.telegram.org/bot{token}/getMe",
        data=b"",
        method="POST",
        headers={"Accept": "application/json"},
    )
    opener = build_opener(_NoRedirect(), HTTPSHandler(context=context))
    try:
        with opener.open(request, timeout=timeout) as response:  # nosec B310: pinned HTTPS host
            raw = response.read(100_001)
            if len(raw) > 100_000:
                raise ComposioAPIError("invalid_credentials", 400)
            payload = json.loads(raw or b"{}")
    except HTTPError as exc:
        raise ComposioAPIError("invalid_credentials", int(exc.code)) from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise ComposioAPIError("network") from None
    result = payload.get("result") if isinstance(payload, Mapping) else None
    if payload.get("ok") is not True or not isinstance(result, Mapping) \
            or not isinstance(result.get("id"), int) or result.get("is_bot") is not True:
        raise ComposioAPIError("invalid_credentials", 400)
    return {"valid": True}


def _external_user_id(workspace_id: str) -> str:
    value = str(workspace_id or "").strip()
    if not value or len(value) > 200:
        raise ValueError("workspace_id invalide")
    return "fxc_" + hashlib.sha256(f"fluxo:composio:v1:{value}".encode()).hexdigest()


def _safe_link(value: Any) -> str:
    link = str(value or "").strip()
    parsed = urlsplit(link)
    if (
        not link or len(link) > 25_000 or parsed.scheme != "https"
        or (parsed.hostname or "").lower().rstrip(".") != "connect.composio.dev"
        or parsed.username or parsed.password or parsed.port not in {None, 443}
        or not parsed.path.startswith("/link/") or len(parsed.path) > 1_000
        or parsed.fragment or "\\" in link or any(ord(char) < 32 for char in link)
    ):
        raise ComposioAPIError("invalid_connect_link")
    return link


class ComposioProvider:
    """Small REST client for the documented v3.1 Managed Auth lifecycle."""

    def __init__(self, config: ComposioConfig, *, transport: Transport | None = None,
                 timeout: float = 20.0, catalog: ManagedActionCatalog | None = None,
                 telegram_validator: SecretValidator | None = None):
        self.config = config
        self._transport = transport or _transport
        self._timeout = timeout
        self._auth_configs: dict[str, str] = {}
        self._auth_config_lock = threading.Lock()
        self._catalog = catalog or ManagedActionCatalog()
        self._catalog_lock = threading.RLock()
        self._telegram_validator = telegram_validator or _validate_telegram_token

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "ComposioProvider":
        return cls(ComposioConfig.from_env(env), **kwargs)

    def public_status(self) -> dict[str, Any]:
        return public_status({
            "COMPOSIO_API_KEY": self.config.api_key,
            "COMPOSIO_ENVIRONMENT": self.config.environment,
            "FLUXO_PUBLIC_BASE_URL": self.config.public_base_url,
        })

    def replace_catalog(self, catalog: ManagedActionCatalog) -> None:
        """Atomically expose a newly certified immutable action catalog.

        The long-lived worker keeps this provider object. Replacing only the
        server global would otherwise leave that worker on stale authority until
        a process restart.
        """
        # ``site/server.py`` can be launched both as a module and as a direct
        # script. In the latter mode Python may load the same immutable catalog
        # class once as ``managed_action_catalog`` and once as
        # ``eval.managed_action_catalog``. An ``isinstance`` check then rejects
        # the genuine freshly reloaded authority even though its contract is
        # identical. Validate the narrow interface instead; callers still
        # cannot manufacture authority because only the server-owned private
        # manifest reaches this method.
        if (not callable(getattr(catalog, "require", None))
                or not callable(getattr(catalog, "contracts", None))):
            raise TypeError("catalogue managé invalide")
        try:
            tuple(catalog.contracts("composio"))
        except Exception as exc:  # noqa: BLE001 - closed trust boundary
            raise TypeError("catalogue managé invalide") from exc
        with self._catalog_lock:
            self._catalog = catalog

    def _contract(self, component_key: str, component_version: str):
        """Resolve one contract against one coherent catalog snapshot."""
        with self._catalog_lock:
            return self._catalog.require("composio", component_key, component_version)

    def _request(self, method: str, path: str, *, query: Mapping[str, Any] | None = None, payload: Mapping[str, Any] | None = None) -> Any:
        url = API_ORIGIN + path
        if query:
            pairs: list[tuple[str, Any]] = []
            for key, value in query.items():
                if value is None:
                    continue
                if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
                    pairs.extend((key, item) for item in value)
                else:
                    pairs.append((key, value))
            url += "?" + urlencode(pairs)
        headers = {"Accept": "application/json", "x-api-key": self.config.api_key}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(dict(payload), ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        status, response = self._transport(method, url, headers, body, self._timeout)
        if not 200 <= int(status) < 300 or not isinstance(response, (dict, list)):
            raise ComposioAPIError("request_rejected", int(status))
        return response

    def _managed_auth_config(self, native_app: str) -> str:
        cached = self._auth_configs.get(native_app)
        if cached:
            return cached
        with self._auth_config_lock:
            cached = self._auth_configs.get(native_app)
            if cached:
                return cached
            response = self._request("GET", "/api/v3.1/auth_configs", query={
                "toolkit_slug": native_app, "is_composio_managed": "true", "limit": 50,
            })
            rows = response.get("items") if isinstance(response, Mapping) else None
            candidates = []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, Mapping):
                    continue
                toolkit = row.get("toolkit") if isinstance(row.get("toolkit"), Mapping) else {}
                if (
                    str(toolkit.get("slug") or "") == native_app
                    and row.get("is_composio_managed") is True
                    and str(row.get("status") or "ENABLED").upper() == "ENABLED"
                    and str(row.get("id") or "")
                ):
                    candidates.append(str(row["id"]))
            if len(candidates) > 1:
                raise ComposioAPIError("ambiguous_auth_config")
            if not candidates:
                created = self._request("POST", "/api/v3.1/auth_configs", payload={
                    "toolkit": {"slug": native_app},
                    "auth_config": {"type": "use_composio_managed_auth", "credentials": {}, "restrict_to_following_tools": []},
                })
                auth_config = created.get("auth_config") if isinstance(created, Mapping) else None
                config_id = str(auth_config.get("id") or "") if isinstance(auth_config, Mapping) else ""
                managed = auth_config.get("is_composio_managed") if isinstance(auth_config, Mapping) else False
                if not config_id or managed is not True:
                    raise ComposioAPIError("invalid_auth_config")
            else:
                config_id = candidates[0]
            if len(config_id) > 240:
                raise ComposioAPIError("invalid_auth_config")
            self._auth_configs[native_app] = config_id
            return config_id

    @staticmethod
    def _connection_strategy(toolkit: Mapping[str, Any]) -> tuple[str, str | None, str | None]:
        """Choose hosted auth without ever asking Fluxo for customer secrets.

        Managed OAuth is preferred.  Otherwise a non-OAuth custom auth config
        is safe only when creating that config requires no project credential;
        Composio's hosted Connect Link then collects the account fields itself.
        """
        managed = {
            str(value).strip().upper()
            for value in (toolkit.get("composio_managed_auth_schemes") or [])
        }
        if managed.intersection({"OAUTH2", "OAUTH_2", "OAUTH1", "DCR_OAUTH"}):
            return "oauth", None, None
        details = toolkit.get("auth_config_details")
        for detail in details if isinstance(details, list) else []:
            if not isinstance(detail, Mapping):
                continue
            mode = str(detail.get("mode") or "").strip().upper()
            if mode not in {"API_KEY", "BEARER_TOKEN", "BASIC"}:
                continue
            fields = detail.get("fields") if isinstance(detail.get("fields"), Mapping) else {}
            creation = fields.get("auth_config_creation") \
                if isinstance(fields.get("auth_config_creation"), Mapping) else {}
            required = creation.get("required") if isinstance(creation, Mapping) else []
            if isinstance(required, list) and not required:
                name = str(detail.get("name") or mode).strip()[:120]
                return "hosted_credentials", mode, name or mode
        return "setup_required", None, None

    @staticmethod
    def _public_app(row: Mapping[str, Any]) -> dict[str, str] | None:
        """Reduce one toolkit definition to secret-free connection metadata."""
        try:
            slug = composio_app(row.get("slug"))
        except ValueError:
            return None
        schemes = {str(value).lower() for value in (row.get("auth_schemes") or [])}
        managed_schemes = {
            str(value).lower()
            for value in (row.get("composio_managed_auth_schemes") or [])
        }
        if schemes and not schemes.intersection({"oauth2", "oauth_2", "api_key", "bearer_token", "basic"}):
            return None
        auth_mode = (
            "token" if slug == "telegram"
            else "oauth" if managed_schemes
            else "hosted_credentials" if schemes.intersection({"api_key", "bearer_token", "basic"})
            else "setup_required"
        )
        item = {
            "app": canonical_from_provider("composio", slug) or slug,
            "native_app": slug,
            "label": str(row.get("name") or slug.replace("_", " ").title())[:160],
            "auth_mode": auth_mode,
        }
        if auth_mode == "token":
            item.update({
                "credential_label": "Jeton du bot Telegram",
                "credential_help": "Créez ou copiez ce jeton auprès de @BotFather.",
            })
        elif auth_mode == "hosted_credentials":
            item["connection_help"] = (
                "Les informations demandées seront saisies sur la page sécurisée du fournisseur."
            )
        elif auth_mode == "setup_required":
            item["connection_help"] = (
                "Cette application exige encore une configuration OAuth propre à Fluxo."
            )
        return item

    def get_app(self, app: str) -> dict[str, str]:
        """Resolve one exact toolkit instead of trusting fuzzy search ranking."""
        native = composio_app(app)
        response = self._request(
            "GET", f"/api/v3.1/toolkits/{quote(native, safe='')}",
        )
        if not isinstance(response, Mapping) or composio_app(response.get("slug")) != native:
            raise ComposioAPIError("toolkit_not_found", 404)
        item = self._public_app(response)
        if item is None:
            raise ComposioAPIError("unsupported_auth", 422)
        return item

    def list_apps(self, search: str = "", *, limit: int = 50) -> list[dict[str, str]]:
        """Return a small secret-free page with the correct connection method."""
        query = str(search or "").strip()[:120]
        page_size = max(1, min(int(limit), 100))
        response = self._request("GET", "/api/v3.1/toolkits", query={
            "search": query or None, "managed_by": "composio",
            "include_deprecated": "false", "sort_by": "usage", "limit": page_size,
        })
        rows = response.get("items") if isinstance(response, Mapping) else None
        if not isinstance(rows, list):
            raise ComposioAPIError("invalid_response")
        result: list[dict[str, str]] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            item = self._public_app(row)
            if item is not None:
                result.append(item)
        return result

    def list_managed_oauth_apps(
        self, *, cursor: str = "", limit: int = 60,
    ) -> dict[str, Any]:
        """Return one page of applications connectable by official OAuth only.

        This is an onboarding catalogue, never an execution allow-list.  We
        deliberately discard token, API-key and custom-auth toolkits: a Fluxo
        customer can complete this list through a provider consent screen
        without pasting a secret into Fluxo.
        """
        safe_cursor = str(cursor or "").strip()
        if safe_cursor and not _CATALOG_CURSOR_RE.fullmatch(safe_cursor):
            raise ValueError("curseur de catalogue invalide")
        page_size = max(1, min(int(limit), 100))
        response = self._request("GET", "/api/v3.1/toolkits", query={
            "managed_by": "composio",
            "include_deprecated": "false",
            "sort_by": "usage",
            "limit": page_size,
            "cursor": safe_cursor or None,
        })
        rows = response.get("items") if isinstance(response, Mapping) else None
        if not isinstance(rows, list):
            raise ComposioAPIError("invalid_response")
        apps: list[dict[str, str]] = []
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            item = self._public_app(row)
            if item is not None and item.get("auth_mode") == "oauth":
                apps.append(item)
        next_cursor = response.get("next_cursor") if isinstance(response, Mapping) else None
        safe_next = str(next_cursor or "").strip()
        return {
            "apps": apps,
            "next_cursor": safe_next if _CATALOG_CURSOR_RE.fullmatch(safe_next) else None,
        }

    def require_app(self, app: str) -> str:
        """Resolve one exact toolkit through Composio before creating OAuth."""
        native = composio_app(app)
        response = self._request(
            "GET", f"/api/v3.1/toolkits/{quote(native, safe='')}",
        )
        if not isinstance(response, Mapping) or composio_app(response.get("slug")) != native:
            raise ComposioAPIError("toolkit_not_found", 404)
        return native

    def create_connect_link(self, workspace_id: str, app: str) -> str:
        native = composio_app(app)
        toolkit = self._request(
            "GET", f"/api/v3.1/toolkits/{quote(native, safe='')}",
        )
        if not isinstance(toolkit, Mapping) or composio_app(toolkit.get("slug")) != native:
            raise ComposioAPIError("toolkit_not_found", 404)
        strategy, scheme, scheme_name = self._connection_strategy(toolkit)
        if strategy == "oauth":
            config_id = self._managed_auth_config(native)
        elif strategy == "hosted_credentials" and scheme and scheme_name:
            config_id = self._custom_auth_config(native, scheme, scheme_name)
        else:
            raise ComposioAPIError("auth_setup_required", 422)
        response = self._request("POST", "/api/v3.1/connected_accounts/link", payload={
            "auth_config_id": config_id,
            "user_id": _external_user_id(workspace_id),
            "callback_url": f"{self.config.public_base_url}/profil.html?integration=connected&vault=composio",
        })
        return _safe_link(response.get("redirect_url") if isinstance(response, Mapping) else None)

    def _custom_auth_config(self, native_app: str, scheme: str, scheme_name: str) -> str:
        """Create/reuse an empty config whose account fields stay on Connect Link."""
        normalized_scheme = str(scheme or "").strip().upper()
        if normalized_scheme not in {"API_KEY", "BEARER_TOKEN", "BASIC"}:
            raise ComposioAPIError("unsupported_auth_scheme", 422)
        safe_scheme_name = re.sub(r"[^A-Za-z0-9_. -]", "", str(scheme_name or ""))[:80].strip()
        if not safe_scheme_name:
            raise ComposioAPIError("invalid_auth_scheme", 422)
        config_name = (
            "Fluxo Telegram Bot" if native_app == "telegram" and normalized_scheme == "API_KEY"
            else f"Fluxo {native_app.replace('_', ' ').title()} {safe_scheme_name}"[:120]
        )
        cache_key = f"custom:{native_app}:{normalized_scheme}:{config_name}"
        cached = self._auth_configs.get(cache_key)
        if cached:
            return cached
        with self._auth_config_lock:
            cached = self._auth_configs.get(cache_key)
            if cached:
                return cached
            response = self._request("GET", "/api/v3.1/auth_configs", query={
                "toolkit_slug": native_app, "is_composio_managed": "false", "limit": 50,
            })
            rows = response.get("items") if isinstance(response, Mapping) else None
            candidates: list[str] = []
            for row in rows if isinstance(rows, list) else []:
                if not isinstance(row, Mapping):
                    continue
                toolkit = row.get("toolkit") if isinstance(row.get("toolkit"), Mapping) else {}
                name = str(row.get("name") or "")
                if (
                    str(toolkit.get("slug") or "") == native_app
                    and row.get("is_composio_managed") is False
                    and str(row.get("auth_scheme") or row.get("authScheme") or "").upper() == normalized_scheme
                    and name == config_name
                    and str(row.get("status") or "ENABLED").upper() == "ENABLED"
                    and str(row.get("id") or "")
                ):
                    candidates.append(str(row["id"]))
            if len(candidates) > 1:
                raise ComposioAPIError("ambiguous_auth_config")
            if candidates:
                config_id = candidates[0]
            else:
                created = self._request("POST", "/api/v3/auth_configs", payload={
                    "toolkit": {"slug": native_app},
                    "auth_config": {
                        "type": "use_custom_auth", "authScheme": normalized_scheme,
                        "name": config_name, "credentials": {},
                    },
                })
                auth_config = created.get("auth_config") if isinstance(created, Mapping) else None
                config_id = str(auth_config.get("id") or "") if isinstance(auth_config, Mapping) else ""
            if not config_id or len(config_id) > 240:
                raise ComposioAPIError("invalid_auth_config")
            self._auth_configs[cache_key] = config_id
            return config_id

    def _custom_api_key_auth_config(self, native_app: str) -> str:
        """Backward-compatible helper for Telegram's already shipped flow."""
        return self._custom_auth_config(native_app, "API_KEY", "telegram_bot_token")

    def create_api_key_account(self, workspace_id: str, app: str, secret: str) -> None:
        """Connect Telegram via BotFather while keeping the token out of Fluxo storage."""
        native = self.require_app(app)
        if native != "telegram":
            raise ValueError("cette application nécessite sa fenêtre d’autorisation")
        token = str(secret or "").strip()
        if not _TELEGRAM_TOKEN_RE.fullmatch(token):
            raise ValueError("format du jeton Telegram invalide")
        healthy = [row for row in self.list_accounts(workspace_id, native)
                   if row.get("healthy") is True]
        if healthy:
            raise ValueError("Telegram est déjà connecté dans cet espace")
        self._telegram_validator(token, self._timeout)
        config_id = self._custom_api_key_auth_config(native)
        response = self._request("POST", "/api/v3/connected_accounts", payload={
            "auth_config": {"id": config_id},
            "connection": {
                "user_id": _external_user_id(workspace_id),
                "state": {
                    "authScheme": "API_KEY",
                    "val": {"status": "ACTIVE", "generic_api_key": token},
                },
            },
            "validate_credentials": True,
        })
        account = response.get("connected_account") if isinstance(response, Mapping) else None
        if not isinstance(account, Mapping):
            account = response if isinstance(response, Mapping) else {}
        account_id = str(account.get("id") or "")
        if not account_id or len(account_id) > 240:
            raise ComposioAPIError("invalid_account_response")

    def list_accounts(self, workspace_id: str, app: str | None = None) -> list[dict[str, Any]]:
        """List every bounded page of accounts owned by one Fluxo workspace.

        Composio caps its page size below the value requested by some projects.
        Reading only the first page made a busy OAuth onboarding look as if many
        successfully connected applications were missing.  Pagination stays
        tenant-filtered, cursor-validated and bounded to prevent an upstream
        cursor loop from turning a profile refresh into an unbounded request.
        """
        user_id = _external_user_id(workspace_id)
        native = composio_app(app) if app is not None else None
        result = []
        seen_accounts: set[str] = set()
        seen_cursors: set[str] = set()
        cursor: str | None = None
        for _ in range(_MAX_CONNECTED_ACCOUNT_PAGES):
            response = self._request("GET", "/api/v3.1/connected_accounts", query={
                "user_ids": [user_id], "toolkit_slugs": [native] if native else None,
                "limit": 100, "account_type": "PRIVATE", "cursor": cursor,
            })
            rows = response.get("items") if isinstance(response, Mapping) else None
            if not isinstance(rows, list):
                raise ComposioAPIError("invalid_response")
            for row in rows:
                if not isinstance(row, Mapping) or str(row.get("user_id") or "") != user_id:
                    continue
                toolkit = row.get("toolkit") if isinstance(row.get("toolkit"), Mapping) else {}
                native_app = str(toolkit.get("slug") or "")
                try:
                    native_app = composio_app(native_app)
                except ValueError:
                    continue
                account_id = str(row.get("id") or "")
                if not account_id or len(account_id) > 240 or account_id in seen_accounts:
                    continue
                seen_accounts.add(account_id)
                status = str(row.get("status") or "").upper()
                result.append({
                    "id": account_id, "name": str(row.get("alias") or "Compte autorisé")[:160],
                    "app": native_app, "healthy": status == "ACTIVE",
                    "dead": status in {"FAILED", "REVOKED", "EXPIRED", "DELETED"},
                    "disconnect_supported": True,
                })
            raw_next = response.get("next_cursor") if isinstance(response, Mapping) else None
            next_cursor = str(raw_next or "").strip()
            if not next_cursor:
                break
            if not _CATALOG_CURSOR_RE.fullmatch(next_cursor) or next_cursor in seen_cursors:
                raise ComposioAPIError("invalid_response")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return result

    def delete_account(self, workspace_id: str, account_id: str) -> None:
        value = str(account_id or "")
        if not value or len(value) > 240:
            raise ValueError("account_id invalide")
        owned = {str(account["id"]) for account in self.list_accounts(workspace_id)}
        if value not in owned:
            raise LookupError("compte introuvable dans cet espace")
        self._request("DELETE", f"/api/v3.1/connected_accounts/{quote(value, safe='')}", query={"revoke_on_delete": "true"})

    def create_trigger(self, workspace_id: str, operation: str,
                       config: Mapping[str, Any]) -> dict[str, str]:
        """Create one reviewed event subscription for a tenant-owned account."""
        contract = ManagedTriggerCatalog().require_operation(operation)
        accounts = [account for account in self.list_accounts(workspace_id, contract.app)
                    if account.get("healthy") is True]
        if len(accounts) != 1:
            raise ComposioAPIError("account_required" if not accounts else "ambiguous_account")
        definition = self._request(
            "GET", f"/api/v3/triggers_types/{quote(contract.provider_slug, safe='')}",
            query={"toolkit_versions": contract.provider_version},
        )
        if not isinstance(definition, Mapping) \
                or str(definition.get("slug") or "").upper() != contract.provider_slug \
                or str(definition.get("version") or "") != contract.provider_version:
            raise ComposioAPIError("trigger_contract_changed")
        response = self._request(
            "POST",
            f"/api/v3/trigger_instances/{quote(contract.provider_slug, safe='')}/upsert",
            payload={
                "connected_account_id": str(accounts[0]["id"]),
                "user_id": _external_user_id(workspace_id),
                "trigger_config": contract.validate_config(config),
                "toolkit_versions": {provider_app("composio", contract.app): contract.provider_version},
            },
        )
        trigger_id = str(response.get("trigger_id") or "") if isinstance(response, Mapping) else ""
        if not trigger_id.startswith("ti_") or len(trigger_id) > 240:
            raise ComposioAPIError("invalid_trigger_response")
        return {
            "id": trigger_id, "operation": contract.operation,
            "slug": contract.provider_slug, "state": "active",
        }

    def delete_trigger(self, workspace_id: str, trigger_id: str) -> None:
        """Delete only a trigger proven to belong to the workspace user."""
        value = str(trigger_id or "")
        if not value.startswith("ti_") or len(value) > 240:
            raise ValueError("trigger_id invalide")
        user_id = _external_user_id(workspace_id)
        response = self._request(
            "GET", "/api/v3.1/trigger_instances/active",
            query={"user_ids": user_id, "trigger_ids": value},
        )
        rows = (
            response.get("items") or response.get("data") or []
            if isinstance(response, Mapping) else response
        )
        if not isinstance(rows, list) or not any(
            isinstance(row, Mapping)
            and str(row.get("id") or row.get("trigger_id") or "") == value
            and str(row.get("user_id") or user_id) == user_id
            for row in rows
        ):
            raise LookupError("déclencheur introuvable dans cet espace")
        self._request(
            "DELETE",
            f"/api/v3.1/trigger_instances/manage/{quote(value, safe='')}",
        )

    def effect_for_action(self, component_key: str, component_version: str) -> str | None:
        """Return only the effect certified by the private Fluxo manifest."""
        try:
            return self._contract(component_key, component_version).effect.value
        except ManagedCatalogError:
            return None

    def action_is_idempotent(self, component_key: str, component_version: str) -> bool:
        try:
            return self._contract(component_key, component_version).idempotent
        except ManagedCatalogError:
            return False

    def action_delivery_semantics(self, component_key: str, component_version: str) -> str | None:
        """Return the reviewed retry contract without pretending sends are idempotent."""
        try:
            return self._contract(component_key, component_version).write_delivery_semantics
        except ManagedCatalogError:
            return None

    def inspect_candidate_schema(
        self, app: str, provider_action: str, provider_version: str, *,
        expected_effect: str,
    ) -> dict[str, Any]:
        """Re-read an exact provider schema without granting execution authority.

        A broad OAuth scope may make a new read ineligible for automatic probing,
        but it does not change the effect of an already reviewed exact action.
        Version reconciliation therefore uses this schema-only inspection and
        still requires an identical full input/output hash.
        """
        # Candidate discovery is intentionally wider than the reviewed pilot
        # aliases used by executable contracts.
        native_app = composio_app(app)
        action = str(provider_action or "").strip().upper()
        version = str(provider_version or "").strip()
        if (not action or len(action) > 240 or not version or len(version) > 80
                or expected_effect not in {"read", "write"}):
            raise ComposioAPIError("invalid_candidate_contract")
        definition = self._request(
            "GET", f"/api/v3.1/tools/{quote(action, safe='')}",
            query={"toolkit_versions": version},
        )
        try:
            metadata = candidate_contract_metadata(definition)
        except CatalogSyncError as exc:
            raise ComposioAPIError("candidate_contract_changed") from exc
        if (
            metadata["action"] != action
            or metadata["app"] != native_app
            or metadata["version"] != version
            or metadata["effect"] != expected_effect
        ):
            raise ComposioAPIError("candidate_contract_changed")
        return metadata

    def inspect_candidate_action(
        self, app: str, provider_action: str, provider_version: str, *,
        expected_effect: str,
    ) -> dict[str, Any]:
        """Re-read a candidate eligible for a fresh automatic certification."""
        metadata = self.inspect_candidate_schema(
            app, provider_action, provider_version,
            expected_effect=expected_effect,
        )
        if expected_effect == "read" and metadata["strict_read"] is not True:
            raise ComposioAPIError("candidate_contract_changed")
        return metadata

    def inspect_candidate_read(
        self, app: str, provider_action: str, provider_version: str,
    ) -> dict[str, Any]:
        """Backwards-compatible exact inspection for safe read candidates."""
        return self.inspect_candidate_action(
            app, provider_action, provider_version, expected_effect="read",
        )

    def execute_action(
        self, workspace_id: str, component_key: str, component_version: str,
        account_ref: str | None, inputs: Mapping[str, Any],
    ) -> Any:
        """Execute one exact reviewed Composio tool for a workspace account."""
        contract = self._contract(component_key, component_version)
        if not account_ref:
            raise ComposioAPIError("account_required")
        # Executable authority comes from the exact reviewed contract, not
        # from the small UI pilot alias table.  ``composio_app`` validates
        # both pilot aliases and reviewed long-tail toolkit slugs; using
        # ``provider_app`` here incorrectly rejected every promoted action
        # outside Gmail/Sheets/HubSpot/Notion/Slack/Drive.
        native_app = composio_app(contract.app)
        accounts = self.list_accounts(workspace_id, contract.app)
        owned = {
            str(account["id"]): account for account in accounts
            if str(account.get("app") or "") == native_app and account.get("healthy") is True
        }
        if account_ref not in owned:
            raise ComposioAPIError("account_not_owned", 403)

        # Fetching the exact pinned definition immediately before execution
        # detects deleted/renamed tools. The operator manifest remains the
        # authority for allowed arguments and effects.
        definition = self._request(
            "GET", f"/api/v3.1/tools/{quote(contract.provider_action, safe='')}",
            query={"toolkit_versions": contract.provider_version},
        )
        try:
            metadata = candidate_contract_metadata(definition)
        except CatalogSyncError as exc:
            raise ComposioAPIError("tool_contract_changed") from exc
        live_inputs = {str(row["name"]) for row in metadata["inputs"]}
        live_required = {
            str(row["name"]) for row in metadata["inputs"]
            if row.get("required") is True
        }
        if (
            metadata["action"] != contract.provider_action.upper()
            or metadata["app"] != native_app
            or metadata["version"] != contract.provider_version
            or metadata["effect"] != contract.effect.value
            or (contract.schema_hash and metadata["schema_hash"] != contract.schema_hash)
            or not contract.allowed_inputs <= live_inputs
            or not live_required <= contract.required_inputs
        ):
            raise ComposioAPIError("tool_contract_changed")
        response = self._request(
            "POST",
            f"/api/v3.1/tools/execute/{quote(contract.provider_action, safe='')}",
            payload={
                "connected_account_id": account_ref,
                "user_id": _external_user_id(workspace_id),
                "version": contract.provider_version,
                "arguments": contract.validate_inputs(inputs),
            },
        )
        if not isinstance(response, Mapping) or response.get("successful") is not True:
            raise ComposioAPIError("execution_failed")
        output = response.get("data")
        if contract.effect is Effect.READ and contract.semantic_contract:
            try:
                validate_read_semantics(output, contract.semantic_contract)
            except SemanticContractError as exc:
                raise ComposioAPIError("semantic_contract_failed") from exc
        return output
