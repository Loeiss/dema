"""Synchronise provider actions into a non-executable Fluxo candidate catalog.

Discovery and execution are deliberately separate trust domains:

* Composio is the executable provider metadata source.
* n8n's public GitHub tree is used only as a comparative coverage index.
* only the operator-reviewed :class:`ManagedActionCatalog` grants execution.

The generated catalog contains no account, token, example value, or customer
payload.  New writes/destructive/unknown actions are quarantined.  A new read
can be marked eligible for a sandbox certification run, but is never promoted
to the executable manifest by this module.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
import pathlib
import re
import ssl
import tempfile
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

try:
    from .managed_action_catalog import ManagedActionCatalog, ManagedActionContract
except ImportError:  # pragma: no cover - direct script execution
    from managed_action_catalog import ManagedActionCatalog, ManagedActionContract


SCHEMA_VERSION = "1.0"
COMPOSIO_ORIGIN = "https://backend.composio.dev"
N8N_TREE_URL = "https://api.github.com/repos/n8n-io/n8n/git/trees/master?recursive=1"
MAX_HTTP_BYTES = 25_000_000
MAX_CANDIDATES = 50_000
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,240}$")
_DESTRUCTIVE = {
    "archive", "cancel", "clear", "close", "delete", "disable", "disconnect",
    "deactivate", "destroy", "drop", "erase", "expel", "invalidate", "lock",
    "purge", "remove", "reset", "revoke", "stop", "suspend", "terminate", "trash",
    "unregister", "unlink", "unsubscribe", "wipe",
}
_WRITE = {
    "add", "append", "approve", "assign", "attach", "authenticate", "change",
    "clone", "comment", "complete", "compose", "copy", "create", "edit", "enable",
    "execute", "generate", "import", "initialize", "insert", "invite", "issue", "link",
    "manage", "mark", "merge", "move", "patch", "post", "publish", "put", "react",
    "open", "register", "replace", "reply", "restore", "run", "save", "send", "set", "share",
    "sign", "start", "submit", "sync", "test", "toggle", "track", "transfer", "trigger",
    "unarchive", "unlock", "update", "upload", "upsert", "write",
}
_READ = {
    "analyze", "calculate", "capture", "check", "convert", "count", "decode", "detect",
    "download", "encode", "estimate", "evaluate", "export", "extract", "fetch", "find",
    "autocomplete", "availability", "content", "detail", "details", "format", "geocode",
    "get", "growth", "hash", "history", "inspect", "list", "lookup", "metadata", "ocr",
    "parse", "preview", "query", "read", "render", "report", "reputation", "resolve",
    "retrieve", "scan", "scrape", "screenshot", "search", "status", "summarize",
    "summary", "transcribe", "translate", "validate", "verify", "view",
}
_BROAD_SCOPE = re.compile(r"(?i)(?:write|modify|manage|full|send|compose|admin)")

FetchJSON = Callable[[str, Mapping[str, str]], Any]


class CatalogSyncError(RuntimeError):
    """A secret-free catalog synchronization failure."""


def _tls_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:  # pragma: no cover - certifi is installed in production
        return ssl.create_default_context()


def _fetch_json(url: str, headers: Mapping[str, str]) -> Any:
    if not url.startswith((COMPOSIO_ORIGIN + "/", "https://api.github.com/")):
        raise CatalogSyncError("origine catalogue non autorisée")
    request = Request(url, headers=dict(headers))
    try:
        with urlopen(request, timeout=45, context=_tls_context()) as response:  # nosec B310
            raw = response.read(MAX_HTTP_BYTES + 1)
            if len(raw) > MAX_HTTP_BYTES:
                raise CatalogSyncError("réponse catalogue trop volumineuse")
            return json.loads(raw)
    except HTTPError as exc:
        category = "auth" if exc.code in {401, 403} else "rate_limit" if exc.code == 429 else "upstream"
        raise CatalogSyncError(f"source catalogue indisponible ({category})") from None
    except (URLError, TimeoutError, OSError, json.JSONDecodeError):
        raise CatalogSyncError("source catalogue indisponible (network)") from None


def _canonical(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _words(value: Any) -> set[str]:
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(value or ""))
    return {part.lower() for part in re.split(r"[^A-Za-z0-9]+", text) if part}


def classify_effect(action: str, inputs: Iterable[str] = ()) -> tuple[str, bool]:
    """Conservatively classify an action and sandbox-read eligibility.

    The classification is advisory only.  In particular, ``read`` never grants
    production execution rights.  Suspicious optional inputs such as
    ``mark_as_read`` prevent automatic sandbox eligibility.
    """
    action_words = _words(action)
    input_words: set[str] = set()
    for name in inputs:
        input_words.update(_words(name))
    all_words = action_words | input_words
    if action_words & _DESTRUCTIVE:
        return "destructive", False
    if action_words & _WRITE:
        return "write", False
    if action_words & _READ:
        suspicious_inputs = bool(input_words & (_DESTRUCTIVE | _WRITE))
        return "read", not suspicious_inputs
    if all_words & (_DESTRUCTIVE | _WRITE):
        return "write", False
    return "unknown", False


def _schema_fields(raw: Any) -> tuple[list[dict[str, Any]], set[str]]:
    """Reduce provider JSON schemas to names/types/required flags only."""
    if not isinstance(raw, Mapping):
        return [], set()
    if isinstance(raw.get("properties"), Mapping):
        properties = raw["properties"]
        required = {str(value) for value in (raw.get("required") or ())}
    else:
        properties = raw
        required = {
            str(name) for name, value in properties.items()
            if isinstance(value, Mapping) and value.get("required") is True
        }
    fields: list[dict[str, Any]] = []
    for name, definition in properties.items():
        field = str(name)
        if not _SAFE_ID.fullmatch(field):
            continue
        kind = "unknown"
        if isinstance(definition, Mapping):
            raw_type = definition.get("type")
            if isinstance(raw_type, str) and len(raw_type) <= 40:
                kind = raw_type
            elif isinstance(raw_type, Sequence) and not isinstance(raw_type, (str, bytes)):
                clean = sorted({str(value) for value in raw_type if len(str(value)) <= 40})
                kind = "|".join(clean) or "unknown"
        fields.append({"name": field, "type": kind, "required": field in required})
    return sorted(fields, key=lambda row: row["name"]), required


def _schema_hash(inputs: Sequence[Mapping[str, Any]], outputs: Sequence[Mapping[str, Any]]) -> str:
    raw = json.dumps({"inputs": list(inputs), "outputs": list(outputs)}, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def candidate_contract_metadata(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize one live provider definition for certification drift checks."""
    if not isinstance(raw, Mapping):
        raise CatalogSyncError("définition d'action invalide")
    toolkit = raw.get("toolkit") if isinstance(raw.get("toolkit"), Mapping) else {}
    action = str(raw.get("slug") or raw.get("name") or "").upper()
    app = str(toolkit.get("slug") or "").lower()
    version = str(raw.get("version") or "")
    if not (_SAFE_ID.fullmatch(action) and _SAFE_ID.fullmatch(app)
            and version and len(version) <= 80):
        raise CatalogSyncError("définition d'action invalide")
    inputs, _ = _schema_fields(raw.get("input_parameters"))
    outputs, _ = _schema_fields(raw.get("output_parameters"))
    input_names = {str(field["name"]) for field in inputs}
    effect, strict_read = classify_effect(action, input_names)
    scopes = sorted({
        str(value)[:500] for value in (raw.get("scopes") or ())
        if isinstance(value, str)
    })
    if any(_BROAD_SCOPE.search(scope) for scope in scopes):
        strict_read = False
    return {
        "action": action, "app": app, "version": version,
        "effect": effect, "strict_read": strict_read,
        "inputs": inputs, "outputs": outputs, "scopes": scopes,
        "schema_hash": _schema_hash(inputs, outputs),
    }


@dataclass(frozen=True)
class N8nIndex:
    """Public n8n node names used as a non-executable comparison oracle."""

    commit: str
    nodes: tuple[str, ...]

    @classmethod
    def fetch(cls, fetch: FetchJSON = _fetch_json) -> "N8nIndex":
        response = fetch(N8N_TREE_URL, {
            "Accept": "application/vnd.github+json",
            "User-Agent": "Fluxo-Catalog-Sync/1.0",
        })
        if not isinstance(response, Mapping) or response.get("truncated") is True:
            raise CatalogSyncError("index n8n incomplet")
        tree = response.get("tree")
        if not isinstance(tree, list):
            raise CatalogSyncError("index n8n invalide")
        nodes = set()
        prefix = "packages/nodes-base/nodes/"
        for row in tree:
            path = str(row.get("path") or "") if isinstance(row, Mapping) else ""
            if path.startswith(prefix) and path.endswith(".node.ts"):
                name = pathlib.PurePosixPath(path).name[:-len(".node.ts")]
                if name and len(name) <= 160:
                    nodes.add(name)
        return cls(str(response.get("sha") or "")[:80], tuple(sorted(nodes)))

    def matches(self, app: str) -> tuple[str, ...]:
        target = _canonical(app)
        aliases = {target}
        if target.startswith("google"):
            aliases.add(target.removeprefix("google"))
        matches = []
        for node in self.nodes:
            candidate = _canonical(re.sub(r"trigger$", "", node, flags=re.I))
            if candidate in aliases or target == candidate or (len(candidate) >= 4 and candidate in target):
                matches.append(node)
        return tuple(matches[:8])


class ComposioCatalogSource:
    """Read-only, paginated Composio catalog client."""

    def __init__(self, api_key: str, *, fetch: FetchJSON = _fetch_json) -> None:
        key = str(api_key or "").strip()
        if not key or len(key) > 2_000 or any(ord(char) < 33 for char in key):
            raise CatalogSyncError("COMPOSIO_API_KEY absente ou invalide")
        self._key = key
        self._fetch = fetch

    @property
    def _headers(self) -> Mapping[str, str]:
        return {"Accept": "application/json", "x-api-key": self._key}

    def _pages(self, path: str, *, limit: int = 500) -> Iterable[Mapping[str, Any]]:
        cursor = ""
        seen_cursors = set()
        for _ in range(500):
            query: list[tuple[str, str]] = [("limit", str(limit))]
            if path.endswith("/tools"):
                query.extend((
                    ("include_deprecated", "false"),
                    ("toolkit_versions", "latest"),
                ))
            if cursor:
                query.append(("cursor", cursor))
            response = self._fetch(
                f"{COMPOSIO_ORIGIN}{path}?{urlencode(query)}", self._headers,
            )
            if not isinstance(response, Mapping) or not isinstance(response.get("items"), list):
                raise CatalogSyncError("réponse Composio invalide")
            for row in response["items"]:
                if isinstance(row, Mapping):
                    yield row
            next_cursor = str(response.get("next_cursor") or "")
            if not next_cursor:
                return
            if next_cursor in seen_cursors or len(next_cursor) > 2_000:
                raise CatalogSyncError("pagination Composio invalide")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        raise CatalogSyncError("pagination Composio excessive")

    def toolkits(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self._pages("/api/v3.1/toolkits"))

    def tools(self) -> tuple[Mapping[str, Any], ...]:
        rows = tuple(self._pages("/api/v3.1/tools"))
        if len(rows) > MAX_CANDIDATES:
            raise CatalogSyncError("trop d'actions candidates")
        return rows


def _contract_index(catalog: ManagedActionCatalog) -> dict[str, tuple[ManagedActionContract, ...]]:
    result: dict[str, list[ManagedActionContract]] = {}
    for contract in catalog.contracts("composio"):
        result.setdefault(contract.provider_action.upper(), []).append(contract)
    return {key: tuple(value) for key, value in result.items()}


def _candidate_status(
    *, action: str, version: str, input_names: set[str], provider_required: set[str],
    contracts: Sequence[ManagedActionContract], effect_guess: str, strict_read: bool,
) -> tuple[str, bool, str | None, str]:
    if contracts:
        version_matches = [contract for contract in contracts if contract.provider_version == version]
        if not version_matches:
            return "version_drift", False, None, effect_guess
        for contract in version_matches:
            if contract.allowed_inputs <= input_names and provider_required <= contract.required_inputs:
                return "certified", True, contract.operation, contract.effect.value
        return "schema_drift", False, None, effect_guess
    if effect_guess == "read" and strict_read:
        return "read_sandbox_candidate", False, None, effect_guess
    if effect_guess == "read":
        return "quarantined_read_ambiguous", False, None, effect_guess
    if effect_guess == "write":
        return "quarantined_write", False, None, effect_guess
    if effect_guess == "destructive":
        return "quarantined_destructive", False, None, effect_guess
    return "quarantined_unknown", False, None, effect_guess


def build_snapshot(
    source: ComposioCatalogSource, *, certified: ManagedActionCatalog,
    n8n: N8nIndex | None = None, generated_at: str | None = None,
) -> dict[str, Any]:
    """Build a deterministic, secret-free discovery snapshot."""
    toolkit_rows = source.toolkits()
    toolkit_versions: dict[str, str] = {}
    toolkit_managed_auth: dict[str, bool] = {}
    toolkit_credential_routes: dict[str, tuple[str, ...]] = {}
    for row in toolkit_rows:
        slug = str(row.get("slug") or "").lower()
        meta = row.get("meta") if isinstance(row.get("meta"), Mapping) else {}
        version = str(row.get("version") or meta.get("version") or "")
        schemes = row.get("composio_managed_auth_schemes") or ()
        if _SAFE_ID.fullmatch(slug):
            toolkit_versions[slug] = version
            toolkit_managed_auth[slug] = bool(schemes)
            advertised = {
                str(value).strip().upper().replace("-", "_")
                for value in (row.get("auth_schemes") or ())
                if str(value).strip()
            }
            managed = {
                str(value).strip().upper().replace("-", "_")
                for value in schemes if str(value).strip()
            }
            routes: list[str] = []
            if managed & {"OAUTH1", "OAUTH2", "OAUTH_2", "DCR_OAUTH"}:
                routes.append("composio_managed_oauth")
            if advertised & {"API_KEY", "APIKEY"}:
                routes.append("hosted_api_key")
            if advertised & {"BEARER", "BEARER_TOKEN"}:
                routes.append("hosted_bearer")
            if "BASIC" in advertised:
                routes.append("hosted_basic")
            if advertised & {"OAUTH1", "OAUTH2", "OAUTH_2", "DCR_OAUTH"} \
                    and not managed:
                routes.append("customer_oauth_setup")
            toolkit_credential_routes[slug] = tuple(dict.fromkeys(routes)) or (
                "customer_auth_setup",
            )

    contract_by_action = _contract_index(certified)
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str, str]] = set()
    for raw in source.tools():
        action = str(raw.get("slug") or raw.get("name") or "").upper()
        toolkit = raw.get("toolkit") if isinstance(raw.get("toolkit"), Mapping) else {}
        app = str(toolkit.get("slug") or "").lower()
        version = str(raw.get("version") or toolkit_versions.get(app) or "")
        if not (_SAFE_ID.fullmatch(action) and _SAFE_ID.fullmatch(app) and version and len(version) <= 80):
            continue
        key = (app, action, version)
        if key in seen:
            continue
        seen.add(key)
        inputs, provider_required = _schema_fields(raw.get("input_parameters"))
        outputs, _ = _schema_fields(raw.get("output_parameters"))
        input_names = {str(field["name"]) for field in inputs}
        effect_guess, strict_read = classify_effect(action, input_names)
        scopes = sorted({str(value)[:500] for value in (raw.get("scopes") or ()) if isinstance(value, str)})
        if any(_BROAD_SCOPE.search(scope) for scope in scopes):
            strict_read = False
        status, executable, operation, effective_effect = _candidate_status(
            action=action, version=version, input_names=input_names,
            provider_required=provider_required, contracts=contract_by_action.get(action, ()),
            effect_guess=effect_guess, strict_read=strict_read,
        )
        n8n_matches = n8n.matches(app) if n8n else ()
        candidates.append({
            "provider": "composio",
            "app": app,
            "action": action,
            "version": version,
            "name": str(raw.get("name") or action)[:200],
            # Provider prose is untrusted descriptive data, never an instruction.
            # It is bounded here before entering the private candidate snapshot.
            # Some catalog versions expose only ``name``; retaining it as the
            # fallback still gives the planner a human-readable capability label.
            "summary": " ".join(str(
                raw.get("description") or raw.get("summary")
                or raw.get("name") or action
            ).split())[:500],
            "effect": effective_effect,
            "effect_source": "reviewed_contract" if executable else "conservative_inference",
            "status": status,
            "executable": executable,
            "sandbox_read_eligible": status in {"certified", "read_sandbox_candidate"},
            "operation": operation,
            "managed_auth_available": toolkit_managed_auth.get(app, False),
            # Authentication readiness is independent from action/schema
            # readiness. These values describe how a future tenant account can
            # be connected; they are never execution authority or credentials.
            "credential_routes": list(toolkit_credential_routes.get(
                app, ("customer_auth_setup",),
            )),
            "inputs": inputs,
            "outputs": outputs,
            "scopes": scopes,
            "schema_hash": _schema_hash(inputs, outputs),
            "n8n_reference": {
                "matched": bool(n8n_matches),
                "nodes": list(n8n_matches),
            },
        })
    candidates.sort(key=lambda row: (row["app"], row["action"], row["version"]))
    discovered_actions = {str(row["action"]).upper() for row in candidates}
    certified_contracts = certified.contracts("composio")
    missing_contracts = sorted([
        {
            "operation": contract.operation,
            "action": contract.provider_action,
            "version": contract.provider_version,
        }
        for contract in certified_contracts
        if contract.provider_action.upper() not in discovered_actions
    ], key=lambda row: (row["operation"], row["action"]))
    statuses: dict[str, int] = {}
    effects: dict[str, int] = {}
    for row in candidates:
        statuses[row["status"]] = statuses.get(row["status"], 0) + 1
        effects[row["effect"]] = effects.get(row["effect"], 0) + 1
    timestamp = generated_at or datetime.now(timezone.utc).isoformat()
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": timestamp,
        "authority": "candidate_only_reviewed_manifest_grants_execution",
        "sources": {
            "composio": {"toolkits": len(toolkit_rows), "tools": len(candidates)},
            "n8n": {
                "mode": "public_github_tree_comparison_only",
                "commit": n8n.commit if n8n else None,
                "nodes": len(n8n.nodes) if n8n else 0,
            },
        },
        "summary": {
            "total": len(candidates),
            "statuses": dict(sorted(statuses.items())),
            "effects": dict(sorted(effects.items())),
            "apps": len({row["app"] for row in candidates}),
            "n8n_matched_actions": sum(1 for row in candidates if row["n8n_reference"]["matched"]),
            "certified_contracts": len(certified_contracts),
            "healthy_certified_contracts": statuses.get("certified", 0),
            "missing_certified_contracts": len(missing_contracts),
        },
        "contract_health": {"missing": missing_contracts},
        "candidates": candidates,
    }


def diff_snapshots(previous: Mapping[str, Any] | None, current: Mapping[str, Any]) -> dict[str, Any]:
    """Report catalog drift without copying schemas or business values."""
    def index(snapshot: Mapping[str, Any] | None) -> dict[tuple[str, str], Mapping[str, Any]]:
        rows = snapshot.get("candidates") if isinstance(snapshot, Mapping) else ()
        return {
            (str(row.get("app")), str(row.get("action"))): row
            for row in rows if isinstance(row, Mapping)
        }

    before, after = index(previous), index(current)
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    version_changed = sorted(
        key for key in set(before) & set(after)
        if before[key].get("version") != after[key].get("version")
    )
    schema_changed = sorted(
        key for key in set(before) & set(after)
        if before[key].get("schema_hash") != after[key].get("schema_hash")
    )
    status_changed = sorted(
        key for key in set(before) & set(after)
        if before[key].get("status") != after[key].get("status")
    )
    detail_limit = 1_000
    compact = lambda values: [
        {"app": app, "action": action} for app, action in values[:detail_limit]
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": current.get("generated_at"),
        "previous_snapshot_present": previous is not None,
        "counts": {
            "added": len(added), "removed": len(removed),
            "version_changed": len(version_changed), "schema_changed": len(schema_changed),
            "status_changed": len(status_changed),
        },
        "change_lists_truncated": any(
            len(values) > detail_limit for values in (
                added, removed, version_changed, schema_changed, status_changed,
            )
        ),
        "changes": {
            "added": compact(added), "removed": compact(removed),
            "version_changed": compact(version_changed),
            "schema_changed": compact(schema_changed), "status_changed": compact(status_changed),
        },
    }


def _read_existing(path: pathlib.Path) -> Mapping[str, Any] | None:
    if not path.exists():
        return None
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 100_000_000:
        raise CatalogSyncError("ancien catalogue invalide")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, Mapping):
        raise CatalogSyncError("ancien catalogue invalide")
    return raw


def write_private_json(path: pathlib.Path, payload: Mapping[str, Any]) -> None:
    """Atomically write an operator artifact with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        raise CatalogSyncError("sortie catalogue invalide")
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _load_selected_env(path: pathlib.Path) -> None:
    if not path.is_file() or path.is_symlink():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, value = stripped.split("=", 1)
        if key.strip() == "COMPOSIO_API_KEY":
            os.environ.setdefault("COMPOSIO_API_KEY", value.strip().strip("'\""))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Synchronise le catalogue candidat Fluxo")
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--certified-manifest", default="config/managed-actions.composio.pilot.json.example")
    parser.add_argument("--output", default="data/managed_action_candidates.json")
    parser.add_argument("--report", default="data/managed_action_catalog_sync_report.json")
    parser.add_argument("--skip-n8n", action="store_true")
    args = parser.parse_args(argv)

    _load_selected_env(pathlib.Path(args.env_file))
    manifest_path = pathlib.Path(args.certified_manifest)
    if not manifest_path.is_file():
        raise CatalogSyncError("manifeste certifié absent")
    # The committed example is operator-reviewed but intentionally public.  Load
    # through a private copy so the runtime's strict 0600 rule remains unchanged.
    with tempfile.TemporaryDirectory() as directory:
        private_manifest = pathlib.Path(directory) / "managed-actions.json"
        private_manifest.write_bytes(manifest_path.read_bytes())
        private_manifest.chmod(0o600)
        certified = ManagedActionCatalog.from_file(private_manifest)

    output = pathlib.Path(args.output)
    previous = _read_existing(output)
    n8n = None if args.skip_n8n else N8nIndex.fetch()
    snapshot = build_snapshot(
        ComposioCatalogSource(os.environ.get("COMPOSIO_API_KEY", "")),
        certified=certified, n8n=n8n,
    )
    report = diff_snapshots(previous, snapshot)
    write_private_json(output, snapshot)
    write_private_json(pathlib.Path(args.report), report)
    summary = snapshot["summary"]
    print(json.dumps({
        "ok": True, "apps": summary["apps"], "actions": summary["total"],
        "statuses": summary["statuses"], "changes": report["counts"],
    }, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
