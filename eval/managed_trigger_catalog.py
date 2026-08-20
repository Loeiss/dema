"""Reviewed event-trigger contracts for the direct Fluxo runtime.

Provider discovery is never authority.  Only the exact trigger slugs and dated
versions below may be instantiated; every configuration field is validated
before a connected account is sent to Composio.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any, Mapping


class ManagedTriggerError(ValueError):
    """Raised when a trigger is not part of Fluxo's reviewed event surface."""


@dataclass(frozen=True)
class ManagedTriggerContract:
    operation: str
    app: str
    provider_slug: str
    provider_version: str
    allowed_config: frozenset[str]
    required_config: frozenset[str] = frozenset()
    provider: str = "composio"

    def validate_config(self, config: Mapping[str, Any]) -> dict[str, Any]:
        if not isinstance(config, Mapping):
            raise ManagedTriggerError("configuration trigger invalide")
        unknown = set(config) - self.allowed_config
        missing = self.required_config - set(config)
        if unknown or missing:
            raise ManagedTriggerError("configuration trigger hors contrat")
        try:
            detached = json.loads(json.dumps(dict(config), allow_nan=False))
        except (TypeError, ValueError) as exc:
            raise ManagedTriggerError("configuration trigger non JSON") from exc
        interval = detached.get("interval")
        if interval is not None and (
            not isinstance(interval, (int, float)) or isinstance(interval, bool)
            or not 1 <= interval <= 1_440
        ):
            raise ManagedTriggerError("intervalle trigger invalide")
        return detached


_CONTRACTS = (
    ManagedTriggerContract(
        "fluxo.public_webhook", "fluxo", "FLUXO_PUBLIC_WEBHOOK", "1.0.0",
        frozenset(), provider="fluxo",
    ),
    ManagedTriggerContract(
        "gmail.new_message", "gmail", "GMAIL_NEW_GMAIL_MESSAGE", "20260721_00",
        frozenset({"interval", "labelIds", "query", "userId"}),
    ),
    ManagedTriggerContract(
        "slack.channel_message", "slack", "SLACK_CHANNEL_MESSAGE_RECEIVED",
        "20260721_00",
        frozenset({"channel_id", "channel_type", "is_bot_message", "is_thread_reply"}),
    ),
    ManagedTriggerContract(
        "slack.direct_message", "slack", "SLACK_DIRECT_MESSAGE_RECEIVED",
        "20260721_00", frozenset(),
    ),
    ManagedTriggerContract(
        "slack.reaction_added", "slack", "SLACK_MESSAGE_REACTION_ADDED",
        "20260721_00", frozenset({"channel_id", "emoji_name"}),
    ),
    ManagedTriggerContract(
        "notion.page_created", "notion", "NOTION_PAGE_CREATED", "20260730_00",
        frozenset({"data_source_id", "parent_page_id"}),
    ),
    ManagedTriggerContract(
        "notion.page_updated", "notion", "NOTION_PAGE_CONTENT_UPDATED", "20260730_00",
        frozenset({"data_source_id", "page_id", "parent_page_id"}),
    ),
    ManagedTriggerContract(
        "google_sheets.new_rows", "google_sheets", "GOOGLESHEETS_NEW_ROWS_TRIGGER",
        "20260812_00", frozenset({"interval", "sheet_name", "spreadsheet_id", "start_row"}),
        frozenset({"spreadsheet_id"}),
    ),
    ManagedTriggerContract(
        "google_sheets.row_changed", "google_sheets",
        "GOOGLESHEETS_SPREADSHEET_ROW_CHANGED_TRIGGER", "20260812_00",
        frozenset({"case_sensitive", "interval", "normalize_whitespace", "query", "range", "spreadsheet_id"}),
        frozenset({"spreadsheet_id", "query"}),
    ),
    ManagedTriggerContract(
        "stripe.payment_failed", "stripe", "STRIPE_PAYMENT_FAILED_TRIGGER",
        "20260817_00", frozenset(),
    ),
    ManagedTriggerContract(
        "stripe.invoice_payment_succeeded", "stripe",
        "STRIPE_INVOICE_PAYMENT_SUCCEEDED_TRIGGER", "20260817_00",
        frozenset(),
    ),
)


class ManagedTriggerCatalog:
    """Immutable operation lookup for provider event subscriptions."""

    def __init__(self) -> None:
        self._by_operation = {item.operation: item for item in _CONTRACTS}
        self._by_slug = {item.provider_slug: item for item in _CONTRACTS}

    def contracts(self) -> tuple[ManagedTriggerContract, ...]:
        return tuple(sorted(self._by_operation.values(), key=lambda item: item.operation))

    def require_operation(self, operation: str) -> ManagedTriggerContract:
        try:
            return self._by_operation[str(operation)]
        except KeyError as exc:
            raise ManagedTriggerError("trigger non certifié") from exc

    def require_slug(self, slug: str) -> ManagedTriggerContract:
        try:
            return self._by_slug[str(slug).upper()]
        except KeyError as exc:
            raise ManagedTriggerError("trigger non certifié") from exc
