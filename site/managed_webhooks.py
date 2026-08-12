"""Authenticated ingestion for managed provider events.

Only Composio V3 envelopes are accepted.  The raw body is authenticated before
JSON parsing, timestamps are bounded to prevent replay, and no provider payload
or signature is ever included in an exception.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from typing import Any, Mapping


class ManagedWebhookError(ValueError):
    """Secret-free webhook rejection."""


def verify_composio_event(
    raw_body: bytes,
    headers: Mapping[str, str],
    secret: str,
    *,
    now: int | None = None,
    tolerance_seconds: int = 300,
) -> dict[str, Any]:
    """Verify and normalize one signed Composio V3 trigger message."""
    if not isinstance(raw_body, bytes) or not raw_body or len(raw_body) > 1_000_000:
        raise ManagedWebhookError("webhook_body_invalid")
    signing_secret = str(secret or "")
    if len(signing_secret) < 16:
        raise ManagedWebhookError("webhook_not_configured")
    normalized = {str(key).lower(): str(value) for key, value in headers.items()}
    webhook_id = normalized.get("webhook-id", "")
    timestamp_text = normalized.get("webhook-timestamp", "")
    signature = normalized.get("webhook-signature", "")
    if not webhook_id or len(webhook_id) > 240 or not timestamp_text or not signature:
        raise ManagedWebhookError("webhook_signature_missing")
    try:
        timestamp = int(timestamp_text)
    except ValueError as exc:
        raise ManagedWebhookError("webhook_timestamp_invalid") from exc
    current = int(time.time()) if now is None else int(now)
    if abs(current - timestamp) > int(tolerance_seconds):
        raise ManagedWebhookError("webhook_expired")
    signed = webhook_id.encode() + b"." + timestamp_text.encode() + b"." + raw_body
    expected = base64.b64encode(
        hmac.new(signing_secret.encode(), signed, hashlib.sha256).digest()
    ).decode()
    received = signature.split(",", 1)[1] if "," in signature else signature
    if not hmac.compare_digest(expected, received.strip()):
        raise ManagedWebhookError("webhook_signature_invalid")
    try:
        payload = json.loads(raw_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManagedWebhookError("webhook_json_invalid") from exc
    if not isinstance(payload, Mapping) or payload.get("type") != "composio.trigger.message":
        raise ManagedWebhookError("webhook_event_unsupported")
    metadata = payload.get("metadata")
    data = payload.get("data")
    if not isinstance(metadata, Mapping) or not isinstance(data, Mapping):
        raise ManagedWebhookError("webhook_envelope_invalid")
    message_id = str(payload.get("id") or "")
    trigger_id = str(metadata.get("trigger_id") or "")
    trigger_slug = str(metadata.get("trigger_slug") or "").upper()
    if not message_id or len(message_id) > 240 or not trigger_id.startswith("ti_") \
            or len(trigger_id) > 240 or not trigger_slug or len(trigger_slug) > 160:
        raise ManagedWebhookError("webhook_envelope_invalid")
    # Detach through JSON so callers never retain provider-owned mutable objects.
    detached = json.loads(json.dumps(dict(data), ensure_ascii=False, allow_nan=False))
    return {
        "message_id": message_id,
        "trigger_id": trigger_id,
        "trigger_slug": trigger_slug,
        "data": detached,
    }
