from __future__ import annotations

import base64
import hashlib
import hmac
import json
import pathlib
import sys
import threading
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from managed_webhooks import ManagedWebhookError, verify_composio_event  # noqa: E402
import server  # noqa: E402


def _signed(*, secret: str = "a-secure-test-secret", now: int = 1_000):
    payload = {
        "id": "msg_abc", "type": "composio.trigger.message",
        "metadata": {
            "trigger_slug": "GMAIL_NEW_GMAIL_MESSAGE",
            "trigger_id": "ti_owned", "connected_account_id": "ca_private",
            "user_id": "opaque-user",
        },
        "data": {"message_id": "mail-42", "subject": "private customer data"},
        "timestamp": "2026-08-12T00:00:00Z",
    }
    raw = json.dumps(payload, separators=(",", ":")).encode()
    webhook_id = "wh_1"
    timestamp = str(now)
    expected = base64.b64encode(hmac.new(
        secret.encode(), webhook_id.encode() + b"." + timestamp.encode() + b"." + raw,
        hashlib.sha256,
    ).digest()).decode()
    return raw, {
        "webhook-id": webhook_id, "webhook-timestamp": timestamp,
        "webhook-signature": "v1," + expected,
    }


def test_signed_composio_event_is_normalized_without_account_metadata():
    raw, headers = _signed()
    event = verify_composio_event(raw, headers, "a-secure-test-secret", now=1_000)
    assert event == {
        "message_id": "msg_abc", "trigger_id": "ti_owned",
        "trigger_slug": "GMAIL_NEW_GMAIL_MESSAGE",
        "data": {"message_id": "mail-42", "subject": "private customer data"},
    }


@pytest.mark.parametrize("mutation", ["body", "signature", "expired"])
def test_webhook_rejects_tampering_and_replay(mutation):
    raw, headers = _signed()
    now = 1_000
    if mutation == "body":
        raw += b" "
    elif mutation == "signature":
        headers["webhook-signature"] = "v1,invalid"
    else:
        now = 1_301
    with pytest.raises(ManagedWebhookError):
        verify_composio_event(raw, headers, "a-secure-test-secret", now=now)


def test_public_webhook_route_verifies_before_enqueuing(monkeypatch):
    raw, headers = _signed(now=int(__import__("time").time()))
    calls = []

    class Store:
        def enqueue_graph_event(self, **event):
            calls.append(event)
            return {"accepted": True, "duplicate": False}

    monkeypatch.setenv("COMPOSIO_WEBHOOK_SECRET", "a-secure-test-secret")
    monkeypatch.setattr(server, "_automation_store", lambda: Store())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{httpd.server_port}/api/webhooks/composio",
            data=raw, method="POST", headers=headers,
        )
        with urlopen(request, timeout=5) as response:  # nosec B310: loopback test
            payload = json.loads(response.read())
        assert payload == {"ok": True, "accepted": True, "duplicate": False}
        assert calls[0]["trigger_id"] == "ti_owned"
        assert calls[0]["payload"]["message_id"] == "mail-42"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_fluxo_public_webhook_requires_secret_and_message_id(monkeypatch):
    calls = []

    class Store:
        def enqueue_public_webhook(self, webhook_id, secret, *, message_id, payload):
            calls.append((webhook_id, secret, message_id, payload))
            if secret != "s" * 40:
                raise LookupError("hidden")
            return {"accepted": True, "duplicate": False}

    monkeypatch.setattr(server, "_automation_store", lambda: Store())
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.H)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        request = Request(
            f"http://127.0.0.1:{httpd.server_port}/api/webhooks/fluxo/wh_test",
            data=json.dumps({"lead_id": "lead-1"}).encode(), method="POST",
            headers={
                "Content-Type": "application/json",
                "X-Fluxo-Webhook-Secret": "s" * 40,
                "X-Fluxo-Message-Id": "event-1",
            },
        )
        with urlopen(request, timeout=5) as response:  # nosec B310: loopback test
            payload = json.loads(response.read())
        assert payload == {"ok": True, "accepted": True, "duplicate": False}
        assert calls == [("wh_test", "s" * 40, "event-1", {"lead_id": "lead-1"})]
    finally:
        httpd.shutdown()
        httpd.server_close()
