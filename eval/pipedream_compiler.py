"""Pure compiler for the reviewed HubSpot -> Sheets -> Gmail slice."""
from __future__ import annotations

import re
from typing import Any, Mapping

try:
    from .action_catalog import ActionCatalogError, action_contract
    from .automation_ir import AutomationStep, Effect, StepKind
    from .runtime_orchestrator import LogicalStep
except ImportError:  # pragma: no cover - legacy flat imports
    from action_catalog import ActionCatalogError, action_contract
    from automation_ir import AutomationStep, Effect, StepKind
    from runtime_orchestrator import LogicalStep


_STATUS_PROPERTY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,99}$")
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
_COLUMN_RE = re.compile(r"^[A-Z]{1,3}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_DYNAMIC_RE = re.compile(r"^dyp_[A-Za-z0-9_-]{1,180}$")


def _text(value: Any, name: str, *, maximum: int) -> str:
    result = str(value or "").strip()
    if not result or len(result) > maximum:
        raise ActionCatalogError(f"{name} invalide")
    return result


def _contact(value: Any) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise ActionCatalogError("contact invalide")
    contact_id = _text(value.get("id"), "contact.id", maximum=160)
    fields = {
        "id": contact_id,
        "firstname": str(value.get("firstname") or "")[:200],
        "lastname": str(value.get("lastname") or "")[:200],
        "email": str(value.get("email") or "")[:320],
        "phone": str(value.get("phone") or "")[:120],
        "status": str(value.get("status") or "")[:200],
        "updated_at": str(value.get("updated_at") or "")[:100],
    }
    return fields


class PipedreamCompiler:
    """Compile business inputs to exact, provider-locked component props."""

    provider = "pipedream"

    def compile_step(self, step: LogicalStep) -> AutomationStep:
        """Compile one logical operation without choosing or changing an account."""
        if not isinstance(step, LogicalStep):
            raise TypeError("step logique requis")
        contract = action_contract(step.operation)
        if step.effect is not contract.effect:
            raise ActionCatalogError("effet logique different du contrat")
        if step.service and re.sub(r"[^a-z0-9]", "", step.service.lower()) \
                != re.sub(r"[^a-z0-9]", "", contract.app.lower()):
            raise ActionCatalogError("service logique different du contrat")
        if step.component_key != contract.component_key \
                or step.component_version != contract.component_version:
            raise ActionCatalogError("composant logique non certifie")

        inputs = self._compile_inputs(contract.operation, step.inputs)
        return AutomationStep(
            step_id=step.step_id,
            kind=StepKind.INTEGRATION_ACTION,
            effect=contract.effect,
            provider=self.provider,
            inputs=contract.validate_provider_inputs(inputs),
            depends_on=step.depends_on,
            component_key=contract.component_key,
            component_version=contract.component_version,
            account_ref=step.account_ref,
        )

    @staticmethod
    def _compile_inputs(operation: str, values: Mapping[str, Any]) -> dict[str, Any]:
        if operation == "hubspot.search_called_contacts":
            status_property = _text(values.get("status_property"), "status_property", maximum=100)
            if not _STATUS_PROPERTY_RE.fullmatch(status_property):
                raise ActionCatalogError("status_property invalide")
            dynamic = _text(values.get("dynamic_props_id"), "dynamic_props_id", maximum=200)
            if not _DYNAMIC_RE.fullmatch(dynamic):
                raise ActionCatalogError("dynamic_props_id invalide")
            offset = values.get("offset", 0)
            if not isinstance(offset, int) or isinstance(offset, bool) or not 0 <= offset <= 100_000:
                raise ActionCatalogError("offset invalide")
            return {
                "objectType": "contact",
                "exactMatch": True,
                "createIfNotFound": False,
                "offset": offset,
                "searchProperty": status_property,
                "searchValue": _text(values.get("status_value"), "status_value", maximum=200),
                "additionalProperties": [
                    "firstname", "lastname", "email", "phone", "hs_lastmodifieddate",
                ],
                "_dynamic_props_id": dynamic,
            }

        if operation == "google_sheets.upsert_called_contact":
            sheet_id = _text(values.get("sheet_id"), "sheet_id", maximum=200)
            if not _SHEET_ID_RE.fullmatch(sheet_id):
                raise ActionCatalogError("sheet_id invalide")
            worksheet_id = values.get("worksheet_id")
            if not isinstance(worksheet_id, int) or isinstance(worksheet_id, bool) \
                    or not 0 <= worksheet_id <= 2_147_483_647:
                raise ActionCatalogError("worksheet_id invalide")
            column = str(values.get("key_column") or "A").strip().upper()
            if not _COLUMN_RE.fullmatch(column):
                raise ActionCatalogError("key_column invalide")
            contact = _contact(values.get("contact"))
            row = [contact[key] for key in (
                "id", "firstname", "lastname", "email", "phone", "status", "updated_at",
            )]
            updates = {chr(65 + index): item for index, item in enumerate(row)}
            return {
                "sheetId": sheet_id,
                "worksheetId": worksheet_id,
                "insert": row,
                "column": column,
                "value": contact["id"],
                "updates": updates,
            }

        if operation == "gmail.send_called_contacts_summary":
            recipient = _text(values.get("recipient"), "recipient", maximum=320)
            if not _EMAIL_RE.fullmatch(recipient):
                raise ActionCatalogError("recipient invalide")
            subject = _text(values.get("subject"), "subject", maximum=300)
            body = _text(values.get("body"), "body", maximum=100_000)
            payload = {
                "to": [recipient],
                "subject": subject,
                "body": body,
                "bodyType": "plaintext",
            }
            from_name = str(values.get("from_name") or "").strip()
            if from_name:
                payload["fromName"] = from_name[:120]
            return payload

        raise ActionCatalogError("operation non compilee")
