from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from eval.managed_action_catalog import ManagedActionCatalog  # noqa: E402
from eval.managed_compiler import ManagedCompileContext, ManagedProviderCompiler  # noqa: E402
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor  # noqa: E402
from eval.fluxo_primitives import execute_instant_primitive  # noqa: E402
from eval.vertical_email_journal import (EXTRACT_MESSAGE_IDS_SOURCE,  # noqa: E402
                                         RESOLVE_SPREADSHEET_SOURCE,
                                         build_email_journal_plan,
                                         detects_email_journal_vertical,
                                         email_journal_mini_software_spec)
from eval.mini_software import MiniSoftwareSpec, compile_mini_software  # noqa: E402


REQUEST = (
    "Toutes les 15 minutes, journalise dans Google Sheets spreadsheetId sheet123, "
    "onglet Emails, les emails Gmail correspondant à la requête is:unread label:inbox."
)
PAYLOAD = {"steps": [
    {"operation": "gmail.list_messages", "inputs": {"q": "is:unread label:inbox"}},
    {"operation": "gmail.fetch_message", "inputs": {"message_id": "placeholder"}},
    {"operation": "google_sheets.upsert_rows", "inputs": {
        "spreadsheetId": "sheet123", "sheetName": "Emails",
    }},
]}


def _catalog(tmp_path):
    target = tmp_path / "catalog.json"
    shutil.copyfile(ROOT / "config" / "managed-actions.composio.pilot.json.example", target)
    target.chmod(0o600)
    return ManagedActionCatalog.from_file(target)


def _automation(tmp_path):
    catalog = _catalog(tmp_path)
    plan = build_email_journal_plan(
        PAYLOAD, catalog, "composio", build_id="email-journal",
        request_text=REQUEST, python_runtime_version="1.0.0",
    )
    return plan, ManagedProviderCompiler(
        catalog, ManagedCompileContext("composio", {
            "gmail": "gmail-owned", "google_sheets": "sheets-owned",
            "googledrive": "drive-owned",
        }),
    ).compile(plan.logical, trigger=plan.trigger)


class Provider:
    def __init__(self, empty=False): self.empty, self.calls = empty, []
    def effect_for_action(self, key, version):
        return "write" if key == "google_sheets.upsert_rows" else "read"
    def action_is_idempotent(self, key, version): return key == "google_sheets.upsert_rows"
    def action_delivery_semantics(self, key, version):
        return "idempotent" if key == "google_sheets.upsert_rows" else None
    def execute_action(self, workspace, key, version, account, inputs):
        self.calls.append((key, account, dict(inputs)))
        if key == "gmail.list_messages":
            return {"messages": [] if self.empty else [{"id": "m1"}, {"id": "m2"}]}
        if key == "gmail.fetch_message":
            identifier = inputs["message_id"]
            return {"messageId": identifier, "messageTimestamp": "2026-08-12T12:00:00Z",
                    "sender": "sender@example.test", "to": "pilot@example.test",
                    "subject": "Lead", "preview": {"body": "Bonjour"},
                    "labelIds": ["INBOX"]}
        if key == "google_drive.find_files":
            return {"files": [{"id": "sheet123", "name": "sheet123"}]}
        return {"ok": True}


class Code:
    def effect_for_code(self, runtime, version): return "read"
    def execute_code(self, workspace, runtime, version, source, inputs):
        assert source in {
            EXTRACT_MESSAGE_IDS_SOURCE.strip(), RESOLVE_SPREADSHEET_SOURCE.strip(),
        }
        result = subprocess.run(
            [sys.executable, "-I", "-c", source], input=json.dumps(dict(inputs)),
            text=True, capture_output=True, timeout=5,
            env={"PATH": os.environ.get("PATH", "")}, check=True,
        )
        return json.loads(result.stdout)


def test_recipe_is_a_fixed_seven_step_foreach_graph(tmp_path):
    assert detects_email_journal_vertical(REQUEST)
    plan, automation = _automation(tmp_path)
    assert plan.trigger.config["interval_seconds"] == 900
    assert [step.step_id for step in automation.steps] == [
        "list_messages", "extract_message_ids", "fetch_messages",
        "normalize_messages", "find_spreadsheet", "resolve_spreadsheet",
        "upsert_email_journal",
    ]
    assert automation.steps[2].foreach["max_items"] == 100
    assert automation.steps[2].inputs["format"] == "metadata"
    assert automation.steps[3].kind.value == "control"
    assert automation.steps[3].operation == "data.gmail_journal_rows"
    assert automation.steps[6].inputs["rows"]["$ref"]["path"] == ("sheet_rows",)
    assert automation.steps[6].inputs["spreadsheetId"]["$ref"]["step"] == "resolve_spreadsheet"


def test_sandbox_reads_each_message_and_captures_sheet_write(tmp_path):
    _, automation = _automation(tmp_path)
    provider = Provider()
    result = ManagedGraphExecutor(
        {"composio": provider, "isolated_code": Code()}, workspace_id="workspace-a",
        automation_id="journal", mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert result.status == "succeeded"
    assert [row.status for row in result.steps] == [
        "succeeded", "succeeded", "succeeded", "succeeded", "succeeded",
        "succeeded", "captured",
    ]
    assert [call[0] for call in provider.calls] == [
        "gmail.list_messages", "google_drive.find_files",
        "gmail.fetch_message", "gmail.fetch_message",
    ]
    normalized = execute_instant_primitive(
        "data.gmail_journal_rows", {"messages": [Provider().execute_action(
            "workspace-a", "gmail.fetch_message", "1", "gmail-owned",
            {"message_id": "m1"},
        )]},
    )
    assert normalized["rows"][0]["message_id"] == "m1"
    assert normalized["sheet_rows"][0][0] == "m1"


def test_email_journal_dashboard_binds_to_normalized_read_output(tmp_path):
    _, automation = _automation(tmp_path)
    spec = MiniSoftwareSpec.from_dict(email_journal_mini_software_spec(REQUEST))
    compiled = compile_mini_software(spec, automation)
    assert compiled["tables"][0]["source_step"] == "normalize_messages"
    assert compiled["tables"][0]["source_path"] == ["rows"]


def test_empty_mailbox_is_success_without_write(tmp_path):
    _, automation = _automation(tmp_path)
    provider = Provider(empty=True)
    result = ManagedGraphExecutor(
        {"composio": provider, "isolated_code": Code()}, workspace_id="workspace-a",
        automation_id="journal", mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert result.status == "succeeded"
    assert result.steps[-1].status == "skipped_condition"
    assert [call[0] for call in provider.calls] == [
        "gmail.list_messages", "google_drive.find_files",
    ]


def test_rejects_sheet_name_or_tab_absent_from_request(tmp_path):
    catalog = _catalog(tmp_path)
    for request in (
        "Toutes les 15 minutes, journalise dans Google Sheets les emails Gmail correspondant à is:unread.",
        "Toutes les 15 minutes, journalise dans la feuille Google Sheets test-sheet les emails Gmail correspondant à is:unread.",
    ):
        try:
            build_email_journal_plan(
                PAYLOAD, catalog, "composio", build_id="bad",
                request_text=request, python_runtime_version="1.0.0",
            )
        except ValueError:
            pass
        else:  # pragma: no cover
            raise AssertionError("valeur inventée acceptée")
