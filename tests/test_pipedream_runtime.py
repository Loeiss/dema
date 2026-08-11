from __future__ import annotations

import pathlib
import sys

from cryptography.fernet import Fernet


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "site"))

from automation_store import AutomationStore  # noqa: E402
from pipedream_runtime import (  # noqa: E402
    CalledContactsConfig,
    CalledContactsRunner,
    PipedreamRuntimeWorker,
)


class Clock:
    def __init__(self, value: int = 1_000) -> None:
        self.value = value

    def __call__(self) -> int:
        return self.value


class FakeProvider:
    def __init__(self, *, fail_gmail: bool = False) -> None:
        self.fail_gmail = fail_gmail
        self.calls: list[dict[str, object]] = []
        self.contacts = {
            "workspace-a": [{
                "id": "contact-a",
                "properties": {
                    "firstname": "Alice", "lastname": "A",
                    "email": "alice@example.test", "phone": "0102030405",
                    "hs_call_status": "Appelé", "hs_lastmodifieddate": "v1",
                },
            }],
            "workspace-b": [{
                "id": "contact-b",
                "properties": {
                    "firstname": "Bob", "lastname": "B",
                    "email": "bob@example.test", "phone": "0504030201",
                    "hs_call_status": "Appelé", "hs_lastmodifieddate": "v2",
                },
            }],
        }

    def resolve_account(self, workspace_id, app, requested_ref=None):
        expected = requested_ref or f"apn_{workspace_id[-1]}_{app}"
        return {"id": expected, "app": app, "healthy": True, "dead": False}

    def reload_action_props(self, workspace_id, key, version, account_ref, inputs, **kwargs):
        self.calls.append({"workspace": workspace_id, "kind": "props", "app": kwargs["expected_app"]})
        return {"dynamic_props_id": "dyp_hubspot_contract", "prop_names": ["searchProperty"]}

    def execute_certified_action(
        self, workspace_id, key, version, account_ref, inputs, *, effect,
        execution_mode, expected_app, expected_destructive,
    ):
        self.calls.append({
            "workspace": workspace_id, "key": key, "version": version,
            "account_ref": account_ref, "effect": effect, "mode": execution_mode,
            "app": expected_app,
            "destructive": expected_destructive,
        })
        if key == "hubspot-search-crm":
            return {"ret": {"results": self.contacts[workspace_id]}}
        if key == "gmail-send-email" and self.fail_gmail:
            raise RuntimeError("provider details must not escape")
        return {"ret": {"ok": True}}


def _env(tmp_path: pathlib.Path) -> dict[str, str]:
    return {
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automations.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    }


def _config(recipient: str) -> dict[str, object]:
    return CalledContactsConfig.from_mapping({
        "status_property": "hs_call_status",
        "status_value": "Appelé",
        "sheet_id": "sheet_identifier_123",
        "worksheet_id": 0,
        "recipient": recipient,
    }).to_encrypted_mapping()


def test_two_workspaces_execute_with_isolated_accounts_and_no_duplicates(tmp_path):
    clock = Clock()
    env = _env(tmp_path)
    store = AutomationStore(env, clock=clock)
    first = store.create("workspace-a", "A", _config("a@example.test"), activate=True)
    second = store.create("workspace-b", "B", _config("b@example.test"), activate=True)
    provider = FakeProvider()
    runner = CalledContactsRunner(provider, store, execution_mode="production")

    for _ in range(2):
        claim = store.claim_due()
        assert claim is not None
        result = runner.run(claim)
        assert result.status == "succeeded"
        assert result.rows_upserted == 1
        assert result.emails_sent == 1

    writes = [call for call in provider.calls if call.get("effect") == "write"]
    assert {(call["workspace"], call["app"]) for call in writes} == {
        ("workspace-a", "google_sheets"), ("workspace-a", "gmail"),
        ("workspace-b", "google_sheets"), ("workspace-b", "gmail"),
    }
    assert all(str(call["account_ref"]).startswith(f"apn_{str(call['workspace'])[-1]}_")
               for call in writes)

    clock.value = 2_800
    restarted_store = AutomationStore(env, clock=clock)
    restarted_runner = CalledContactsRunner(provider, restarted_store, execution_mode="production")
    for _ in range(2):
        claim = restarted_store.claim_due()
        assert claim is not None
        result = restarted_runner.run(claim)
        assert result.rows_upserted == 0
        assert result.emails_sent == 0
    writes_after = [call for call in provider.calls if call.get("effect") == "write"]
    assert writes_after == writes
    assert store.get("workspace-b", first["id"]) is None
    assert store.get("workspace-a", second["id"]) is None


def test_failed_email_becomes_unknown_and_is_never_retried(tmp_path):
    clock = Clock()
    env = _env(tmp_path)
    store = AutomationStore(env, clock=clock)
    created = store.create("workspace-a", "A", _config("a@example.test"), activate=True)
    provider = FakeProvider(fail_gmail=True)
    runner = CalledContactsRunner(provider, store, execution_mode="production")

    first = runner.run(store.claim_due())
    assert first.status == "failed"
    assert first.error_category == "runtime_error"
    assert first.rows_upserted == 1
    assert first.emails_sent == 0

    clock.value = 2_800
    provider.fail_gmail = False
    second = runner.run(store.claim_due())
    assert second.status == "succeeded"
    assert second.rows_upserted == 0
    assert second.emails_sent == 0
    assert sum(call.get("key") == "gmail-send-email" for call in provider.calls) == 1
    runs = store.list_runs("workspace-a", created["id"])
    assert [run["state"] for run in runs] == ["succeeded", "failed"]


def test_sandbox_reads_real_data_but_never_writes_or_marks_processed(tmp_path):
    clock = Clock()
    store = AutomationStore(_env(tmp_path), clock=clock)
    store.create("workspace-a", "A", _config("a@example.test"), activate=True)
    provider = FakeProvider()
    result = CalledContactsRunner(provider, store, execution_mode="sandbox").run(store.claim_due())
    assert result.status == "succeeded"
    assert result.contacts_read == 1
    assert result.rows_upserted == 0
    assert result.emails_sent == 0
    assert not any(call.get("effect") == "write" for call in provider.calls)


def test_pause_after_claim_blocks_every_write(tmp_path):
    clock = Clock()
    store = AutomationStore(_env(tmp_path), clock=clock)
    created = store.create("workspace-a", "A", _config("a@example.test"), activate=True)
    claim = store.claim_due()
    assert claim is not None
    store.set_state("workspace-a", created["id"], "paused")
    provider = FakeProvider()
    result = CalledContactsRunner(provider, store, execution_mode="production").run(claim)
    assert result.status == "failed"
    assert result.error_category == "automation_paused"
    assert not any(call.get("effect") == "write" for call in provider.calls)


def test_worker_is_idempotent_and_stops_cleanly(tmp_path):
    clock = Clock()
    store = AutomationStore(_env(tmp_path), clock=clock)
    store.create("workspace-a", "A", _config("a@example.test"), activate=True)
    provider = FakeProvider()
    worker = PipedreamRuntimeWorker(
        store, CalledContactsRunner(provider, store, execution_mode="sandbox"), poll_seconds=0.1,
    )
    worker.start()
    for _ in range(100):
        if store.list_runs("workspace-a", store.list("workspace-a")[0]["id"]):
            break
        import time
        time.sleep(0.01)
    worker.stop()
    assert store.list_runs("workspace-a", store.list("workspace-a")[0]["id"])[0]["state"] == "succeeded"
