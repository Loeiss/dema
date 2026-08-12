"""Certified Gmail -> isolated code -> Sheets email-journal vertical."""
from __future__ import annotations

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
    return ("gmail.list_messages", "gmail.fetch_message", "google_sheets.upsert_rows")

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
    rows.append([
        identifier, str(message.get("messageTimestamp") or "")[:160],
        str(message.get("sender") or "")[:320], str(message.get("to") or "")[:320],
        str(message.get("subject") or "")[:500], str(preview_text or "")[:1000],
        ",".join(str(value)[:80] for value in labels[:20]) if isinstance(labels, list) else "",
    ])
print(json.dumps({"headers": headers, "sheet_rows": rows, "count": len(rows)}, ensure_ascii=False))
'''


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
        "VERTICALE JOURNAL EMAIL CERTIFIÉE. Retourne exactement trois opérations: "
        "gmail.list_messages, gmail.fetch_message et google_sheets.upsert_rows. "
        "Extrais une requête Gmail q explicitement demandée, ainsi que spreadsheetId "
        "et sheetName. Les message_id et rows seront reconstruits par le serveur; "
        "ne les invente pas. Si q ou la feuille manquent, applicable=false."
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
        if operation in {"gmail.list_messages", "gmail.fetch_message", "google_sheets.upsert_rows"}:
            if operation in result:
                raise ManagedPlannerError("opération dupliquée")
            result[operation] = row
    if set(result) != {"gmail.list_messages", "gmail.fetch_message", "google_sheets.upsert_rows"}:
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
        sheets_contract = catalog.require_operation(provider, "google_sheets.upsert_rows")
        list_values = _inputs(rows["gmail.list_messages"])
        query = str(list_values.get("q") or "").strip()
        if not query or query.lower() not in request_text.lower():
            raise ManagedPlannerError("requête Gmail explicite requise")
        list_inputs = list_contract.validate_inputs({"q": query, "max_results": 50})
        sheet_values = _inputs(rows["google_sheets.upsert_rows"])
        spreadsheet = str(sheet_values.get("spreadsheetId") or "").strip()
        sheet = str(sheet_values.get("sheetName") or "").strip()
        if (not spreadsheet or spreadsheet not in request_text or not sheet
                or sheet.lower() not in request_text.lower()):
            raise ManagedPlannerError("feuille explicite requise")
        sheets_inputs = sheets_contract.validate_inputs({
            "spreadsheetId": spreadsheet, "sheetName": sheet,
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
            inputs=fetch_contract.validate_inputs({"message_id": {"$item": True}, "format": "full"}),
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
            step_id="upsert_email_journal", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=sheets_contract.operation,
            service=sheets_contract.app, inputs=sheets_inputs,
            depends_on=("normalize_messages",),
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
