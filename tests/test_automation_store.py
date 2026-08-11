from __future__ import annotations

import os
import pathlib
import stat
import sys

from cryptography.fernet import Fernet
import pytest

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from automation_store import AutomationStore, AutomationStoreError  # noqa: E402


class Clock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value


def _store(tmp_path: pathlib.Path, clock: Clock | None = None) -> AutomationStore:
    return AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automations.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }, clock=clock or Clock())


def _config(recipient: str = "pilot@example.com") -> dict[str, object]:
    return {
        "status_property": "hs_call_status",
        "status_value": "Appelé",
        "sheet_id": "sheet_identifier_123",
        "worksheet_id": 0,
        "recipient": recipient,
    }


def test_store_encrypts_config_and_scopes_metadata(tmp_path):
    store = _store(tmp_path)
    created = store.create("workspace-a", "Suivi appels", _config())
    assert created["state"] == "draft"
    assert store.list("workspace-a") == [created]
    assert store.list("workspace-b") == []
    assert store.get("workspace-b", created["id"]) is None

    raw = (tmp_path / "automations.sqlite3").read_bytes()
    assert b"pilot@example.com" not in raw
    assert b"sheet_identifier_123" not in raw
    assert stat.S_IMODE(os.stat(tmp_path / "automations.sqlite3").st_mode) == 0o600


def test_claim_is_atomic_resumes_expired_lease_and_schedules_next_slot(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    created = store.create("workspace-a", "Suivi appels", _config(), activate=True)
    first = store.claim_due(lease_seconds=60)
    assert first is not None
    assert first["automation_id"] == created["id"]
    assert first["config"]["recipient"] == "pilot@example.com"
    assert store.claim_due(lease_seconds=60) is None

    clock.value += 61
    resumed = store.claim_due(lease_seconds=60)
    assert resumed is not None
    assert resumed["run_id"] == first["run_id"]
    store.finish_run(
        "workspace-a", created["id"], first["run_id"], state="succeeded",
        contacts_read=2, rows_upserted=1, emails_sent=1,
    )
    assert store.claim_due(lease_seconds=60) is None
    runs = store.list_runs("workspace-a", created["id"])
    assert runs[0]["state"] == "succeeded"
    assert runs[0]["rows_upserted"] == 1


def test_contact_and_outbox_dedup_store_only_keyed_digests(tmp_path):
    store = _store(tmp_path)
    created = store.create("workspace-a", "Suivi appels", _config())
    automation_id = created["id"]
    assert not store.contact_is_current(automation_id, "contact-42", "v1")
    store.mark_contact_processed(automation_id, "contact-42", "v1")
    assert store.contact_is_current(automation_id, "contact-42", "v1")
    assert not store.contact_is_current(automation_id, "contact-42", "v2")

    effect = store.prepare_outbox(automation_id, "contact-42:v1")
    assert effect is not None
    assert store.prepare_outbox(automation_id, "contact-42:v1") is None
    store.settle_outbox(automation_id, effect, sent=False)
    assert store.prepare_outbox(automation_id, "contact-42:v1") is None

    raw = (tmp_path / "automations.sqlite3").read_bytes()
    assert b"contact-42" not in raw
    assert b"contact-42:v1" not in raw


def test_invalid_or_missing_encryption_key_fails_closed(tmp_path):
    with pytest.raises(AutomationStoreError, match="clé de chiffrement"):
        AutomationStore({"FLUXO_AUTOMATION_DB": str(tmp_path / "db")})


def test_provider_action_budget_is_atomic_global_tenant_and_monthly(tmp_path):
    clock = Clock(1_725_148_800)  # 2024-09-01 UTC
    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automations.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
        "FLUXO_PIPEDREAM_MONTHLY_ACTION_LIMIT": "2",
        "FLUXO_PIPEDREAM_WORKSPACE_ACTION_LIMIT": "1",
    }, clock=clock)
    assert store.reserve_provider_action("workspace-a")["workspace_remaining"] == 0
    with pytest.raises(AutomationStoreError, match="workspace_budget_exhausted"):
        store.reserve_provider_action("workspace-a")
    assert store.reserve_provider_action("workspace-b")["global_remaining"] == 0
    with pytest.raises(AutomationStoreError, match="global_budget_exhausted"):
        store.reserve_provider_action("workspace-c")

    clock.value += 31 * 86_400
    assert store.reserve_provider_action("workspace-a")["workspace_remaining"] == 0
