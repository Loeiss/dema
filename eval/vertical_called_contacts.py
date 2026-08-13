"""Certified HubSpot -> isolated code -> Sheets -> Gmail vertical.

The planning model supplies only customer-owned values already present in the
request.  This module discards its graph shape and rebuilds the exact reviewed
DAG, so dataflow, write ordering and idempotency never depend on generated
code.  Provider actions and accounts are still injected later by the managed
catalog/compiler boundary.
"""
from __future__ import annotations

import re
from typing import Any, Mapping

try:
    from .automation_ir import AutomationTrigger, Effect, TriggerKind
    from .managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from .managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from .runtime_orchestrator import LogicalAutomation, LogicalStep
    from .runtime_selector import TaskKind
except ImportError:  # pragma: no cover - legacy flat imports
    from automation_ir import AutomationTrigger, Effect, TriggerKind
    from managed_action_catalog import ManagedActionCatalog, ManagedCatalogError
    from managed_planner import ManagedLogicalPlan, ManagedPlannerError
    from runtime_orchestrator import LogicalAutomation, LogicalStep
    from runtime_selector import TaskKind


VERTICAL_ID = "called_contacts_hubspot_sheets_gmail.v1"
_EMAIL_RE = re.compile(r"(?i)\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b")
_SHEET_LABEL_RE = re.compile(
    r"(?i)(?:feuille(?:\s+de\s+test)?|classeur|spreadsheet(?:Id)?)\s+"
    r"(?:Google\s+Sheets?\s+)?[\"«]?([^,;\n\"»]+?)[\"»]?"
    r"(?=\s*,\s*onglet|\s+onglet|[.;\n]|$)"
)
_SHEET_TAB_RE = re.compile(r"(?i)\bonglet\s+[\"«]?([^,;.\n\"»]+)")
_REQUIRED_OPERATIONS = {
    "hubspot.search_calls",
    "hubspot.read_call_contact_associations",
    "hubspot.read_contacts_batch",
    "google_sheets.upsert_rows",
    "gmail.send_email",
}


def called_contacts_required_operations() -> tuple[str, ...]:
    """Return the exact reviewed external capabilities of this vertical."""
    return (
        "hubspot.search_calls", "hubspot.read_call_contact_associations",
        "hubspot.read_contacts_batch", "google_drive.find_files",
        "google_sheets.upsert_rows",
        "gmail.send_email",
    )


def called_contacts_mini_software_spec(text: str) -> dict[str, Any] | None:
    """Return the server-owned dashboard for the certified contacts workflow."""
    if not detects_called_contacts_vertical(text):
        return None
    return {
        "name": "Suivi des contacts appelés HubSpot",
        "tables": [{
            "table_id": "contacts", "label": "Contacts appelés",
            "source_step": "normalize_contacts", "source_path": ["rows"],
            "primary_key": "contact_id",
            "columns": [
                {"key": "contact_id", "label": "ID contact", "type": "string"},
                {"key": "name", "label": "Nom", "type": "string"},
                {"key": "email", "label": "E-mail", "type": "string"},
                {"key": "phone", "label": "Téléphone", "type": "string"},
                {"key": "call_status", "label": "Statut d'appel", "type": "string"},
                {"key": "last_modified", "label": "Dernière modification", "type": "datetime"},
            ],
        }],
        "views": [
            {"view_id": "contact_count", "label": "Contacts suivis", "type": "metric",
             "table_id": "contacts", "fields": ["contact_id"], "aggregation": "count"},
            {"view_id": "contact_table", "label": "Contacts appelés", "type": "table",
             "table_id": "contacts",
             "fields": ["name", "email", "phone", "call_status", "last_modified"]},
        ],
    }


# Pure adapter-owned transformation. It accepts the bounded range of shapes
# returned by Composio without storing or logging the raw provider response.
NORMALIZE_CONTACTS_SOURCE = r'''import json, sys

payload = json.load(sys.stdin)
root = payload.get("hubspot")

def contacts(value, depth=0):
    if depth > 4:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("results", "items", "contacts"):
        candidate = value.get(key)
        if isinstance(candidate, list):
            return candidate
    for key in ("data", "response", "result"):
        candidate = contacts(value.get(key), depth + 1)
        if candidate:
            return candidate
    return []

rows = []
for contact in contacts(root)[:500]:
    if not isinstance(contact, dict):
        continue
    properties = contact.get("properties")
    if not isinstance(properties, dict):
        properties = contact
    contact_id = str(contact.get("id") or properties.get("id") or "").strip()
    if not contact_id:
        continue
    first = str(properties.get("firstname") or "").strip()
    last = str(properties.get("lastname") or "").strip()
    name = (first + " " + last).strip() or str(properties.get("name") or contact_id)
    rows.append({
        "contact_id": contact_id,
        "name": name[:240],
        "email": str(properties.get("email") or "")[:320],
        "phone": str(properties.get("phone") or "")[:120],
        # Every contact reaching this step is associated with a call whose
        # server-owned HubSpot filter is hs_call_status=COMPLETED.
        "call_status": "COMPLETED",
        "last_modified": str(properties.get("lastmodifieddate") or properties.get("updatedAt") or contact.get("updatedAt") or "")[:160],
    })

lines = ["Contacts HubSpot nouveaux ou mis à jour : " + str(len(rows))]
for row in rows[:100]:
    lines.append("- " + row["name"] + " — " + (row["call_status"] or "statut non renseigné"))
if len(rows) > 100:
    lines.append("- … " + str(len(rows) - 100) + " autre(s) contact(s)")
headers = ["contact_id", "name", "email", "phone", "call_status", "last_modified"]
sheet_rows = [[row.get(key) for key in headers] for row in rows]
print(json.dumps({
    "rows": rows, "headers": headers, "sheet_rows": sheet_rows,
    "count": len(rows), "summary_body": "\n".join(lines)
}, ensure_ascii=False))
'''


EXTRACT_CALL_IDS_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)

def results(value, depth=0):
    if depth > 5 or not isinstance(value, dict):
        return []
    if isinstance(value.get("results"), list):
        return value["results"]
    for key in ("data", "response", "result"):
        found = results(value.get(key), depth + 1)
        if found:
            return found
    return []

ids = []
seen = set()
for row in results(payload.get("calls"))[:500]:
    identifier = str(row.get("id") or "").strip() if isinstance(row, dict) else ""
    if identifier and identifier not in seen:
        seen.add(identifier)
        ids.append({"id": identifier})
print(json.dumps({"association_inputs": ids, "count": len(ids)}, ensure_ascii=False))
'''


EXTRACT_CONTACT_IDS_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)

def batches(value, depth=0):
    if depth > 6:
        return []
    if isinstance(value, dict):
        if isinstance(value.get("results"), list):
            rows = value["results"]
            if any(isinstance(row, dict) and "to" in row for row in rows):
                return rows
        for key in ("data", "response", "result"):
            found = batches(value.get(key), depth + 1)
            if found:
                return found
    return []

ids = []
seen = set()
for batch in batches(payload.get("associations")):
    targets = batch.get("to") if isinstance(batch, dict) else []
    if not isinstance(targets, list):
        continue
    for target in targets:
        # HubSpot v4 association batches currently expose ``toObjectId``;
        # older/provider-normalised responses may expose ``id``.
        identifier = str(
            target.get("toObjectId") or target.get("id") or ""
        ).strip() if isinstance(target, dict) else ""
        if identifier and identifier not in seen:
            seen.add(identifier)
            ids.append({"id": identifier})
            if len(ids) >= 500:
                break
print(json.dumps({"contact_inputs": ids, "count": len(ids)}, ensure_ascii=False))
'''


def detects_called_contacts_vertical(text: str) -> bool:
    """Recognise only the explicit three-application called-contact family."""
    normalized = str(text or "").lower()
    return (
        "hubspot" in normalized
        and ("google sheets" in normalized or "google sheet" in normalized)
        and ("gmail" in normalized or "email" in normalized or "e-mail" in normalized)
        and any(token in normalized for token in ("appelé", "appele", "appel", "called"))
    )


def called_contacts_planner_instruction() -> str:
    """Return the narrow value-extraction contract for this reviewed vertical."""
    return (
        "VERTICALE CERTIFIÉE DÉTECTÉE. Retourne exactement les cinq opérations "
        "hubspot.search_calls, hubspot.read_call_contact_associations, "
        "hubspot.read_contacts_batch, google_sheets.upsert_rows et gmail.send_email. "
        "Pour les trois lectures HubSpot, mets inputs={} : le serveur possède leur "
        "configuration certifiée. Extrais seulement les valeurs explicitement données "
        "par le client. Pour "
        "Sheets, exige seulement le nom humain de la feuille et l'onglet : le serveur "
        "résoudra l'identifiant Google Drive. Pour Gmail, exige "
        "recipient_email explicite. Les champs rows et body peuvent être des valeurs "
        "vides: le serveur les reconstruira avec un programme certifié. Si une de ces "
        "valeurs Sheets ou Gmail manque, retourne applicable=false."
    )


RESOLVE_TRACKING_SPREADSHEET_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)
label = str(payload.get("label") or "").strip().casefold()

def rows(value, depth=0):
    if depth > 7:
        return []
    if isinstance(value, list):
        return value
    if not isinstance(value, dict):
        return []
    for key in ("files", "items", "results"):
        if isinstance(value.get(key), list):
            return value[key]
    for key in ("data", "response", "result"):
        found = rows(value.get(key), depth + 1)
        if found:
            return found
    return []

selected = ""
for row in rows(payload.get("files"))[:100]:
    if not isinstance(row, dict):
        continue
    name = str(row.get("name") or row.get("title") or "").strip()
    if name.casefold() == label:
        selected = str(row.get("id") or row.get("file_id") or "").strip()
        break
print(json.dumps({"spreadsheet_id": selected, "found": bool(selected)}))
'''


READY_TO_DELIVER_SOURCE = r'''import json, sys
payload = json.load(sys.stdin)
print(json.dumps({
    "ready": bool(payload.get("spreadsheet_found"))
             and int(payload.get("contact_count") or 0) > 0
}))
'''


def _operation_rows(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    rows = payload.get("steps")
    if not isinstance(rows, list):
        raise ManagedPlannerError("valeurs de verticale absentes")
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ManagedPlannerError("valeurs de verticale invalides")
        operation = str(row.get("operation") or "")
        if operation not in _REQUIRED_OPERATIONS or operation in indexed:
            raise ManagedPlannerError("opération hors verticale certifiée")
        indexed[operation] = row
    if set(indexed) != _REQUIRED_OPERATIONS:
        raise ManagedPlannerError("verticale incomplète")
    return indexed


def _inputs(row: Mapping[str, Any]) -> dict[str, Any]:
    value = row.get("inputs")
    if not isinstance(value, Mapping):
        raise ManagedPlannerError("valeurs métier invalides")
    return dict(value)


def build_called_contacts_plan(
    payload: Mapping[str, Any], catalog: ManagedActionCatalog, provider: str, *,
    build_id: str, request_text: str, python_runtime_version: str,
) -> ManagedLogicalPlan:
    """Rebuild the exact certified DAG from planner-extracted business values."""
    if not detects_called_contacts_vertical(request_text):
        raise ManagedPlannerError("verticale non demandée")
    rows = _operation_rows(payload)
    try:
        calls_contract = catalog.require_operation(provider, "hubspot.search_calls")
        associations_contract = catalog.require_operation(
            provider, "hubspot.read_call_contact_associations",
        )
        contacts_contract = catalog.require_operation(provider, "hubspot.read_contacts_batch")
        drive_contract = catalog.require_operation(provider, "google_drive.find_files")
        sheets_contract = catalog.require_operation(provider, "google_sheets.upsert_rows")
        gmail_contract = catalog.require_operation(provider, "gmail.send_email")

        # HubSpot call status belongs to CRM ``calls``, not contact properties.
        # This mapping is reviewed server code and never comes from the model.
        calls_inputs = calls_contract.validate_inputs({
            "objectType": "calls", "limit": 100,
            "filterGroups": [{"filters": [{
                "propertyName": "hs_call_status", "operator": "EQ",
                "value": "COMPLETED",
            }]}],
            "properties": [
                "hs_call_status", "hs_timestamp", "hs_call_title",
                "hs_call_body", "hs_call_disposition",
            ],
            "sorts": [{"propertyName": "hs_timestamp", "direction": "DESCENDING"}],
        })

        sheet_match = _SHEET_LABEL_RE.search(request_text)
        tab_match = _SHEET_TAB_RE.search(request_text)
        sheet_label = sheet_match.group(1).strip() if sheet_match else ""
        sheet_name = tab_match.group(1).strip() if tab_match else ""
        if not sheet_label or not sheet_name:
            raise ManagedPlannerError("feuille client explicite requise")
        sheets_inputs = {
            "spreadsheetId": {
                "$ref": {"step": "resolve_tracking_spreadsheet", "path": ["spreadsheet_id"]},
            },
            "sheetName": sheet_name,
            "keyColumn": "contact_id",
            "headers": [
                "contact_id", "name", "email", "phone", "call_status", "last_modified",
            ],
            "rows": {"$ref": {"step": "normalize_contacts", "path": ["sheet_rows"]}},
            "strictMode": True,
        }
        sheets_inputs = sheets_contract.validate_inputs(sheets_inputs)

        gmail_values = _inputs(rows["gmail.send_email"])
        recipient = str(gmail_values.get("recipient_email") or "").strip().lower()
        allowed_recipients = {value.lower() for value in _EMAIL_RE.findall(request_text)}
        if recipient not in allowed_recipients:
            raise ManagedPlannerError("destinataire explicite requis")
        gmail_inputs = {
            "recipient_email": recipient,
            "subject": str(gmail_values.get("subject") or "Suivi des contacts HubSpot")[:240],
            "body": {"$ref": {"step": "normalize_contacts", "path": ["summary_body"]}},
            "is_html": False,
        }
        gmail_inputs = gmail_contract.validate_inputs(gmail_inputs)
    except ManagedCatalogError as exc:
        raise ManagedPlannerError("contrat de verticale indisponible") from exc

    steps = (
        LogicalStep(
            step_id="read_completed_calls", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, operation=calls_contract.operation,
            service=calls_contract.app, inputs=calls_inputs,
            component_key=calls_contract.component_key,
            component_version=calls_contract.component_version,
        ),
        LogicalStep(
            step_id="extract_call_ids", kind=TaskKind.CODE,
            effect=Effect.READ, operation="compute.transform",
            runtime="python", runtime_version=python_runtime_version,
            source=EXTRACT_CALL_IDS_SOURCE,
            inputs={"calls": {"$ref": {"step": "read_completed_calls", "path": []}}},
            depends_on=("read_completed_calls",),
        ),
        LogicalStep(
            step_id="read_call_contacts", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, operation=associations_contract.operation,
            service=associations_contract.app,
            inputs=associations_contract.validate_inputs({
                "fromObjectType": "calls", "toObjectType": "contacts",
                "inputs": {"$ref": {"step": "extract_call_ids", "path": ["association_inputs"]}},
            }),
            depends_on=("extract_call_ids",),
            condition={
                "left": {"$ref": {"step": "extract_call_ids", "path": ["count"]}},
                "op": "gt", "right": 0,
            },
            component_key=associations_contract.component_key,
            component_version=associations_contract.component_version,
        ),
        LogicalStep(
            step_id="extract_contact_ids", kind=TaskKind.CODE,
            effect=Effect.READ, operation="compute.transform",
            runtime="python", runtime_version=python_runtime_version,
            source=EXTRACT_CONTACT_IDS_SOURCE,
            inputs={"associations": {"$ref": {"step": "read_call_contacts", "path": []}}},
            depends_on=("read_call_contacts",),
        ),
        LogicalStep(
            step_id="read_called_contacts", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, operation=contacts_contract.operation,
            service=contacts_contract.app,
            inputs=contacts_contract.validate_inputs({
                "objectType": "contacts", "archived": False,
                "inputs": {"$ref": {"step": "extract_contact_ids", "path": ["contact_inputs"]}},
                "properties": ["firstname", "lastname", "email", "phone", "lastmodifieddate"],
                "propertiesWithHistory": [],
            }),
            depends_on=("extract_contact_ids",),
            condition={
                "left": {"$ref": {"step": "extract_contact_ids", "path": ["count"]}},
                "op": "gt", "right": 0,
            },
            component_key=contacts_contract.component_key,
            component_version=contacts_contract.component_version,
        ),
        LogicalStep(
            step_id="normalize_contacts", kind=TaskKind.CODE,
            effect=Effect.READ, operation="compute.transform",
            runtime="python", runtime_version=python_runtime_version,
            source=NORMALIZE_CONTACTS_SOURCE,
            inputs={"hubspot": {"$ref": {"step": "read_called_contacts", "path": []}}},
            depends_on=("read_called_contacts",),
        ),
        LogicalStep(
            step_id="find_tracking_spreadsheet", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, operation=drive_contract.operation,
            service=drive_contract.app,
            inputs=drive_contract.validate_inputs({
                "q": (
                    "mimeType='application/vnd.google-apps.spreadsheet' and "
                    f"name='{sheet_label.replace(chr(39), chr(92) + chr(39))}' and trashed=false"
                ),
                "pageSize": 20,
            }),
            component_key=drive_contract.component_key,
            component_version=drive_contract.component_version,
        ),
        LogicalStep(
            step_id="resolve_tracking_spreadsheet", kind=TaskKind.CODE,
            effect=Effect.READ, operation="compute.transform",
            runtime="python", runtime_version=python_runtime_version,
            source=RESOLVE_TRACKING_SPREADSHEET_SOURCE,
            inputs={
                "label": sheet_label,
                "files": {"$ref": {"step": "find_tracking_spreadsheet", "path": []}},
            },
            depends_on=("find_tracking_spreadsheet",),
        ),
        LogicalStep(
            step_id="ready_to_deliver", kind=TaskKind.CODE,
            effect=Effect.READ, operation="compute.transform",
            runtime="python", runtime_version=python_runtime_version,
            source=READY_TO_DELIVER_SOURCE,
            inputs={
                "spreadsheet_found": {
                    "$ref": {"step": "resolve_tracking_spreadsheet", "path": ["found"]},
                },
                "contact_count": {
                    "$ref": {"step": "normalize_contacts", "path": ["count"]},
                },
            },
            depends_on=("normalize_contacts", "resolve_tracking_spreadsheet"),
        ),
        LogicalStep(
            step_id="upsert_tracking_sheet", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=sheets_contract.operation,
            service=sheets_contract.app, inputs=sheets_inputs,
            depends_on=("normalize_contacts", "resolve_tracking_spreadsheet", "ready_to_deliver"),
            condition={
                "left": {"$ref": {"step": "ready_to_deliver", "path": ["ready"]}},
                "op": "eq", "right": True,
            },
            component_key=sheets_contract.component_key,
            component_version=sheets_contract.component_version,
            idempotency_key="called-contacts-sheet-v1",
        ),
        LogicalStep(
            step_id="send_summary", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=gmail_contract.operation,
            service=gmail_contract.app, inputs=gmail_inputs,
            depends_on=("normalize_contacts", "upsert_tracking_sheet", "ready_to_deliver"),
            condition={
                "left": {"$ref": {"step": "ready_to_deliver", "path": ["ready"]}},
                "op": "eq", "right": True,
            },
            component_key=gmail_contract.component_key,
            component_version=gmail_contract.component_version,
            idempotency_key="called-contacts-summary-v1",
        ),
    )
    logical = LogicalAutomation(build_id=build_id, steps=steps)
    return ManagedLogicalPlan(
        name="Suivi des contacts appelés HubSpot",
        logical=logical,
        trigger=AutomationTrigger(
            TriggerKind.SCHEDULE, {"interval_seconds": 1800, "timezone": "Europe/Paris"},
        ),
    )
