"""Durable first Pipedream automation: HubSpot -> Sheets -> Gmail.

This is a bounded vertical slice, not a generic workflow runtime.  Reads may
run in sandbox; writes require the provider's independent production gate.
No provider token, action output, contact identifier, email body or connected
account reference is persisted in plaintext.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import threading
import time
from typing import Any, Mapping

try:
    from eval.action_catalog import action_contract
    from eval.automation_ir import Effect
    from eval.pipedream_compiler import PipedreamCompiler
    from eval.runtime_orchestrator import LogicalStep
    from eval.runtime_selector import TaskKind
except ImportError:  # pragma: no cover - server adds eval to sys.path
    from action_catalog import action_contract
    from automation_ir import Effect
    from pipedream_compiler import PipedreamCompiler
    from runtime_orchestrator import LogicalStep
    from runtime_selector import TaskKind

try:
    from .automation_store import AutomationStore, AutomationStoreError
    from .integrations.pipedream import PipedreamAPIError, PipedreamProvider
except ImportError:  # pragma: no cover - legacy flat imports
    from automation_store import AutomationStore, AutomationStoreError
    from integrations.pipedream import PipedreamAPIError, PipedreamProvider


_PROPERTY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,99}$")
_SHEET_ID_RE = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
_EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
_ACCOUNT_RE = re.compile(r"^apn_[A-Za-z0-9_-]{1,180}$")


class ManagedRuntimeError(RuntimeError):
    """Secret-free, classifiable error raised by the managed runtime."""

    def __init__(self, category: str):
        self.category = str(category or "runtime_error")[:80]
        super().__init__(self.category)


def _bounded_text(value: Any, name: str, maximum: int) -> str:
    result = str(value or "").strip()
    if not result or len(result) > maximum:
        raise ManagedRuntimeError(f"invalid_{name}")
    return result


@dataclass(frozen=True)
class CalledContactsConfig:
    """Validated encrypted configuration for the first managed automation."""

    status_property: str
    status_value: str
    sheet_id: str
    worksheet_id: int
    recipient: str
    key_column: str = "A"
    hubspot_account_ref: str | None = None
    google_sheets_account_ref: str | None = None
    gmail_account_ref: str | None = None
    max_pages: int = 3

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "CalledContactsConfig":
        """Validate the only supported business configuration shape."""
        if not isinstance(value, Mapping):
            raise ManagedRuntimeError("invalid_config")
        allowed = {
            "status_property", "status_value", "sheet_id", "worksheet_id",
            "recipient", "key_column", "hubspot_account_ref",
            "google_sheets_account_ref", "gmail_account_ref", "max_pages",
        }
        if set(value) - allowed:
            raise ManagedRuntimeError("unknown_config_field")
        status_property = _bounded_text(value.get("status_property"), "status_property", 100)
        if not _PROPERTY_RE.fullmatch(status_property):
            raise ManagedRuntimeError("invalid_status_property")
        sheet_id = _bounded_text(value.get("sheet_id"), "sheet_id", 200)
        if not _SHEET_ID_RE.fullmatch(sheet_id):
            raise ManagedRuntimeError("invalid_sheet_id")
        worksheet_id = value.get("worksheet_id")
        if not isinstance(worksheet_id, int) or isinstance(worksheet_id, bool) \
                or not 0 <= worksheet_id <= 2_147_483_647:
            raise ManagedRuntimeError("invalid_worksheet_id")
        recipient = _bounded_text(value.get("recipient"), "recipient", 320)
        if not _EMAIL_RE.fullmatch(recipient):
            raise ManagedRuntimeError("invalid_recipient")
        key_column = str(value.get("key_column") or "A").strip().upper()
        if not re.fullmatch(r"[A-Z]{1,3}", key_column):
            raise ManagedRuntimeError("invalid_key_column")
        max_pages = value.get("max_pages", 3)
        if not isinstance(max_pages, int) or isinstance(max_pages, bool) or not 1 <= max_pages <= 5:
            raise ManagedRuntimeError("invalid_max_pages")

        references: dict[str, str | None] = {}
        for name in (
            "hubspot_account_ref", "google_sheets_account_ref", "gmail_account_ref",
        ):
            raw = value.get(name)
            if raw is None or raw == "":
                references[name] = None
            elif not _ACCOUNT_RE.fullmatch(str(raw)):
                raise ManagedRuntimeError("invalid_account_ref")
            else:
                references[name] = str(raw)
        return cls(
            status_property=status_property,
            status_value=_bounded_text(value.get("status_value"), "status_value", 200),
            sheet_id=sheet_id,
            worksheet_id=worksheet_id,
            recipient=recipient,
            key_column=key_column,
            max_pages=max_pages,
            **references,
        )

    def to_encrypted_mapping(self) -> dict[str, Any]:
        """Return the private config persisted only through AutomationStore."""
        return {
            "status_property": self.status_property,
            "status_value": self.status_value,
            "sheet_id": self.sheet_id,
            "worksheet_id": self.worksheet_id,
            "recipient": self.recipient,
            "key_column": self.key_column,
            "hubspot_account_ref": self.hubspot_account_ref,
            "google_sheets_account_ref": self.google_sheets_account_ref,
            "gmail_account_ref": self.gmail_account_ref,
            "max_pages": self.max_pages,
        }


@dataclass(frozen=True)
class ManagedRunResult:
    """PII-free run telemetry returned to the worker and public store."""

    status: str
    error_category: str | None
    contacts_read: int
    rows_upserted: int
    emails_sent: int


class CalledContactsRunner:
    """Execute one leased vertical-slice run with exact action contracts."""

    def __init__(
        self,
        provider: PipedreamProvider,
        store: AutomationStore,
        *,
        execution_mode: str = "sandbox",
    ) -> None:
        if execution_mode not in {"sandbox", "production"}:
            raise ValueError("execution_mode invalide")
        self.provider = provider
        self.store = store
        self.execution_mode = execution_mode
        self.compiler = PipedreamCompiler()

    @staticmethod
    def _logical_step(
        step_id: str,
        operation: str,
        inputs: Mapping[str, Any],
        account_ref: str | None,
    ) -> LogicalStep:
        contract = action_contract(operation)
        return LogicalStep(
            step_id=step_id,
            kind=TaskKind.INTEGRATION_ACTION,
            effect=contract.effect,
            operation=operation,
            service=contract.app,
            inputs=inputs,
            account_ref=account_ref,
            component_key=contract.component_key,
            component_version=contract.component_version,
        )

    def _execute(
        self,
        workspace_id: str,
        operation: str,
        step_id: str,
        inputs: Mapping[str, Any],
        account_ref: str | None,
    ) -> dict[str, Any]:
        contract = action_contract(operation)
        compiled = self.compiler.compile_step(
            self._logical_step(step_id, operation, inputs, account_ref),
        )
        self.store.reserve_provider_action(workspace_id)
        return self.provider.execute_certified_action(
            workspace_id,
            str(compiled.component_key),
            str(compiled.component_version),
            compiled.account_ref,
            compiled.inputs,
            effect=contract.effect.value,
            execution_mode=self.execution_mode,
            expected_app=contract.app,
            expected_destructive=contract.destructive_hint,
        )

    def _contacts(
        self, workspace_id: str, config: CalledContactsConfig,
    ) -> list[dict[str, str]]:
        contract = action_contract("hubspot.search_called_contacts")
        account = self.provider.resolve_account(
            workspace_id, contract.app, config.hubspot_account_ref,
        )
        dynamic = self.provider.reload_action_props(
            workspace_id,
            contract.component_key,
            contract.component_version,
            str(account["id"]),
            {"objectType": "contact", "createIfNotFound": False},
            expected_app=contract.app,
        )
        offset = 0
        result: list[dict[str, str]] = []
        seen_offsets: set[int] = set()
        for page_number in range(config.max_pages):
            if offset in seen_offsets:
                raise ManagedRuntimeError("invalid_paging")
            seen_offsets.add(offset)
            response = self._execute(
                workspace_id,
                contract.operation,
                f"hubspot_read_{page_number}",
                {
                    "status_property": config.status_property,
                    "status_value": config.status_value,
                    "dynamic_props_id": dynamic["dynamic_props_id"],
                    "offset": offset,
                },
                str(account["id"]),
            )
            returned = response.get("ret") if isinstance(response, Mapping) else None
            if not isinstance(returned, Mapping):
                raise ManagedRuntimeError("invalid_hubspot_output")
            contacts = returned.get("results")
            if not isinstance(contacts, list) or len(contacts) > 200:
                raise ManagedRuntimeError("invalid_hubspot_output")
            for raw in contacts:
                if not isinstance(raw, Mapping):
                    raise ManagedRuntimeError("invalid_hubspot_contact")
                properties = raw.get("properties")
                if not isinstance(properties, Mapping):
                    properties = {}
                contact_id = _bounded_text(raw.get("id"), "contact_id", 160)
                result.append({
                    "id": contact_id,
                    "firstname": str(properties.get("firstname") or "")[:200],
                    "lastname": str(properties.get("lastname") or "")[:200],
                    "email": str(properties.get("email") or "")[:320],
                    "phone": str(properties.get("phone") or "")[:120],
                    "status": str(properties.get(config.status_property) or config.status_value)[:200],
                    "updated_at": str(
                        properties.get("hs_lastmodifieddate")
                        or raw.get("updatedAt") or raw.get("createdAt") or ""
                    )[:100],
                })
            paging = returned.get("paging")
            next_value = paging.get("next") if isinstance(paging, Mapping) else None
            after = next_value.get("after") if isinstance(next_value, Mapping) else None
            if after is None:
                break
            try:
                offset = int(str(after))
            except ValueError as exc:
                raise ManagedRuntimeError("invalid_paging") from exc
            if not 0 <= offset <= 100_000:
                raise ManagedRuntimeError("invalid_paging")
        return result

    @staticmethod
    def _source_version(contact: Mapping[str, str]) -> str:
        updated = str(contact.get("updated_at") or "")
        if updated:
            return updated
        canonical = json.dumps(dict(contact), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    @staticmethod
    def _summary(changed: list[dict[str, str]]) -> tuple[str, str]:
        subject = f"Fluxo · {len(changed)} prospect(s) HubSpot synchronisé(s)"
        lines = ["Synchronisation Fluxo terminée.", ""]
        for contact in changed:
            name = " ".join(filter(None, (
                contact.get("firstname", ""), contact.get("lastname", ""),
            ))) or "Prospect sans nom"
            lines.append(f"- {name} — statut : {contact.get('status') or 'Appelé'}")
        lines.extend(("", f"Total ajouté ou mis à jour : {len(changed)}"))
        return subject, "\n".join(lines)

    def run(self, claim: Mapping[str, Any]) -> ManagedRunResult:
        """Run one store lease and settle it with PII-free counters only."""
        workspace_id = str(claim.get("workspace_id") or "")
        automation_id = str(claim.get("automation_id") or "")
        run_id = str(claim.get("run_id") or "")
        config = CalledContactsConfig.from_mapping(claim.get("config") or {})
        contacts_read = rows_upserted = emails_sent = 0
        try:
            contacts = self._contacts(workspace_id, config)
            contacts_read = len(contacts)
            changed: list[dict[str, str]] = []
            sheets_account: str | None = None
            if contacts and self.execution_mode == "production":
                resolved = self.provider.resolve_account(
                    workspace_id, "google_sheets", config.google_sheets_account_ref,
                )
                sheets_account = str(resolved["id"])
            for index, contact in enumerate(contacts):
                version = self._source_version(contact)
                if self.store.contact_is_current(automation_id, contact["id"], version):
                    continue
                if self.execution_mode == "production":
                    self.store.assert_active(workspace_id, automation_id)
                    self._execute(
                        workspace_id,
                        "google_sheets.upsert_called_contact",
                        f"sheets_upsert_{index}",
                        {
                            "sheet_id": config.sheet_id,
                            "worksheet_id": config.worksheet_id,
                            "key_column": config.key_column,
                            "contact": contact,
                        },
                        sheets_account,
                    )
                    self.store.mark_contact_processed(automation_id, contact["id"], version)
                    rows_upserted += 1
                changed.append(contact)

            if changed and self.execution_mode == "production":
                self.store.assert_active(workspace_id, automation_id)
                business_key = "|".join(sorted(
                    f"{contact['id']}:{self._source_version(contact)}" for contact in changed
                ))
                outbox = self.store.prepare_outbox(automation_id, business_key)
                if outbox is not None:
                    subject, body = self._summary(changed)
                    gmail_account = self.provider.resolve_account(
                        workspace_id, "gmail", config.gmail_account_ref,
                    )
                    try:
                        self._execute(
                            workspace_id,
                            "gmail.send_called_contacts_summary",
                            "gmail_summary",
                            {"recipient": config.recipient, "subject": subject, "body": body},
                            str(gmail_account["id"]),
                        )
                    except Exception:
                        self.store.settle_outbox(automation_id, outbox, sent=False)
                        raise
                    else:
                        self.store.settle_outbox(automation_id, outbox, sent=True)
                        emails_sent = 1

            self.store.finish_run(
                workspace_id, automation_id, run_id, state="succeeded",
                contacts_read=contacts_read, rows_upserted=rows_upserted,
                emails_sent=emails_sent,
            )
            return ManagedRunResult(
                "succeeded", None, contacts_read, rows_upserted, emails_sent,
            )
        except Exception as exc:  # noqa: BLE001 - converted to a closed category
            category = (
                exc.category if isinstance(exc, (ManagedRuntimeError, PipedreamAPIError))
                else str(exc)[:80] if isinstance(exc, AutomationStoreError)
                else "runtime_error"
            )
            try:
                self.store.finish_run(
                    workspace_id, automation_id, run_id, state="failed",
                    error_category=category, contacts_read=contacts_read,
                    rows_upserted=rows_upserted, emails_sent=emails_sent,
                )
            except Exception:  # noqa: BLE001 - preserve the original category
                pass
            return ManagedRunResult(
                "failed", category, contacts_read, rows_upserted, emails_sent,
            )


class PipedreamRuntimeWorker:
    """Single-process durable scheduler; disabled unless explicitly started."""

    def __init__(
        self,
        store: AutomationStore,
        runner: CalledContactsRunner,
        *,
        poll_seconds: float = 2.0,
    ) -> None:
        if not 0.1 <= float(poll_seconds) <= 60:
            raise ValueError("poll_seconds invalide")
        self.store = store
        self.runner = runner
        self.poll_seconds = float(poll_seconds)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Start exactly one daemon scheduler for this server process."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="fluxo-pipedream-worker", daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        """Stop polling and wait briefly for the active claim to finish."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=max(0.0, timeout))

    def _loop(self) -> None:
        while not self._stop.is_set():
            claim = self.store.claim_due()
            if claim is None:
                self._stop.wait(self.poll_seconds)
                continue
            self.runner.run(claim)
