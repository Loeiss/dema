#!/usr/bin/env python3
"""Run reviewed managed verticals with tightly controlled real writes.

The normal acceptance harness performs real reads and captures every write.
This second gate is deliberately harder to invoke: it requires an explicit
flag, compiles only reviewed verticals, runs a sandbox preflight first and
uses the durable outbox for both the first production pass and its replay.
No provider output, account identifier, input value or customer value is
serialized in the report.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import pathlib
from typing import Any, Mapping

try:
    from .automation_ir import Effect
    from .managed_action_catalog import ManagedActionCatalog
    from .managed_compiler import ManagedCompileContext, ManagedProviderCompiler
    from .managed_executor import ExecutionMode, ManagedGraphExecutor
    from .managed_vertical_acceptance import (_cases, _load_dotenv,
                                               write_private)
except ImportError:  # pragma: no cover
    from automation_ir import Effect
    from managed_action_catalog import ManagedActionCatalog
    from managed_compiler import ManagedCompileContext, ManagedProviderCompiler
    from managed_executor import ExecutionMode, ManagedGraphExecutor
    from managed_vertical_acceptance import _cases, _load_dotenv, write_private


ROOT = pathlib.Path(__file__).resolve().parent.parent
_ALLOWED_REAL_WRITES = frozenset({
    "gmail.create_draft",
    "google_sheets.upsert_rows",
    "slack.send_message",
})


class ProductionAcceptanceError(RuntimeError):
    """Secret-free production acceptance failure."""


class _StoreLedger:
    """Minimal durable outbox adapter without importing the server worker."""

    def __init__(self, store: Any):
        self._store = store

    def prepare(self, automation_id: str, key: str) -> str | None:
        return self._store.prepare_graph_effect(automation_id, key)

    def settle(self, automation_id: str, reservation: str, *, succeeded: bool) -> None:
        self._store.settle_graph_effect(
            automation_id, reservation, succeeded=succeeded,
        )

    def status(self, automation_id: str, key: str) -> str | None:
        return self._store.graph_effect_status(automation_id, key)


class _CountingGuardedProvider:
    """Permit only the three reviewed, bounded acceptance write operations."""

    def __init__(self, provider: Any):
        self._provider = provider
        self.write_calls = 0

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    def execute_action(
        self, workspace_id: str, component_key: str, component_version: str,
        account_ref: str | None, inputs: Mapping[str, Any],
    ) -> Any:
        effect = self._provider.effect_for_action(component_key, component_version)
        if effect == Effect.WRITE.value:
            if component_key not in _ALLOWED_REAL_WRITES:
                raise ProductionAcceptanceError("acceptance_write_not_allowed")
            # The reviewed recipes already cap foreach. Keep an independent
            # boundary here so a future recipe change cannot fan out silently.
            if component_key == "google_sheets.upsert_rows":
                rows = inputs.get("rows")
                if not isinstance(rows, list) or len(rows) > 100:
                    raise ProductionAcceptanceError("acceptance_write_too_large")
            if component_key == "slack.send_message":
                text = inputs.get("markdown_text")
                if not isinstance(text, str) or not 1 <= len(text) <= 8_000:
                    raise ProductionAcceptanceError("acceptance_write_too_large")
            if component_key == "gmail.create_draft":
                body = inputs.get("body")
                if not isinstance(body, str) or not 1 <= len(body) <= 20_000:
                    raise ProductionAcceptanceError("acceptance_write_too_large")
            self.write_calls += 1
        return self._provider.execute_action(
            workspace_id, component_key, component_version, account_ref, inputs,
        )


def _safe_steps(outcome: Any) -> list[dict[str, Any]]:
    return [
        {
            "step_id": str(row.step_id),
            "status": str(row.status),
            "error_category": str(row.error_category) if row.error_category else None,
        }
        for row in outcome.steps
    ]


def run_production_acceptance(
    workspace_id: str, catalog: ManagedActionCatalog, providers: dict[str, Any],
    store: Any, *, case_ids: frozenset[str],
) -> dict[str, Any]:
    """Preflight, execute and replay selected reviewed verticals."""
    if not case_ids:
        raise ValueError("au moins un cas explicite est requis")
    composio = providers.get("composio")
    if composio is None or providers.get("isolated_code") is None:
        raise ValueError("providers d'acceptation incomplets")
    selected = tuple(case for case in _cases() if case.case_id in case_ids)
    if {case.case_id for case in selected} != set(case_ids):
        raise ValueError("sélection de cas invalide")

    accounts: dict[str, str] = {}
    for app in {contract.app for contract in catalog.contracts("composio")}:
        healthy = [row for row in composio.list_accounts(workspace_id, app)
                   if row.get("healthy") is True]
        if len(healthy) == 1:
            accounts[app] = str(healthy[0]["id"])
    compiler = ManagedProviderCompiler(
        catalog, ManagedCompileContext("composio", accounts),
    )
    guarded = _CountingGuardedProvider(composio)
    run_providers = dict(providers)
    run_providers["composio"] = guarded
    results: list[dict[str, Any]] = []
    for case in selected:
        row: dict[str, Any] = {"case_id": case.case_id, "status": "failed"}
        graph_id: str | None = None
        try:
            planned = case.build(catalog)
            required_apps = {
                catalog.require_operation("composio", step.operation).app
                for step in planned.logical.steps
                if getattr(step.kind, "value", None) == "integration_action"
            }
            if required_apps - set(accounts):
                raise ProductionAcceptanceError("account_missing")
            automation = compiler.compile(planned.logical, trigger=planned.trigger)
            created = store.create_graph(
                workspace_id, f"Acceptation {case.case_id}", automation, activate=False,
            )
            graph_id = str(created["id"])
            sandbox = ManagedGraphExecutor(
                run_providers, workspace_id=workspace_id,
                automation_id=graph_id,
                mode=ExecutionMode.SANDBOX,
            ).execute(automation)
            if sandbox.status != "succeeded":
                row.update({"status": "preflight_failed", "preflight": _safe_steps(sandbox)})
                results.append(row)
                continue
            before = guarded.write_calls
            production = ManagedGraphExecutor(
                run_providers, workspace_id=workspace_id,
                automation_id=graph_id,
                mode=ExecutionMode.PRODUCTION, ledger=_StoreLedger(store),
            ).execute(automation)
            after_first = guarded.write_calls
            replay = ManagedGraphExecutor(
                run_providers, workspace_id=workspace_id,
                automation_id=graph_id,
                mode=ExecutionMode.PRODUCTION, ledger=_StoreLedger(store),
            ).execute(automation)
            after_replay = guarded.write_calls
            replay_calls = after_replay - after_first
            successful_write_calls = sum(
                int(result.iterations)
                for result, step in zip(production.steps, automation.steps)
                if step.effect is Effect.WRITE and result.status == "succeeded"
            )
            row.update({
                "status": (
                    "passed" if production.status == replay.status == "succeeded"
                    and replay_calls == 0 else "failed"
                ),
                "preflight": _safe_steps(sandbox),
                "production": _safe_steps(production),
                "replay": _safe_steps(replay),
                "provider_write_attempts": after_first - before,
                "successful_write_calls": successful_write_calls,
                "replay_provider_writes": replay_calls,
            })
        except Exception:  # noqa: BLE001 - provider/customer details stay private
            row["error_category"] = "production_acceptance_boundary"
        finally:
            if graph_id is not None:
                try:
                    store.delete_draft_graph(workspace_id, graph_id)
                except Exception:  # noqa: BLE001 - cleanup failure stays private
                    row["cleanup_status"] = "failed"
        results.append(row)
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "controlled_real_writes_and_replay",
        "customer_outputs_persisted": False,
        "account_ids_persisted": False,
        "input_values_persisted": False,
        "cases": len(results),
        "passed": sum(row["status"] == "passed" for row in results),
        "provider_write_attempts": sum(
            int(row.get("provider_write_attempts", 0)) for row in results
        ),
        "successful_write_calls": sum(
            int(row.get("successful_write_calls", 0)) for row in results
        ),
        "replay_provider_writes": sum(
            int(row.get("replay_provider_writes", 0)) for row in results
        ),
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--catalog", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--case", action="append", required=True, dest="cases")
    parser.add_argument("--allow-real-writes", action="store_true")
    args = parser.parse_args()
    if not args.allow_real_writes:
        raise SystemExit("--allow-real-writes requis")
    _load_dotenv(ROOT / ".env")
    import sys
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "site"))
    from automation_store import AutomationStore
    from integrations.composio import ComposioProvider
    from polyglot_runtime import (ModalSandboxBackend, PolyglotExecutionProvider,
                                  PolyglotRuntime)

    catalog = ManagedActionCatalog.from_file(args.catalog)
    backend = ModalSandboxBackend()
    if not backend.certified():
        raise SystemExit("runtime Modal non certifié")
    store = AutomationStore()
    report = run_production_acceptance(
        args.workspace_id, catalog,
        {
            "composio": ComposioProvider.from_env(catalog=catalog),
            "isolated_code": PolyglotExecutionProvider(PolyglotRuntime(backend)),
        },
        store, case_ids=frozenset(args.cases),
    )
    write_private(args.report, report)
    print(json.dumps({
        "cases": report["cases"], "passed": report["passed"],
        "provider_write_attempts": report["provider_write_attempts"],
        "successful_write_calls": report["successful_write_calls"],
        "replay_provider_writes": report["replay_provider_writes"],
    }))
    return 0 if report["passed"] == report["cases"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
