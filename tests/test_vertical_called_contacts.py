from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

from cryptography.fernet import Fernet

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from automation_store import AutomationStore  # noqa: E402
from eval.managed_action_catalog import ManagedActionCatalog  # noqa: E402
from eval.managed_compiler import ManagedCompileContext, ManagedProviderCompiler  # noqa: E402
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor  # noqa: E402
from eval.intake import ensure_resource_questions  # noqa: E402
from eval.vertical_called_contacts import (NORMALIZE_CONTACTS_SOURCE,  # noqa: E402
                                            build_called_contacts_plan,
                                            detects_called_contacts_vertical)
from managed_runtime import ManagedRuntimeWorker, StoreIdempotencyLedger  # noqa: E402


REQUEST = (
    "Toutes les 30 minutes, dans HubSpot cherche les contacts appelés avec la "
    "propriété interne hs_call_status et la valeur interne COMPLETED. Mets-les "
    "dans Google Sheets spreadsheetId sheet123, onglet Suivi, puis envoie le "
    "résumé Gmail à pilot@example.test."
)
PAYLOAD = {
    "applicable": True,
    "name": "valeurs extraites",
    "steps": [
        {"operation": "hubspot.search_contacts", "inputs": {
            "limit": 100,
            "properties": ["firstname", "lastname", "email", "phone",
                           "hs_call_status", "lastmodifieddate"],
            "filterGroups": [{"filters": [{
                "propertyName": "hs_call_status", "operator": "EQ",
                "value": "COMPLETED",
            }]}],
        }},
        {"operation": "google_sheets.upsert_rows", "inputs": {
            "spreadsheetId": "sheet123", "sheetName": "Suivi",
        }},
        {"operation": "gmail.send_email", "inputs": {
            "recipient_email": "pilot@example.test", "subject": "Suivi HubSpot",
        }},
    ],
}


def _catalog(tmp_path: pathlib.Path) -> ManagedActionCatalog:
    target = tmp_path / "managed-actions.json"
    shutil.copyfile(ROOT / "config" / "managed-actions.composio.pilot.json.example", target)
    target.chmod(0o600)
    return ManagedActionCatalog.from_file(target)


def _plan(tmp_path: pathlib.Path, *, build_id: str = "build-vertical"):
    return build_called_contacts_plan(
        PAYLOAD, _catalog(tmp_path), "composio", build_id=build_id,
        request_text=REQUEST, python_runtime_version="3.12.8",
    )


def _compile(tmp_path: pathlib.Path, workspace: str):
    planned = _plan(tmp_path, build_id=f"build-{workspace}")
    compiler = ManagedProviderCompiler(_catalog(tmp_path), ManagedCompileContext(
        "composio", {
            "hubspot": f"{workspace}-hubspot",
            "google_sheets": f"{workspace}-sheets",
            "gmail": f"{workspace}-gmail",
        },
    ))
    return compiler.compile(planned.logical, trigger=planned.trigger,
                            metadata={"recipe": "called_contacts_v1"})


class VerticalProvider:
    def __init__(self, owners: dict[str, str], *, fail_gmail: bool = False):
        self.owners = owners
        self.fail_gmail = fail_gmail
        self.calls: list[tuple[str, str, str, dict]] = []

    def effect_for_action(self, key, version):
        return "read" if key == "hubspot.search_contacts" else "write"

    def action_is_idempotent(self, key, version):
        return key == "google_sheets.upsert_rows"

    def action_delivery_semantics(self, key, version):
        return ({"google_sheets.upsert_rows": "idempotent",
                 "gmail.send_email": "at_most_once"}.get(key))

    def execute_action(self, workspace, key, version, account, inputs):
        assert self.owners[account] == workspace
        self.calls.append((workspace, key, account, dict(inputs)))
        if key == "hubspot.search_contacts":
            return {"data": {"results": [{
                "id": f"contact-{workspace}",
                "properties": {
                    "firstname": "Ada", "lastname": workspace,
                    "email": f"{workspace}@example.test",
                    "hs_call_status": "COMPLETED",
                },
            }]}}
        if key == "gmail.send_email" and self.fail_gmail:
            raise RuntimeError("simulated post-send uncertainty")
        return {"ok": True}


class CertifiedCodeProvider:
    def effect_for_code(self, runtime, version):
        return "read" if (runtime, version) == ("python", "3.12.8") else None

    def execute_code(self, workspace, runtime, version, source, inputs):
        assert source == NORMALIZE_CONTACTS_SOURCE.strip()
        result = subprocess.run(
            [sys.executable, "-I", "-c", source],
            input=json.dumps(dict(inputs)), text=True, capture_output=True,
            timeout=5, env={"PATH": os.environ.get("PATH", "")}, check=True,
        )
        return json.loads(result.stdout)


def _providers(provider: VerticalProvider):
    return {"composio": provider, "isolated_code": CertifiedCodeProvider()}


def _store(tmp_path: pathlib.Path, clock=lambda: 1_000) -> AutomationStore:
    return AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=clock)


def test_recipe_rebuilds_exact_certified_dataflow(tmp_path):
    assert detects_called_contacts_vertical(REQUEST)
    plan = _plan(tmp_path)
    assert plan.trigger.config == {"interval_seconds": 1800, "timezone": "Europe/Paris"}
    assert [step.step_id for step in plan.logical.steps] == [
        "read_called_contacts", "normalize_contacts", "upsert_tracking_sheet", "send_summary",
    ]
    assert plan.logical.steps[1].source == NORMALIZE_CONTACTS_SOURCE.strip()
    assert plan.logical.steps[2].inputs["rows"]["$ref"]["step"] == "normalize_contacts"
    assert plan.logical.steps[3].depends_on[-1] == "upsert_tracking_sheet"


def test_intake_collects_the_three_uninventable_customer_values():
    questions = ensure_resource_questions(REQUEST, [])
    text = " ".join(row["q"].lower() for row in questions)
    assert "nom interne" in text and "valeur interne" in text
    assert "spreadsheetid" in text and "nom exact de l’onglet" in text
    assert "adresse e-mail exacte" in text
    assert len(questions) == 3


def test_recipe_rejects_model_invented_business_values(tmp_path):
    bad = json.loads(json.dumps(PAYLOAD))
    bad["steps"][0]["inputs"]["filterGroups"][0]["filters"][0]["value"] = "GUESSED"
    for payload, request in (
        (bad, REQUEST),
        (PAYLOAD, REQUEST.replace("sheet123", "un identifiant inconnu")),
        (PAYLOAD, REQUEST.replace("pilot@example.test", "une adresse inconnue")),
    ):
        try:
            build_called_contacts_plan(
                payload, _catalog(tmp_path), "composio", build_id="build-reject",
                request_text=request, python_runtime_version="3.12.8",
            )
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("une valeur métier inventée a été acceptée")


def test_sandbox_reads_real_data_and_captures_both_writes(tmp_path):
    automation = _compile(tmp_path, "workspace-a")
    owners = {step.account_ref: "workspace-a" for step in automation.steps if step.account_ref}
    provider = VerticalProvider(owners)
    result = ManagedGraphExecutor(
        _providers(provider), workspace_id="workspace-a", automation_id="auto-a",
        mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert result.status == "succeeded"
    assert [row.status for row in result.steps] == ["succeeded", "succeeded", "captured", "captured"]
    assert [call[1] for call in provider.calls] == ["hubspot.search_contacts"]


def test_two_tenants_and_repeated_run_never_cross_or_duplicate_writes(tmp_path):
    automations = {workspace: _compile(tmp_path, workspace)
                   for workspace in ("workspace-a", "workspace-b")}
    owners = {
        step.account_ref: workspace
        for workspace, automation in automations.items()
        for step in automation.steps if step.account_ref
    }
    provider = VerticalProvider(owners)
    store = _store(tmp_path)
    ledger = StoreIdempotencyLedger(store)
    for workspace, automation in automations.items():
        graph = store.create_graph(workspace, "Verticale", automation, activate=False)
        for _ in range(2):
            outcome = ManagedGraphExecutor(
                _providers(provider), workspace_id=workspace,
                automation_id=graph["id"], mode=ExecutionMode.PRODUCTION,
                ledger=ledger,
            ).execute(automation)
            assert outcome.status == "succeeded"
    writes = [call for call in provider.calls if call[1] != "hubspot.search_contacts"]
    assert [(call[0], call[1]) for call in writes] == [
        ("workspace-a", "google_sheets.upsert_rows"),
        ("workspace-a", "gmail.send_email"),
        ("workspace-b", "google_sheets.upsert_rows"),
        ("workspace-b", "gmail.send_email"),
    ]
    assert all(provider.owners[call[2]] == call[0] for call in provider.calls)


def test_worker_restart_does_not_repeat_ambiguous_email(tmp_path):
    automation = _compile(tmp_path, "workspace-a")
    owners = {step.account_ref: "workspace-a" for step in automation.steps if step.account_ref}
    provider = VerticalProvider(owners, fail_gmail=True)
    store = _store(tmp_path)
    store.create_graph("workspace-a", "Verticale", automation, activate=True)
    assert ManagedRuntimeWorker(store, _providers(provider)).run_once() is True
    # The same logical slot is finished as failed and advanced; a restarted worker
    # cannot reacquire it immediately, while the outbox preserves the unknown send.
    assert ManagedRuntimeWorker(store, _providers(provider)).run_once() is False
    gmail = [call for call in provider.calls if call[1] == "gmail.send_email"]
    assert len(gmail) == 1
