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
_REQUIRED_OPERATIONS = {
    "hubspot.search_contacts",
    "google_sheets.upsert_rows",
    "gmail.send_email",
}
_HUBSPOT_OPERATORS = {
    "EQ", "NEQ", "IN", "NOT_IN", "HAS_PROPERTY", "NOT_HAS_PROPERTY",
    "GT", "GTE", "LT", "LTE", "BETWEEN",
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
        "call_status": str(properties.get("hs_call_status") or properties.get("call_status") or "")[:160],
        "last_modified": str(properties.get("lastmodifieddate") or properties.get("updatedAt") or contact.get("updatedAt") or "")[:160],
    })

lines = ["Contacts HubSpot nouveaux ou mis à jour : " + str(len(rows))]
for row in rows[:100]:
    lines.append("- " + row["name"] + " — " + (row["call_status"] or "statut non renseigné"))
if len(rows) > 100:
    lines.append("- … " + str(len(rows) - 100) + " autre(s) contact(s)")
print(json.dumps({"rows": rows, "count": len(rows), "summary_body": "\n".join(lines)}, ensure_ascii=False))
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
        "VERTICALE CERTIFIÉE DÉTECTÉE. Retourne exactement les trois opérations "
        "hubspot.search_contacts, google_sheets.upsert_rows et gmail.send_email. "
        "Extrais seulement les valeurs explicitement données par le client. Pour "
        "HubSpot, filterGroups doit contenir le nom INTERNE de la propriété et sa "
        "valeur INTERNE, tous deux cités par le client; n'utilise jamais query. Pour "
        "Sheets, exige spreadsheetId et sheetName explicites. Pour Gmail, exige "
        "recipient_email explicite. Les champs rows et body peuvent être des valeurs "
        "vides: le serveur les reconstruira avec un programme certifié. Si une de ces "
        "valeurs manque, retourne applicable=false."
    )


def _validate_explicit_filters(value: Any, request_text: str) -> None:
    """Reject broad or model-invented HubSpot predicates."""
    if not isinstance(value, list) or not 1 <= len(value) <= 10:
        raise ManagedPlannerError("filtres HubSpot invalides")
    request = request_text.lower()
    count = 0
    for group in value:
        filters = group.get("filters") if isinstance(group, Mapping) else None
        if not isinstance(filters, list) or not 1 <= len(filters) <= 10:
            raise ManagedPlannerError("filtres HubSpot invalides")
        for item in filters:
            if not isinstance(item, Mapping):
                raise ManagedPlannerError("filtre HubSpot invalide")
            prop = str(item.get("propertyName") or "").strip()
            operator = str(item.get("operator") or "").strip().upper()
            raw_values = item.get("values") if "values" in item else item.get("value")
            values = raw_values if isinstance(raw_values, list) else [raw_values]
            clean_values = [str(raw).strip() for raw in values if str(raw or "").strip()]
            if not prop or operator not in _HUBSPOT_OPERATORS:
                raise ManagedPlannerError("filtre HubSpot invalide")
            if operator not in {"HAS_PROPERTY", "NOT_HAS_PROPERTY"} and not clean_values:
                raise ManagedPlannerError("valeur HubSpot absente")
            # These two values determine which customer records are read. They must
            # come from intake, not model memory or a guessed HubSpot schema.
            if prop.lower() not in request or any(raw.lower() not in request for raw in clean_values):
                raise ManagedPlannerError("filtre HubSpot non confirmé par le client")
            count += 1
    if count > 30:
        raise ManagedPlannerError("trop de filtres HubSpot")


def _operation_rows(payload: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    rows = payload.get("steps")
    if not isinstance(rows, list):
        raise ManagedPlannerError("valeurs de verticale absentes")
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        if not isinstance(row, Mapping):
            raise ManagedPlannerError("valeurs de verticale invalides")
        operation = str(row.get("operation") or "")
        if operation == "compute.transform":
            continue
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
        hubspot_contract = catalog.require_operation(provider, "hubspot.search_contacts")
        sheets_contract = catalog.require_operation(provider, "google_sheets.upsert_rows")
        gmail_contract = catalog.require_operation(provider, "gmail.send_email")

        hubspot_inputs = _inputs(rows["hubspot.search_contacts"])
        # A text query is not a reliable call-status predicate. Require explicit
        # HubSpot filters so a generated plan cannot silently broaden the read.
        if "filterGroups" not in hubspot_inputs or "query" in hubspot_inputs:
            raise ManagedPlannerError("filtre HubSpot structuré requis")
        _validate_explicit_filters(hubspot_inputs.get("filterGroups"), request_text)
        hubspot_inputs = hubspot_contract.validate_inputs(hubspot_inputs)

        sheet_values = _inputs(rows["google_sheets.upsert_rows"])
        spreadsheet_id = str(sheet_values.get("spreadsheetId") or "").strip()
        sheet_name = str(sheet_values.get("sheetName") or "").strip()
        if (not spreadsheet_id or spreadsheet_id not in request_text or not sheet_name
                or sheet_name.lower() not in request_text.lower()):
            raise ManagedPlannerError("feuille client explicite requise")
        sheets_inputs = {
            key: value for key, value in sheet_values.items()
            if key in {"spreadsheetId", "sheetName", "tableStart", "headers"}
        }
        sheets_inputs.update({
            "keyColumn": "contact_id",
            "rows": {"$ref": {"step": "normalize_contacts", "path": ["rows"]}},
            "strictMode": True,
        })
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
            step_id="read_called_contacts", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.READ, operation=hubspot_contract.operation,
            service=hubspot_contract.app, inputs=hubspot_inputs,
            component_key=hubspot_contract.component_key,
            component_version=hubspot_contract.component_version,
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
            step_id="upsert_tracking_sheet", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=sheets_contract.operation,
            service=sheets_contract.app, inputs=sheets_inputs,
            depends_on=("normalize_contacts",),
            condition={
                "left": {"$ref": {"step": "normalize_contacts", "path": ["count"]}},
                "op": "gt", "right": 0,
            },
            component_key=sheets_contract.component_key,
            component_version=sheets_contract.component_version,
            idempotency_key="called-contacts-sheet-v1",
        ),
        LogicalStep(
            step_id="send_summary", kind=TaskKind.INTEGRATION_ACTION,
            effect=Effect.WRITE, operation=gmail_contract.operation,
            service=gmail_contract.app, inputs=gmail_inputs,
            depends_on=("normalize_contacts", "upsert_tracking_sheet"),
            condition={
                "left": {"$ref": {"step": "normalize_contacts", "path": ["count"]}},
                "op": "gt", "right": 0,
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
