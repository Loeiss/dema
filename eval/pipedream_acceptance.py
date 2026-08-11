#!/usr/bin/env python3
"""Real, read-only acceptance harness for the Pipedream Connect spike.

The harness proves the boundary that matters to Fluxo: two authenticated
workspaces get distinct account sets, cannot use each other's account
references, and can execute one exact, server-audited read action through the
neutral IR and sandbox router.

OAuth Connect links and action outputs exist only in memory.  The emitted JSON
report contains no workspace IDs, account IDs, tokens, inputs, or raw customer
data.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import pathlib
import stat
import tempfile
from typing import Any, Callable, Mapping, Protocol
import uuid
import webbrowser


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent

try:  # Package imports when called from tests or another module.
    from .automation_ir import AutomationIR, IRValidationError
    from .execution_router import sanitize_result
    from .runtime_orchestrator import RuntimeOrchestrator
    from .runtime_selector import RuntimeSelector, default_runtime_profiles
except ImportError:  # Direct ``python eval/pipedream_acceptance.py`` execution.
    from automation_ir import AutomationIR, IRValidationError
    from execution_router import sanitize_result
    from runtime_orchestrator import RuntimeOrchestrator
    from runtime_selector import RuntimeSelector, default_runtime_profiles

# ``site`` clashes with Python's standard-library site module, so the concrete
# adapter is imported lazily in main() after inserting ROOT/site on sys.path.


MAX_INPUT_BYTES = 1_000_000
REPORT_SCHEMA_VERSION = "1.0"
CANDIDATE_APP = "google_drive"
CANDIDATE_COMPONENT = "google_drive-search-files"
CANDIDATE_VERSION = "0.0.2"


@dataclass(frozen=True)
class AuditedAcceptanceContract:
    """One source-reviewed candidate the live harness may exercise."""

    app: str
    component_key: str
    component_version: str
    effect: str
    source_revision: str

    @property
    def identity(self) -> tuple[str, str, str]:
        """Return the immutable app/component/version identity."""
        return self.app, self.component_key, self.component_version


# Environment variables and CLI flags only select entries from this immutable,
# code-reviewed manifest. They can never widen it. Adding any other component
# or version therefore requires an explicit source change and review first.
FLUXO_ACCEPTANCE_MANIFEST = (
    AuditedAcceptanceContract(
        app=CANDIDATE_APP,
        component_key=CANDIDATE_COMPONENT,
        component_version=CANDIDATE_VERSION,
        effect="read",
        source_revision="6d4056af061018abb53eb5658667348e698d5c8c",
    ),
)
_AUDITED_ACCEPTANCE_IDENTITIES = frozenset(
    contract.identity for contract in FLUXO_ACCEPTANCE_MANIFEST
    if contract.effect == "read"
)


class AcceptanceProvider(Protocol):
    """Existing Pipedream adapter surface consumed by this harness."""

    def create_connect_link(self, workspace_id: str, app: str) -> str: ...

    def list_accounts(self, workspace_id: str, app: str | None = None) -> list[dict[str, Any]]: ...

    def list_actions(self, app: str, *, limit: int = 100) -> list[dict[str, Any]]: ...

    def retrieve_action(self, component_key: str, component_version: str) -> dict[str, Any]: ...

    def effect_for_action(self, component_key: str, component_version: str) -> str | None: ...

    def execute_action(
        self,
        workspace_id: str,
        component_key: str,
        component_version: str,
        account_ref: str | None,
        inputs: Mapping[str, Any],
    ) -> Any: ...


class AcceptanceFailure(RuntimeError):
    """A report-safe acceptance failure with no provider response attached."""

    def __init__(self, category: str):
        self.category = category
        super().__init__(category)


@dataclass(frozen=True)
class AcceptanceConfig:
    """Non-secret inputs for one two-workspace acceptance run."""

    app: str
    component_key: str
    component_version: str
    workspace_a: str
    workspace_b: str
    inputs_a: Mapping[str, Any]
    inputs_b: Mapping[str, Any]
    account_a: str | None = None
    account_b: str | None = None
    open_connect: bool = False

    def __post_init__(self) -> None:
        for name in ("app", "component_key", "component_version", "workspace_a", "workspace_b"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise AcceptanceFailure("invalid_configuration")
        if (self.app, self.component_key, self.component_version) \
                not in _AUDITED_ACCEPTANCE_IDENTITIES:
            raise AcceptanceFailure("action_not_in_audited_manifest")
        if self.workspace_a.strip() == self.workspace_b.strip():
            raise AcceptanceFailure("workspaces_must_be_distinct")
        if not isinstance(self.inputs_a, Mapping) or not isinstance(self.inputs_b, Mapping):
            raise AcceptanceFailure("inputs_must_be_objects")
        if sanitize_result(dict(self.inputs_a)) != dict(self.inputs_a) \
                or sanitize_result(dict(self.inputs_b)) != dict(self.inputs_b):
            raise AcceptanceFailure("inputs_contain_sensitive_values")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _action_key(row: Mapping[str, Any]) -> str:
    return str(row.get("key") or row.get("id") or row.get("component_key") or "")


def _account_id(row: Mapping[str, Any]) -> str:
    return str(row.get("id") or "")


def _matching_accounts(rows: list[dict[str, Any]], app: str) -> list[dict[str, Any]]:
    return [row for row in rows if str(row.get("app") or "") == app and _account_id(row)]


def _select_account(
    rows: list[dict[str, Any]], app: str, requested: str | None,
) -> tuple[str, dict[str, Any]]:
    matches = _matching_accounts(rows, app)
    if requested is not None:
        matches = [row for row in matches if _account_id(row) == requested]
        if not matches:
            raise AcceptanceFailure("selected_account_not_found")
    elif len(matches) != 1:
        raise AcceptanceFailure("account_missing" if not matches else "account_ambiguous")
    selected = matches[0]
    if selected.get("dead") is True or selected.get("healthy") is not True:
        raise AcceptanceFailure("account_unhealthy")
    return _account_id(selected), selected


def _account_summary(rows: list[dict[str, Any]], app: str) -> dict[str, int]:
    matches = _matching_accounts(rows, app)
    return {
        "matching": len(matches),
        "healthy": sum(row.get("healthy") is True and row.get("dead") is not True for row in matches),
        "dead": sum(row.get("dead") is True for row in matches),
    }


def _output_summary(output: Any) -> dict[str, Any]:
    """Prove an output was received without retaining or fingerprinting its data."""
    safe = sanitize_result(output)
    if isinstance(safe, Mapping):
        shape = "object"
    elif isinstance(safe, list):
        shape = "array"
    else:
        shape = type(safe).__name__
    return {
        "shape": shape,
        "received": output is not None,
    }


def _result_summary(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "status": str(result.get("status") or "failed"),
        "error_category": result.get("error_category"),
        "output": _output_summary(result.get("output")),
    }


def _open_connections(
    provider: AcceptanceProvider,
    config: AcceptanceConfig,
    opener: Callable[[str], Any],
    waiter: Callable[[str], Any],
) -> int:
    opened = 0
    for label, workspace in (("A", config.workspace_a), ("B", config.workspace_b)):
        # The short-lived URL contains a Connect token.  It is passed directly
        # to the browser and is never printed, returned, or persisted.
        link = provider.create_connect_link(workspace, config.app)
        if opener(link) is False:
            raise AcceptanceFailure("connect_window_not_opened")
        opened += 1
        waiter(f"Autorisez le compte de test {label}, puis appuyez sur Entrée.")
    return opened


def _prove_action_version(
    provider: AcceptanceProvider, app: str, component_key: str, component_version: str,
) -> dict[str, Any]:
    discovered = provider.list_actions(app, limit=100)
    if not any(_action_key(row) == component_key for row in discovered):
        raise AcceptanceFailure("action_not_discovered")
    definition = provider.retrieve_action(component_key, component_version)
    if _action_key(definition) != component_key:
        raise AcceptanceFailure("component_key_mismatch")
    if str(definition.get("version") or "") != component_version:
        raise AcceptanceFailure("component_version_mismatch")
    annotations = definition.get("annotations")
    if not isinstance(annotations, Mapping):
        raise AcceptanceFailure("action_annotations_missing")
    if annotations.get("readOnlyHint") is not True or annotations.get("destructiveHint") is not False:
        raise AcceptanceFailure("action_annotations_not_read_only")
    if provider.effect_for_action(component_key, component_version) != "read":
        raise AcceptanceFailure("action_not_audited_read")
    return {
        "discovered_action_count": len(discovered),
        "read_only_hint": True,
        "destructive_hint": False,
    }


def _prove_cross_isolation(
    provider: AcceptanceProvider,
    config: AcceptanceConfig,
    account_a: str,
    account_b: str,
) -> dict[str, bool]:
    if account_a == account_b:
        raise AcceptanceFailure("account_sets_overlap")

    checks = ((config.workspace_a, account_b, config.inputs_a),
              (config.workspace_b, account_a, config.inputs_b))
    rejected: list[bool] = []
    for workspace, foreign_account, inputs in checks:
        try:
            # This exact component is already proven read-only.  If the adapter
            # has an isolation defect the attempt may read, but it cannot write.
            provider.execute_action(
                workspace,
                config.component_key,
                config.component_version,
                foreign_account,
                inputs,
            )
        except LookupError:
            rejected.append(True)
        else:
            raise AcceptanceFailure("cross_workspace_account_accepted")
    return {"a_cannot_use_b": rejected[0], "b_cannot_use_a": rejected[1]}


def _read_ir(
    *, build_id: str, config: AcceptanceConfig, account_ref: str, inputs: Mapping[str, Any],
) -> AutomationIR:
    return AutomationIR.from_dict({
        "schema_version": "1.0",
        "build_id": build_id,
        "steps": [{
            "step_id": "pipedream-read",
            "kind": "integration_action",
            "effect": "read",
            "provider": "pipedream",
            "component_key": config.component_key,
            "component_version": config.component_version,
            "account_ref": account_ref,
            "inputs": dict(inputs),
        }],
        "metadata": {"purpose": "pipedream_acceptance"},
    })


def run_acceptance(
    provider: AcceptanceProvider,
    config: AcceptanceConfig,
    *,
    opener: Callable[[str], Any] = webbrowser.open,
    waiter: Callable[[str], Any] = input,
) -> dict[str, Any]:
    """Run the real two-workspace acceptance contract and return a safe report."""
    run_id = uuid.uuid4().hex
    opened = _open_connections(provider, config, opener, waiter) if config.open_connect else 0
    action_evidence = _prove_action_version(
        provider, config.app, config.component_key, config.component_version
    )

    accounts_a = provider.list_accounts(config.workspace_a, config.app)
    accounts_b = provider.list_accounts(config.workspace_b, config.app)
    account_a, _selected_a = _select_account(accounts_a, config.app, config.account_a)
    account_b, _selected_b = _select_account(accounts_b, config.app, config.account_b)

    ids_a = {_account_id(row) for row in accounts_a if _account_id(row)}
    ids_b = {_account_id(row) for row in accounts_b if _account_id(row)}
    if ids_a & ids_b:
        raise AcceptanceFailure("account_sets_overlap")
    isolation = _prove_cross_isolation(provider, config, account_a, account_b)

    results: list[dict[str, Any]] = []
    selector = RuntimeSelector(default_runtime_profiles(
        n8n_ready=False,
        pipedream_ready=True,
        pipedream_read_actions={(config.component_key, config.component_version)},
    ))
    for label, workspace, account, inputs in (
        ("a", config.workspace_a, account_a, config.inputs_a),
        ("b", config.workspace_b, account_b, config.inputs_b),
    ):
        automation = _read_ir(
            build_id=f"pd-accept-{label}-{run_id}",
            config=config,
            account_ref=account,
            inputs=inputs,
        )
        outcome = RuntimeOrchestrator(
            selector,
            {"pipedream": provider},
            workspace_id=workspace,
            automation_id=f"pipedream-acceptance-{label}",
            mode="sandbox",
        ).execute(automation)
        routed = outcome.results[0].to_dict()
        if routed["status"] != "succeeded":
            raise AcceptanceFailure(str(routed.get("error_category") or "read_execution_failed"))
        results.append(routed)

    report = {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": _utc_now(),
        "provider": "pipedream",
        "mode": "real_read_acceptance",
        "status": "passed",
        "connection_flows_opened": opened,
        "action": {
            "app": config.app,
            "component_key": config.component_key,
            "component_version": config.component_version,
            "discovered": True,
            **action_evidence,
            "effect_contract": "read",
        },
        "workspaces": {
            "a": {
                "accounts": _account_summary(accounts_a, config.app),
                "execution": _result_summary(results[0]),
            },
            "b": {
                "accounts": _account_summary(accounts_b, config.app),
                "execution": _result_summary(results[1]),
            },
        },
        "isolation": {
            "listed_account_sets_disjoint": True,
            **isolation,
        },
        "privacy": {
            "raw_outputs_persisted": False,
            "workspace_ids_persisted": False,
            "account_ids_persisted": False,
            "connect_links_persisted": False,
        },
    }
    # A final generic pass protects the report if a provider later adds a field
    # with a sensitive name to one of the public summaries.
    return sanitize_result(report)


def failure_report(category: str) -> dict[str, Any]:
    """Return a minimal failure report without exception text or identifiers."""
    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": _utc_now(),
        "provider": "pipedream",
        "mode": "real_read_acceptance",
        "status": "failed",
        "error_category": str(category or "unexpected_error")[:100],
        "privacy": {
            "raw_outputs_persisted": False,
            "workspace_ids_persisted": False,
            "account_ids_persisted": False,
            "connect_links_persisted": False,
        },
    }


def load_inputs(path: pathlib.Path | None) -> dict[str, Any]:
    """Load one private, regular, bounded JSON file without echoing content."""
    if path is None:
        return {}
    candidate = path.expanduser()
    descriptor: int | None = None
    try:
        if candidate.is_symlink():
            raise AcceptanceFailure("inputs_file_unsafe")
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        descriptor = os.open(candidate, flags)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise AcceptanceFailure("inputs_file_unsafe")
        if metadata.st_mode & 0o077:
            raise AcceptanceFailure("inputs_file_permissions")
        with os.fdopen(descriptor, "rb") as handle:
            descriptor = None
            raw = handle.read(MAX_INPUT_BYTES + 1)
    except AcceptanceFailure:
        raise
    except OSError as exc:
        raise AcceptanceFailure("inputs_file_unreadable") from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)
    if len(raw) > MAX_INPUT_BYTES:
        raise AcceptanceFailure("inputs_file_too_large")
    try:
        payload = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AcceptanceFailure("inputs_file_invalid_json") from exc
    if not isinstance(payload, dict):
        raise AcceptanceFailure("inputs_must_be_objects")
    return payload


def write_report(report: Mapping[str, Any], destination: pathlib.Path | None) -> str:
    """Serialize a safe report and optionally write it atomically with mode 0600."""
    encoded = json.dumps(
        sanitize_result(report), ensure_ascii=False, allow_nan=False, sort_keys=True, indent=2
    ) + "\n"
    if destination is None:
        return encoded
    parent = destination.expanduser().resolve().parent
    if not parent.is_dir():
        raise AcceptanceFailure("report_parent_missing")
    temporary: pathlib.Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=parent, prefix=".pipedream-acceptance-",
            suffix=".tmp", delete=False,
        ) as handle:
            handle.write(encoded)
            temporary = pathlib.Path(handle.name)
        temporary.chmod(0o600)
        os.replace(temporary, destination.expanduser().resolve())
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    return encoded


def _parser(env: Mapping[str, str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    # Flags select one code-reviewed manifest entry. AcceptanceConfig refuses
    # any tuple absent from that manifest before the first provider call.
    parser.add_argument(
        "--app", default=env.get("PIPEDREAM_ACCEPTANCE_APP") or CANDIDATE_APP
    )
    parser.add_argument(
        "--component-key",
        default=env.get("PIPEDREAM_ACCEPTANCE_COMPONENT") or CANDIDATE_COMPONENT,
    )
    parser.add_argument(
        "--component-version",
        default=env.get("PIPEDREAM_ACCEPTANCE_VERSION") or CANDIDATE_VERSION,
    )
    parser.add_argument("--workspace-a", default=env.get("PIPEDREAM_ACCEPTANCE_WORKSPACE_A"))
    parser.add_argument("--workspace-b", default=env.get("PIPEDREAM_ACCEPTANCE_WORKSPACE_B"))
    parser.add_argument("--account-a", default=env.get("PIPEDREAM_ACCEPTANCE_ACCOUNT_A"))
    parser.add_argument("--account-b", default=env.get("PIPEDREAM_ACCEPTANCE_ACCOUNT_B"))
    parser.add_argument("--inputs-a", type=pathlib.Path)
    parser.add_argument("--inputs-b", type=pathlib.Path)
    parser.add_argument("--connect", action="store_true",
                        help="ouvrir séquentiellement deux parcours OAuth Pipedream Connect")
    parser.add_argument("--report", type=pathlib.Path,
                        help="rapport expurgé ; utilisez de préférence un chemin sous /tmp")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser(os.environ).parse_args(argv)
    report: dict[str, Any]
    try:
        import sys

        site_dir = str(ROOT / "site")
        if site_dir not in sys.path:
            sys.path.insert(0, site_dir)
        from integrations.pipedream import (  # noqa: PLC0415
            PipedreamAPIError,
            PipedreamConfigurationError,
            PipedreamProvider,
        )

        config = AcceptanceConfig(
            app=args.app,
            component_key=args.component_key,
            component_version=args.component_version,
            workspace_a=args.workspace_a,
            workspace_b=args.workspace_b,
            account_a=args.account_a,
            account_b=args.account_b,
            inputs_a=load_inputs(args.inputs_a),
            inputs_b=load_inputs(args.inputs_b),
            open_connect=args.connect,
        )
        # This one-off candidate allow-list exists only inside the acceptance
        # process. The regular Fluxo server remains closed until a passed live
        # report justifies adding the exact contract to PIPEDREAM_READ_ACTIONS.
        provider = PipedreamProvider.from_env(
            read_action_allowlist={(config.component_key, config.component_version)},
        )
        report = run_acceptance(provider, config)
    except AcceptanceFailure as exc:
        report = failure_report(exc.category)
    except IRValidationError:
        report = failure_report("invalid_automation_ir")
    except (PipedreamAPIError, PipedreamConfigurationError) as exc:
        report = failure_report(str(getattr(exc, "category", "provider_configuration")))
    except (TypeError, ValueError):
        report = failure_report("invalid_configuration")
    except Exception:  # noqa: BLE001 - do not expose provider or SDK exception text
        report = failure_report("unexpected_error")

    try:
        rendered = write_report(report, args.report)
    except AcceptanceFailure as exc:
        rendered = write_report(failure_report(exc.category), None)
        report = failure_report(exc.category)
    print(rendered, end="")
    return 0 if report.get("status") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
