"""Certified Gmail -> isolated code -> Sheets email-journal vertical."""
from __future__ import annotations

import re
from typing import Any, Mapping

try:
    from .automation_ir import AutomationTrigger, Effect, TriggerKind
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from .managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from .runtime_orchestrator import LogicalAutomation, LogicalStep
    from .runtime_selector import TaskKind
except ImportError:  # pragma: no cover
    from automation_ir import AutomationTrigger, Effect, TriggerKind
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from runtime_orchestrator import LogicalAutomation, LogicalStep
    from runtime_selector import TaskKind


VERTICAL_ID = "gmail_journal_sheets.v1"


def email_journal_required_operations() -> tuple[str, ...]:
    """Return the exact reviewed external capabilities of this vertical."""
    return (
        "gmail.list_messages", "gmail.fetch_message",
        "google_drive.find_files", "google_sheets.upsert_rows",
    )


_SHEET_LABEL = re.compile(
    r"(?i)(?:spreadsheetId|feuille|classeur)(?:\s+de\s+test)?(?:\s+Google\s+Sheets?)?\s+"
    r"(.+?)(?=\s*,|\s+onglet\s+|\s+et\s+|[.;]|$)"
)
_TAB_LABEL = re.compile(r"(?i)onglet\s+(.+?)(?=\s+et\s+|[.,;]|$)")


def _label(pattern: re.Pattern[str], text: str) -> str:
    match = pattern.search(str(text or ""))
    return match.group(1).strip(" \t\n\r'\"")[:80] if match else ""


RESOLVE_SPREADSHEET_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)
value = payload.get("files")
for _ in range(7):
    if isinstance(value, list):
        break
    if not isinstance(value, dict):
        value = []
        break
    for key in ("files", "items", "results", "data", "response", "result"):
        if key in value:
            value = value[key]
            break
    else:
        value = []
        break
spreadsheet_id = ""
for row in value if isinstance(value, list) else []:
    if isinstance(row, dict):
        spreadsheet_id = str(row.get("id") or row.get("file_id") or "")
        if spreadsheet_id:
            break
print(json.dumps({"spreadsheet_id": spreadsheet_id, "found": bool(spreadsheet_id)}, ensure_ascii=False))
'''

EXTRACT_MESSAGE_IDS_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)
root = payload.get("listing")
if not isinstance(root, dict):
    root = {}
messages = root.get("messages")
if not isinstance(messages, list):
    messages = []
ids = []
seen = set()
for row in messages[:100]:
    identifier = str(row.get("id") or row.get("messageId") or "").strip() if isinstance(row, dict) else ""
    if identifier and identifier not in seen:
        seen.add(identifier)
        ids.append(identifier)
print(json.dumps({"ids": ids, "count": len(ids)}, ensure_ascii=False))
'''

NORMALIZE_MESSAGES_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)
messages = payload.get("messages")
if not isinstance(messages, list):
    messages = []
headers = ["message_id", "timestamp", "sender", "recipient", "subject", "preview", "labels"]
rows = []
for message in messages[:100]:
    if not isinstance(message, dict):
        continue
    identifier = str(message.get("messageId") or message.get("id") or "").strip()
    if not identifier:
        continue
    preview = message.get("preview")
    preview_text = preview.get("body") if isinstance(preview, dict) else preview
    labels = message.get("labelIds")
    rows.append({
        "message_id": identifier,
        "timestamp": str(message.get("messageTimestamp") or "")[:160],
        "sender": str(message.get("sender") or "")[:320],
        "recipient": str(message.get("to") or "")[:320],
        "subject": str(message.get("subject") or "")[:500],
        "preview": str(preview_text or "")[:1000],
        "labels": ",".join(str(value)[:80] for value in labels[:20]) if isinstance(labels, list) else "",
    })
sheet_rows = [[row.get(key) for key in headers] for row in rows]
print(json.dumps({"headers": headers, "rows": rows, "sheet_rows": sheet_rows,
                  "count": len(rows)}, ensure_ascii=False))
'''


def email_journal_mini_software_spec(text: str) -> dict[str, Any] | None:
    """Return the server-owned dashboard for the certified email journal."""
    if not detects_email_journal_vertical(text):
        return None
    return {
        "name": "Journal des e-mails Gmail",
        "tables": [{
            "table_id": "emails", "label": "E-mails journalisés",
            "source_step": "normalize_messages", "source_path": ["rows"],
            "primary_key": "message_id",
            "columns": [
                {"key": "message_id", "label": "ID message", "type": "string"},
                {"key": "timestamp", "label": "Date", "type": "datetime"},
                {"key": "sender", "label": "Expéditeur", "type": "string"},
                {"key": "recipient", "label": "Destinataire", "type": "string"},
                {"key": "subject", "label": "Objet", "type": "string"},
                {"key": "preview", "label": "Aperçu", "type": "string"},
                {"key": "labels", "label": "Libellés", "type": "string"},
            ],
        }],
        "views": [
            {"view_id": "email_count", "label": "E-mails suivis", "type": "metric",
             "table_id": "emails", "fields": ["message_id"], "aggregation": "count"},
            {"view_id": "email_table", "label": "Journal", "type": "table",
             "table_id": "emails",
             "fields": ["timestamp", "sender", "recipient", "subject", "labels"]},
        ],
    }


def detects_email_journal_vertical(text: str) -> bool:
    normalized = str(text or "").lower()
    return (
        "gmail" in normalized
        and ("google sheets" in normalized or "google sheet" in normalized)
        and any(word in normalized for word in ("journal", "archiv", "consigne", "enregistre"))
        and any(word in normalized for word in ("email", "e-mail", "mail", "message"))
    )


def email_journal_planner_instruction() -> str:
    return (
        "VERTICALE JOURNAL EMAIL CERTIFIÉE. Retourne gmail.list_messages avec la "
        "requête demandée. Fluxo résout lui-même le classeur Google Sheets par son "
        "nom puis reconstruit message_id et rows; n'invente aucun identifiant fournisseur."
    )


def _rows(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    values = payload.get("steps")
    if not isinstance(values, list):
        raise ManagedPlannerError("valeurs de verticale absentes")
    result = {}
    for row in values:
        if not isinstance(row, Mapping):
            raise ManagedPlannerError("valeurs de verticale invalides")
        operation = str(row.get("operation") or "")
        if operation in {
            "gmail.list_messages", "gmail.fetch_message", "google_sheets.upsert_rows",
        }:
            if operation in result:
                raise ManagedPlannerError("opération dupliquée")
            result[operation] = row
    if "gmail.list_messages" not in result:
        raise ManagedPlannerError("verticale email incomplète")
    return result


def _inputs(row: Mapping[str, Any]) -> dict[str, Any]:
    value = row.get("inputs")
    if not isinstance(value, Mapping):
        raise ManagedPlannerError("valeurs métier invalides")
    return dict(value)


def build_email_journal_plan(
    payload: Mapping[str, Any], catalog: ManagedActionCatalog, provider: str, *,
    build_id: str, request_text: str, python_runtime_version: str,
) -> ManagedLogicalPlan:
    """Rebuild a fixed five-step journal DAG from explicit customer values."""
    if not detects_email_journal_vertical(request_text):
        raise ManagedPlannerError("verticale non demandée")
    rows = _rows(payload)
    try:
        list_contract = catalog.require_operation(provider, "gmail.list_messages")
        fetch_contract = catalog.require_operation(provider, "gmail.fetch_message")
        drive_contract = catalog.require_operation(provider, "google_drive.find_files")
        sheets_contract = catalog.require_operation(provider, "google_sheets.upsert_rows")
        list_values = _inputs(rows["gmail.list_messages"])
        query = str(list_values.get("q") or "").strip()
        if not query or query.lower() not in request_text.lower():
            raise ManagedPlannerError("requête Gmail explicite requise")
        list_inputs = list_contract.validate_inputs({"q": query, "max_results": 50})
        spreadsheet = _label(_SHEET_LABEL, request_text)
        sheet = _label(_TAB_LABEL, request_text)
        if not spreadsheet or not sheet:
            raise ManagedPlannerError("feuille explicite requise")
        sheets_inputs = sheets_contract.validate_inputs({
            "spreadsheetId": {"$ref": {"step": "resolve_spreadsheet", "path": ["spreadsheet_id"]}},
            "sheetName": sheet,
            "headers": ["message_id", "timestamp", "sender", "recipient", "subject", "preview", "labels"],
            "keyColumn": "message_id", "strictMode": True,
            "rows": {"$ref": {"step": "normalize_messages", "path": ["sheet_rows"]}},
        })
    except ManagedCatalogError as exc:
        raise ManagedPlannerError("contrat email indisponible") from exc
    steps = (
        LogicalStep(
            step_id="list_messages", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
            operation=list_contract.operation, service=list_contract.app, inputs=list_inputs,
            component_key=list_contract.component_key,
            component_version=list_contract.component_version,
        ),
        LogicalStep(
            step_id="extract_message_ids", kind=TaskKind.CODE, effect=Effect.READ,
            operation="compute.transform", runtime="python", runtime_version=python_runtime_version,
            source=EXTRACT_MESSAGE_IDS_SOURCE,
            inputs={"listing": {"$ref": {"step": "list_messages", "path": []}}},
            depends_on=("list_messages",),
        ),
        LogicalStep(
            step_id="fetch_messages", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
            operation=fetch_contract.operation, service=fetch_contract.app,
            # Metadata is sufficient for the journal and keeps provider payloads
            # below the isolated-runtime input ceiling; full email bodies are
            # neither required nor forwarded to compute.
            inputs=fetch_contract.validate_inputs({"message_id": {"$item": True}, "format": "metadata"}),
            depends_on=("extract_message_ids",),
            condition={"left": {"$ref": {"step": "extract_message_ids", "path": ["count"]}},
                       "op": "gt", "right": 0},
            foreach={"items": {"$ref": {"step": "extract_message_ids", "path": ["ids"]}},
                     "max_items": 100},
            component_key=fetch_contract.component_key,
            component_version=fetch_contract.component_version,
        ),
        LogicalStep(
            step_id="normalize_messages", kind=TaskKind.CODE, effect=Effect.READ,
            operation="compute.transform", runtime="python", runtime_version=python_runtime_version,
            source=NORMALIZE_MESSAGES_SOURCE,
            inputs={"messages": {"$ref": {"step": "fetch_messages", "path": []}}},
            depends_on=("fetch_messages",),
        ),
        LogicalStep(
            step_id="find_spreadsheet", kind=TaskKind.INTEGRATION_ACTION, effect=Effect.READ,
            operation=drive_contract.operation, service=drive_contract.app,
            inputs=drive_contract.validate_inputs({
                "q": f"name = '{spreadsheet}' and mimeType = 'application/vnd.google-apps.spreadsheet' and trashed = false",
                "pageSize": 10,
            }), component_key=drive_contract.component_key,
            component_version=drive_contract.component_version,
        ),
        LogicalStep(
            step_id="resolve_spreadsheet", kind=TaskKind.CODE, effect=Effect.READ,
            operation="compute.transform", runtime="python", runtime_version=python_runtime_version,
            source=RESOLVE_SPREADSHEET_SOURCE,
            inputs={"files": {"$ref": {"step": "find_spreadsheet", "path": []}}},
            depends_on=("find_spreadsheet",),
        ),
        LogicalStep(
            step_id="upsert_email_journal", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=sheets_contract.operation,
            service=sheets_contract.app, inputs=sheets_inputs,
            depends_on=("normalize_messages", "resolve_spreadsheet"),
            condition={"left": {"$ref": {"step": "normalize_messages", "path": ["count"]}},
                       "op": "gt", "right": 0},
            component_key=sheets_contract.component_key,
            component_version=sheets_contract.component_version,
            idempotency_key="gmail-journal-sheet-v1",
        ),
    )
    return ManagedLogicalPlan(
        name="Journal Gmail vers Sheets",
        logical=LogicalAutomation(build_id=build_id, steps=steps),
        trigger=AutomationTrigger(TriggerKind.SCHEDULE, {
            "interval_seconds": 900, "timezone": "Europe/Paris",
        }),
    )
