#!/usr/bin/env python3
"""Certify one explicitly requested read action against a tenant test account.

Writes are intentionally excluded: they require a reviewed idempotency/delivery
contract and a disposable destination fixture.  This command never prints or
persists provider outputs; on success it atomically adds only the exact metadata
contract to the private managed manifest.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import tempfile
from typing import Any, Mapping

try:
    from .action_candidate_planner import CandidateActionCatalog
    from .automation_ir import Effect
    from .managed_action_catalog import ManagedActionCatalog, ManagedActionContract
except ImportError:  # pragma: no cover
    from action_candidate_planner import CandidateActionCatalog
    from automation_ir import Effect
    from managed_action_catalog import ManagedActionCatalog, ManagedActionContract


ROOT = pathlib.Path(__file__).resolve().parent.parent


class ActionCertificationError(RuntimeError):
    """Raised when a candidate cannot cross the reviewed read boundary."""


_OPERATION_PART = re.compile(r"[^a-z0-9_]+")
_PAGE_LIMIT_FIELDS = frozenset({
    "first", "limit", "max_records", "max_results", "maxrecords",
    "maxresults", "page_size", "pagesize", "per_page", "top",
})
_SAFE_QUERY_FIELDS = frozenset({"q", "query", "search_query", "searchquery"})
_IDENTIFIER_FIELDS = frozenset({"id", "gid", "uuid", "key"})


def _private_json(path: pathlib.Path) -> Any:
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077:
        raise ActionCertificationError("fichier privé 0600 requis")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ActionCertificationError("JSON privé invalide") from exc


def _raw_candidate(path: pathlib.Path, candidate_id: str) -> Mapping[str, Any]:
    payload = _private_json(path)
    rows = payload.get("candidates") if isinstance(payload, Mapping) else None
    if not isinstance(rows, list):
        raise ActionCertificationError("catalogue candidat invalide")
    matches = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        key = f"{row.get('provider')}:{row.get('app')}:{row.get('action')}@{row.get('version')}"
        if key == candidate_id:
            matches.append(row)
    if len(matches) != 1:
        raise ActionCertificationError("candidate exact absent ou ambigu")
    return matches[0]


def automatic_read_probe_inputs(
    *, candidate_id: str, candidates_path: pathlib.Path,
    resolved_values: Mapping[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return a minimal value-free probe for a strict read candidate.

    Automatic certification is intentionally narrower than the manual CLI.  It
    never invents a resource id, address or date. Reads with no provider-required
    value are eligible. A required plain-text search query is probed with a
    deterministic impossible marker so transport/schema can be proven without
    retrieving customer records. A recognized optional page limit is set to one.
    """
    candidate = CandidateActionCatalog.from_file(candidates_path).require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    if (
        candidate.provider != "composio"
        or candidate.effect != "read"
        or not candidate.sandbox_read_eligible
    ):
        return None
    fields = raw.get("inputs")
    if not isinstance(fields, list):
        raise ActionCertificationError("schéma candidat invalide")
    resolved = {
        _OPERATION_PART.sub("_", str(key).lower()).strip("_"): value
        for key, value in (resolved_values or {}).items()
        if isinstance(value, (str, int, float)) and not isinstance(value, bool)
    }
    probe: dict[str, Any] = {}
    required_seen: set[str] = set()
    for field in fields:
        if not isinstance(field, Mapping):
            raise ActionCertificationError("schéma candidat invalide")
        name = str(field.get("name") or "")
        normalized = _OPERATION_PART.sub("_", name.lower()).strip("_")
        field_type = str(field.get("type") or "").strip().lower()
        if field.get("required") is True:
            required_seen.add(name)
            if normalized in resolved:
                value = resolved[normalized]
                if field_type in {"integer", "int", "number"} and not isinstance(
                    value, (int, float)
                ):
                    return None
                probe[name] = value
            elif normalized in _SAFE_QUERY_FIELDS and field_type in {"string", "str"}:
                digest = hashlib.sha256(candidate_id.encode("utf-8")).hexdigest()[:16]
                probe[name] = f"__fluxo_certification_no_match_{digest}__"
            else:
                return None
        if normalized in _PAGE_LIMIT_FIELDS and field_type in {
            "integer", "int", "number",
        }:
            probe[name] = 1
    if required_seen != set(candidate.required_inputs):
        return None
    return probe


def discovery_probe_values(output: Any, *, operation: str) -> dict[str, Any]:
    """Extract ephemeral probe values from a reviewed discovery read.

    The returned mapping may contain provider resource identifiers and must stay
    in memory inside the certification cascade. It is never logged, persisted,
    returned to the browser or included in an LLM prompt.
    """
    noun = str(operation).rsplit(".", 1)[-1].lower()
    for prefix in ("list_", "find_", "search_", "get_"):
        if noun.startswith(prefix):
            noun = noun[len(prefix):]
            break
    if noun.endswith("ies"):
        noun = noun[:-3] + "y"
    elif noun.endswith("s"):
        noun = noun[:-1]
    values: dict[str, Any] = {}
    visited = 0

    def put(key: str, value: Any) -> None:
        normalized = _OPERATION_PART.sub("_", str(key).lower()).strip("_")
        if (normalized and normalized not in values and len(values) < 80
                and isinstance(value, (str, int, float))
                and not isinstance(value, bool) and str(value).strip()):
            values[normalized] = value

    def walk(value: Any, depth: int = 0) -> None:
        nonlocal visited
        if depth > 6 or visited >= 5_000:
            return
        visited += 1
        if isinstance(value, Mapping):
            normalized = {
                _OPERATION_PART.sub("_", str(key).lower()).strip("_"): child
                for key, child in value.items()
            }
            for key, child in normalized.items():
                if key in _IDENTIFIER_FIELDS or key.endswith("_id"):
                    put(key, child)
                    if key == "id" and noun:
                        put(f"{noun}_id", child)
            if noun in {"repository", "repo"}:
                put("repo", normalized.get("name"))
                owner = normalized.get("owner")
                if isinstance(owner, Mapping):
                    put("owner", owner.get("login") or owner.get("name"))
            for key, child in value.items():
                if str(key).lower() in {"token", "secret", "authorization", "cookie"}:
                    continue
                walk(child, depth + 1)
        elif isinstance(value, list):
            for child in value[:250]:
                walk(child, depth + 1)

    walk(output)
    return values


def semantic_read_evidence(output: Any, raw_candidate: Mapping[str, Any]) -> dict[str, Any]:
    """Validate useful read semantics without retaining provider values."""
    expected = raw_candidate.get("outputs")
    required = {
        str(field.get("name") or "") for field in expected or ()
        if isinstance(field, Mapping) and field.get("required") is True
    }
    # Composio's reviewed adapter already enforces ``successful=true`` and
    # returns only the inner ``data`` value. Its registry nevertheless describes
    # the HTTP wrapper {data, successful, error}; do not require wrapper keys a
    # second time after that trust boundary has stripped them.
    provider_wrapper = bool(required) and required <= {"data", "successful", "error"} \
        and "data" in required
    if required and not provider_wrapper and not isinstance(output, Mapping):
        raise ActionCertificationError("sortie incompatible avec le contrat sémantique")
    if provider_wrapper and isinstance(output, Mapping) and "successful" in output:
        if output.get("successful") is not True:
            raise ActionCertificationError("lecture fournisseur non réussie")
        if output.get("error") not in (None, "", False, []):
            raise ActionCertificationError("lecture fournisseur en erreur")
        payload = output.get("data")
    elif isinstance(output, Mapping) and not provider_wrapper:
        if required - set(str(key) for key in output):
            raise ActionCertificationError("champs de sortie requis absents")
        if output.get("successful") is False:
            raise ActionCertificationError("lecture fournisseur non réussie")
        if output.get("error") not in (None, "", False, []):
            raise ActionCertificationError("lecture fournisseur en erreur")
        payload = output.get("data", output)
    else:
        payload = output
    non_empty = payload not in (None, "", [], {})
    return {
        "semantic_status": "valid_non_empty" if non_empty else "valid_empty",
        "semantic_score": 100 if non_empty else 80,
    }


def automatic_operation(
    *, candidate_id: str, candidates_path: pathlib.Path,
    managed: ManagedActionCatalog,
) -> str:
    """Derive one stable portable operation name without trusting model text."""
    candidate = CandidateActionCatalog.from_file(candidates_path).require(candidate_id)
    app = _OPERATION_PART.sub("_", candidate.app.lower()).strip("_")
    action = _OPERATION_PART.sub("_", candidate.action.lower()).strip("_")
    compact_app = app.replace("_", "")
    prefixes = tuple(dict.fromkeys((f"{app}_", f"{compact_app}_")))
    for prefix in prefixes:
        if action.startswith(prefix):
            action = action[len(prefix):]
            break
    base = f"{app}.{action}"[:180].rstrip("._")
    occupied = {row.operation: row for row in managed.contracts("composio")}
    current = occupied.get(base)
    if current is None or (
        current.app == candidate.app
        and current.provider_action == candidate.action
        and current.provider_version == candidate.version
    ):
        return base
    suffix = hashlib.sha256(candidate.key.encode("utf-8")).hexdigest()[:10]
    return f"{base[:168].rstrip('._')}.{suffix}"


def _output_shape(output: Any) -> str:
    """Normalize Python values to the metadata-only queue vocabulary."""
    if output is None:
        return "null"
    if isinstance(output, bool):
        return "boolean"
    if isinstance(output, Mapping):
        return "object"
    if isinstance(output, list):
        return "array"
    if isinstance(output, str):
        return "string"
    if isinstance(output, (int, float)):
        return "number"
    raise ActionCertificationError("forme de sortie fournisseur non certifiable")


def certify_read(
    *, workspace_id: str, candidate_id: str, operation: str,
    inputs: Mapping[str, Any], candidates_path: pathlib.Path,
    managed_path: pathlib.Path, provider_factory: Any,
) -> dict[str, Any]:
    """Execute one exact sandbox read and atomically promote its metadata contract."""
    catalog = CandidateActionCatalog.from_file(candidates_path)
    candidate = catalog.require(candidate_id)
    raw = _raw_candidate(candidates_path, candidate_id)
    if (candidate.provider != "composio" or candidate.effect != "read"
            or not candidate.sandbox_read_eligible):
        raise ActionCertificationError("seules les lectures sandbox éligibles sont certifiables")
    fields = raw.get("inputs")
    if not isinstance(fields, list):
        raise ActionCertificationError("schéma candidat invalide")
    allowed = frozenset(str(field.get("name") or "") for field in fields if isinstance(field, Mapping))
    required = frozenset(str(field.get("name") or "") for field in fields
                         if isinstance(field, Mapping) and field.get("required") is True)
    if set(inputs) - allowed or required - set(inputs):
        raise ActionCertificationError("fixture hors schéma candidat")
    contract = ManagedActionContract(
        provider="composio", operation=operation, app=candidate.app,
        component_key=operation, component_version="1.0.0",
        provider_action=candidate.action, provider_version=candidate.version,
        effect=Effect.READ, allowed_inputs=allowed, required_inputs=required,
    )
    existing = ManagedActionCatalog.from_file(managed_path)
    if any(row.operation == operation or row.provider_action == candidate.action
           for row in existing.contracts("composio")):
        raise ActionCertificationError("contrat déjà présent ou opération occupée")
    provider = provider_factory(ManagedActionCatalog((*existing.contracts(), contract)))
    inspector = getattr(provider, "inspect_candidate_read", None)
    if not callable(inspector):
        raise ActionCertificationError("preuve live du contrat fournisseur absente")
    try:
        live = inspector(candidate.app, candidate.action, candidate.version)
    except Exception as exc:  # noqa: BLE001 - provider details remain private
        raise ActionCertificationError("contrat fournisseur live non certifiable") from exc
    if (
        not isinstance(live, Mapping)
        or str(live.get("schema_hash") or "") != str(raw.get("schema_hash") or "")
        or {str(field.get("name") or "") for field in live.get("inputs") or ()} != allowed
    ):
        raise ActionCertificationError("dérive du contrat fournisseur détectée")
    accounts = [row for row in provider.list_accounts(workspace_id, candidate.app)
                if row.get("healthy") is True]
    if len(accounts) != 1:
        raise ActionCertificationError("un compte de test sain et non ambigu est requis")
    output = provider.execute_action(
        workspace_id, contract.component_key, contract.component_version,
        str(accounts[0]["id"]), inputs,
    )
    output_type = _output_shape(output)
    semantic = semantic_read_evidence(output, raw)
    rows = [
        {
            "provider": row.provider, "operation": row.operation, "app": row.app,
            "component_key": row.component_key, "component_version": row.component_version,
            "provider_action": row.provider_action, "provider_version": row.provider_version,
            "effect": row.effect.value, "allowed_inputs": sorted(row.allowed_inputs),
            "required_inputs": sorted(row.required_inputs),
            "required_any_of": [sorted(group) for group in row.required_any_of],
            "idempotent": row.idempotent, "delivery_semantics": row.delivery_semantics,
        }
        for row in (*existing.contracts(), contract)
    ]
    descriptor, temporary = tempfile.mkstemp(prefix=f".{managed_path.name}.", dir=managed_path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(rows, handle, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(temporary, managed_path)
        managed_path.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"certified": True, "operation": operation, "effect": "read",
            "output_shape": output_type, **semantic}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--candidate-id", required=True)
    parser.add_argument("--operation", required=True)
    parser.add_argument("--fixture", type=pathlib.Path, required=True)
    parser.add_argument("--candidates", type=pathlib.Path,
                        default=ROOT / "data/managed_action_candidates.json")
    parser.add_argument("--managed", type=pathlib.Path, required=True)
    parser.add_argument(
        "--certification-db", type=pathlib.Path,
        help="File tenant queue DB to close after the real read succeeds",
    )
    parser.add_argument("--approve-read-only", action="store_true")
    args = parser.parse_args()
    if not args.approve_read_only:
        raise SystemExit("--approve-read-only requis")
    fixture = _private_json(args.fixture)
    if not isinstance(fixture, Mapping):
        raise SystemExit("fixture invalide")
    import sys
    sys.path.insert(0, str(ROOT / "site"))
    from integrations.composio import ComposioProvider
    queue = None
    if args.certification_db is not None:
        from action_certification_store import ActionCertificationStore
        queue = ActionCertificationStore({
            "FLUXO_ACTION_CERTIFICATION_DB": str(args.certification_db),
        })
        queued = queue.list(args.workspace_id, candidate_ids={args.candidate_id})
        if len(queued) != 1 or queued[0]["state"] not in {
            "needs_read_fixture", "certification_failed",
        }:
            raise SystemExit("demande de certification absente de la file tenant")
    result = certify_read(
        workspace_id=args.workspace_id, candidate_id=args.candidate_id,
        operation=args.operation, inputs=fixture,
        candidates_path=args.candidates, managed_path=args.managed,
        provider_factory=lambda catalog: ComposioProvider.from_env(catalog=catalog),
    )
    if queue is not None:
        queue.finish(
            args.workspace_id, args.candidate_id, certified=True,
            operation=args.operation, output_shape=result["output_shape"],
        )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
