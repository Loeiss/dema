#!/usr/bin/env python3
"""Run the ten reviewed Fluxo verticals against real tenant reads.

All provider writes are captured by the sandbox executor. Provider outputs,
account identifiers and customer values are never serialized in the report.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import pathlib
import tempfile
from typing import Any, Callable

try:
    from .automation_ir import Effect
    from .managed_action_catalog import ManagedActionCatalog
    from .managed_compiler import ManagedCompileContext, ManagedProviderCompiler
    from .managed_executor import ExecutionMode, ManagedGraphExecutor
    from .managed_planner import ManagedLogicalPlan
    from .polyglot_runtime import Language, REVIEWED_RUNTIMES
    from .vertical_called_contacts import build_called_contacts_plan
    from .vertical_common_managed import build_common_vertical_plan
    from .vertical_email_journal import build_email_journal_plan
except ImportError:  # pragma: no cover
    from automation_ir import Effect
    from managed_action_catalog import ManagedActionCatalog
    from managed_compiler import ManagedCompileContext, ManagedProviderCompiler
    from managed_executor import ExecutionMode, ManagedGraphExecutor
    from managed_planner import ManagedLogicalPlan
    from polyglot_runtime import Language, REVIEWED_RUNTIMES
    from vertical_called_contacts import build_called_contacts_plan
    from vertical_common_managed import build_common_vertical_plan
    from vertical_email_journal import build_email_journal_plan


ROOT = pathlib.Path(__file__).resolve().parent.parent
_BOUNDARY_CATEGORIES = {
    "plan": "acceptance_plan_boundary",
    "compile": "acceptance_compile_boundary",
    "execution": "acceptance_execution_boundary",
}


@dataclass(frozen=True)
class AcceptanceCase:
    case_id: str
    build: Callable[[ManagedActionCatalog], ManagedLogicalPlan]


def _boundary_failure(case_id: str, phase: str) -> dict[str, Any]:
    """Return a phase-only failure row without serializing exception data."""
    category = _BOUNDARY_CATEGORIES[phase]
    return {
        "case_id": case_id, "status": "failed", "steps": 0,
        "reads_succeeded": 0, "writes_captured": 0,
        "conditions_skipped": 0, "failures": 1,
        "failure_categories": [category],
        "failed_steps": [{"step_id": phase, "error_category": category}],
    }


def _cases() -> tuple[AcceptanceCase, ...]:
    python = REVIEWED_RUNTIMES[Language.PYTHON]
    called_request = (
        "Toutes les 30 minutes, dans HubSpot cherche les contacts appelés. Mets-les dans "
        "le classeur Google Sheets fluxo-acceptance-sheet, onglet Contacts, puis envoie "
        "le résumé Gmail à acceptance@example.test."
    )
    called_payload = {"steps": [
        {"operation": "hubspot.search_calls", "inputs": {}},
        {"operation": "hubspot.read_call_contact_associations", "inputs": {}},
        {"operation": "hubspot.read_contacts_batch", "inputs": {}},
        {"operation": "google_sheets.upsert_rows", "inputs": {}},
        {"operation": "gmail.send_email", "inputs": {
            "recipient_email": "acceptance@example.test", "subject": "Acceptation Fluxo",
        }},
    ]}
    journal_request = (
        "Toutes les 15 minutes, journalise dans Google Sheets spreadsheetId "
        "fluxo-acceptance-sheet, onglet Emails, les emails Gmail correspondant à la "
        "requête in:inbox newer_than:7d."
    )
    journal_payload = {"steps": [
        {"operation": "gmail.list_messages", "inputs": {"q": "in:inbox newer_than:7d"}},
        {"operation": "gmail.fetch_message", "inputs": {"message_id": "server-owned"}},
        {"operation": "google_sheets.upsert_rows", "inputs": {
            "spreadsheetId": "fluxo-acceptance-sheet", "sheetName": "Emails",
        }},
    ]}
    requests = {
        "slack_alert": (
            "Chaque heure, recherche dans Slack les messages contenant FLUXO-CERT "
            "puis envoie une alerte dans le canal fluxo-certification."
        ),
        "notion_digest": (
            "Chaque matin, liste les pages Notion modifiées hier et envoie un résumé "
            "dans le canal Slack fluxo-certification."
        ),
        "hubspot_report": (
            "Chaque jour, liste dans un rapport les entreprises HubSpot sans domaine ou "
            "site internet et récupère leurs contacts."
        ),
        "gmail_draft_review": (
            "Chaque matin, trouve les fils Gmail sans réponse depuis deux jours et prépare "
            "un brouillon de relance pour chacun."
        ),
        "hubspot_deal_digest": (
            "Chaque soir, liste les transactions HubSpot encore ouvertes et prépare un résumé par étape."
        ),
        "notion_database_digest": (
            "Chaque lundi, interroge la base Notion Projets et résume les lignes dont le statut est Bloqué."
        ),
        "slack_thread_digest": (
            "Toutes les deux heures, récupère les nouveaux fils du canal Slack fluxo-certification et résume "
            "les conversations sans réponse."
        ),
        "sheets_quality_report": (
            "Chaque nuit, lis la feuille Google Sheets fluxo-acceptance-sheet, onglet Commandes, "
            "et compte les lignes sans email."
        ),
    }
    return (
        AcceptanceCase("called_contacts", lambda catalog: build_called_contacts_plan(
            called_payload, catalog, "composio", build_id="accept-called",
            request_text=called_request, python_runtime_version=python,
        )),
        AcceptanceCase("gmail_journal", lambda catalog: build_email_journal_plan(
            journal_payload, catalog, "composio", build_id="accept-journal",
            request_text=journal_request, python_runtime_version=python,
        )),
        *(AcceptanceCase(case_id, lambda catalog, text=text, case_id=case_id:
            build_common_vertical_plan(
                text, catalog, "composio", build_id=f"accept-{case_id}",
                python_runtime_version=python,
            )) for case_id, text in requests.items()),
    )


def run_acceptance(workspace_id: str, catalog: ManagedActionCatalog,
                   providers: dict[str, Any], *,
                   case_ids: frozenset[str] | None = None) -> dict[str, Any]:
    """Execute real reads and captured writes for all reviewed verticals."""
    composio = providers.get("composio")
    if composio is None or providers.get("isolated_code") is None:
        raise ValueError("providers d'acceptation incomplets")
    accounts: dict[str, str] = {}
    ambiguous: set[str] = set()
    apps = {contract.app for contract in catalog.contracts("composio")}
    for app in apps:
        healthy = [row for row in composio.list_accounts(workspace_id, app)
                   if row.get("healthy") is True]
        if len(healthy) == 1:
            accounts[app] = str(healthy[0]["id"])
        elif len(healthy) > 1:
            ambiguous.add(app)
    compiler = ManagedProviderCompiler(
        catalog, ManagedCompileContext("composio", accounts),
    )
    results = []
    selected_cases = tuple(
        case for case in _cases() if case_ids is None or case.case_id in case_ids
    )
    if not selected_cases or (case_ids is not None
                              and {case.case_id for case in selected_cases} != set(case_ids)):
        raise ValueError("sélection de cas invalide")
    for case in selected_cases:
        try:
            planned = case.build(catalog)
            required_apps = {
                catalog.require_operation("composio", step.operation).app
                for step in planned.logical.steps if step.kind.value == "integration_action"
            }
        except Exception:  # noqa: BLE001 - never expose planner/customer data
            results.append(_boundary_failure(case.case_id, "plan"))
            continue
        missing = required_apps - set(accounts)
        if missing:
            state = "account_ambiguous" if missing & ambiguous else "account_missing"
            results.append({"case_id": case.case_id, "status": state,
                            "required_apps": len(required_apps)})
            continue
        try:
            automation = compiler.compile(planned.logical, trigger=planned.trigger)
        except Exception:  # noqa: BLE001 - never expose compiler/customer data
            results.append(_boundary_failure(case.case_id, "compile"))
            continue
        try:
            outcome = ManagedGraphExecutor(
                providers, workspace_id=workspace_id, automation_id=case.case_id,
                mode=ExecutionMode.SANDBOX,
            ).execute(automation)
            statuses = [row.status for row in outcome.steps]
            results.append({
                "case_id": case.case_id,
                "status": "passed" if outcome.status == "succeeded" else "failed",
                "steps": len(statuses),
                "reads_succeeded": sum(
                    row.status == "succeeded"
                    and getattr(step.effect, "value", None) == Effect.READ.value
                    for row, step in zip(outcome.steps, automation.steps)
                ),
                "writes_captured": statuses.count("captured"),
                "conditions_skipped": statuses.count("skipped_condition"),
                "failures": statuses.count("failed"),
                "failure_categories": sorted({
                    str(row.error_category or "unknown")
                    for row in outcome.steps if row.status == "failed"
                }),
                "failed_steps": [
                    {
                        "step_id": str(row.step_id),
                        "error_category": str(row.error_category or "unknown"),
                    }
                    for row in outcome.steps if row.status == "failed"
                ],
            })
        except Exception:  # noqa: BLE001 - never expose provider/customer data
            results.append(_boundary_failure(case.case_id, "execution"))
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "real_reads_captured_writes",
        "customer_outputs_persisted": False,
        "account_ids_persisted": False,
        "cases": len(results),
        "passed": sum(row["status"] == "passed" for row in results),
        "results": results,
    }


def write_private(path: pathlib.Path, report: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _load_dotenv(path: pathlib.Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        if raw.strip() and not raw.lstrip().startswith("#") and "=" in raw:
            key, value = raw.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--catalog", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path,
                        default=ROOT / "data/managed_vertical_acceptance_report.json")
    parser.add_argument("--allow-real-reads", action="store_true")
    parser.add_argument("--case", action="append", dest="cases")
    args = parser.parse_args()
    if not args.allow_real_reads:
        raise SystemExit("--allow-real-reads requis")
    _load_dotenv(ROOT / ".env")
    import sys
    sys.path.insert(0, str(ROOT))
    sys.path.insert(0, str(ROOT / "site"))
    from integrations.composio import ComposioProvider
    from polyglot_runtime import ModalSandboxBackend, PolyglotExecutionProvider, PolyglotRuntime
    catalog = ManagedActionCatalog.from_file(args.catalog)
    backend = ModalSandboxBackend()
    if not backend.certified():
        raise SystemExit("runtime Modal non certifié")
    report = run_acceptance(args.workspace_id, catalog, {
        "composio": ComposioProvider.from_env(catalog=catalog),
        "isolated_code": PolyglotExecutionProvider(PolyglotRuntime(backend)),
    }, case_ids=frozenset(args.cases) if args.cases else None)
    write_private(args.report, report)
    print(json.dumps({"cases": report["cases"], "passed": report["passed"]}))
    return 0 if report["passed"] == report["cases"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
