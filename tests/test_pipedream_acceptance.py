"""Mocked acceptance tests; no network, OAuth token or customer data is used."""
from __future__ import annotations

import json
import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

from pipedream_acceptance import (  # noqa: E402
    AcceptanceConfig,
    AcceptanceFailure,
    FLUXO_ACCEPTANCE_MANIFEST,
    load_inputs,
    run_acceptance,
    write_report,
)


class FakeProvider:
    def __init__(self, *, isolate: bool = True, version: str = "0.0.2"):
        self.isolate = isolate
        self.version = version
        self.accounts = {
            "workspace-a": "apn_accountA",
            "workspace-b": "apn_accountB",
        }
        self.calls = []

    def create_connect_link(self, workspace_id, app):
        assert app == "google_drive"
        return f"https://pipedream.test/connect?token=secret-{workspace_id}"

    def list_accounts(self, workspace_id, app=None):
        account_id = self.accounts[workspace_id]
        return [{
            "id": account_id,
            "app": "google_drive",
            "healthy": True,
            "dead": False,
            "credentials": {"access_token": "provider-secret-must-not-leak"},
        }]

    def list_actions(self, app, *, limit=100):
        return [{"key": "google_drive-search-files", "version": self.version}]

    def retrieve_action(self, component_key, component_version):
        return {
            "key": component_key,
            "version": self.version,
            "annotations": {"readOnlyHint": True, "destructiveHint": False},
        }

    def effect_for_action(self, component_key, component_version):
        return "read"

    def execute_action(self, workspace_id, component_key, component_version,
                       account_ref, inputs):
        self.calls.append((workspace_id, account_ref))
        if self.isolate and self.accounts[workspace_id] != account_ref:
            raise LookupError("foreign account")
        return {
            "ret": [{"id": "private-file-id", "name": "Private roadmap"}],
            "access_token": "execution-secret-must-not-leak",
        }


def _config(**changes):
    values = {
        "app": "google_drive",
        "component_key": "google_drive-search-files",
        "component_version": "0.0.2",
        "workspace_a": "workspace-a",
        "workspace_b": "workspace-b",
        "inputs_a": {"query": "name = '__fluxo_acceptance_never_a__'"},
        "inputs_b": {"query": "name = '__fluxo_acceptance_never_b__'"},
    }
    values.update(changes)
    return AcceptanceConfig(**values)


def test_two_workspace_acceptance_proves_isolation_and_exact_read_execution():
    provider = FakeProvider()

    report = run_acceptance(provider, _config())
    rendered = json.dumps(report)

    assert report["status"] == "passed"
    assert report["action"]["component_version"] == "0.0.2"
    assert report["isolation"] == {
        "listed_account_sets_disjoint": True,
        "a_cannot_use_b": True,
        "b_cannot_use_a": True,
    }
    assert report["workspaces"]["a"]["execution"]["status"] == "succeeded"
    assert report["workspaces"]["a"]["execution"]["output"] == {
        "shape": "object", "received": True,
    }
    # Two rejected cross-tenant attempts, then one legitimate read per tenant.
    assert provider.calls == [
        ("workspace-a", "apn_accountB"),
        ("workspace-b", "apn_accountA"),
        ("workspace-a", "apn_accountA"),
        ("workspace-b", "apn_accountB"),
    ]
    for forbidden in (
        "workspace-a", "workspace-b", "apn_accountA", "apn_accountB",
        "provider-secret-must-not-leak", "execution-secret-must-not-leak",
        "private-file-id", "Private roadmap", "__fluxo_acceptance_never_a__",
        "__fluxo_acceptance_never_b__",
    ):
        assert forbidden not in rendered


def test_connect_links_are_opened_in_memory_but_never_enter_the_report():
    provider = FakeProvider()
    opened = []
    prompts = []

    report = run_acceptance(
        provider,
        _config(open_connect=True),
        opener=lambda link: opened.append(link) or True,
        waiter=prompts.append,
    )

    assert len(opened) == 2
    assert len(prompts) == 2
    assert report["connection_flows_opened"] == 2
    assert "secret-workspace" not in json.dumps(report)
    assert all("http" not in prompt for prompt in prompts)


def test_cross_workspace_acceptance_fails_if_provider_accepts_foreign_account():
    with pytest.raises(AcceptanceFailure, match="cross_workspace_account_accepted"):
        run_acceptance(FakeProvider(isolate=False), _config())


def test_action_definition_must_confirm_the_exact_requested_version():
    provider = FakeProvider(version="0.0.3")

    with pytest.raises(AcceptanceFailure, match="component_version_mismatch"):
        run_acceptance(provider, _config())
    assert provider.calls == []


def test_action_definition_must_still_advertise_safe_read_annotations():
    provider = FakeProvider()
    provider.retrieve_action = lambda *_args: {
        "key": "google_drive-search-files",
        "version": "0.0.2",
        "annotations": {"readOnlyHint": False, "destructiveHint": False},
    }

    with pytest.raises(AcceptanceFailure, match="action_annotations_not_read_only"):
        run_acceptance(provider, _config())
    assert provider.calls == []


def test_report_is_atomic_private_and_contains_no_raw_output(tmp_path):
    report = run_acceptance(FakeProvider(), _config())
    destination = tmp_path / "acceptance.json"

    encoded = write_report(report, destination)

    assert destination.read_text(encoding="utf-8") == encoded
    assert destination.stat().st_mode & 0o777 == 0o600
    assert "execution-secret-must-not-leak" not in encoded
    assert "private_company" not in encoded


def test_input_files_are_bounded_json_objects(tmp_path):
    valid = tmp_path / "valid.json"
    valid.write_text('{"query":"trashed = false"}', encoding="utf-8")
    valid.chmod(0o600)
    assert load_inputs(valid) == {"query": "trashed = false"}

    invalid = tmp_path / "invalid.json"
    invalid.write_text('["not", "an", "object"]', encoding="utf-8")
    invalid.chmod(0o600)
    with pytest.raises(AcceptanceFailure, match="inputs_must_be_objects"):
        load_inputs(invalid)

    exposed = tmp_path / "exposed.json"
    exposed.write_text('{"query":"private"}', encoding="utf-8")
    exposed.chmod(0o644)
    with pytest.raises(AcceptanceFailure, match="inputs_file_permissions"):
        load_inputs(exposed)


def test_acceptance_rejects_credentials_in_action_inputs():
    with pytest.raises(AcceptanceFailure, match="inputs_contain_sensitive_values"):
        _config(inputs_a={"query": "trashed = false", "access_token": "do-not-send"})


@pytest.mark.parametrize("changes", [
    {"app": "notion"},
    {"component_key": "google_drive-delete-file"},
    {"component_version": "0.0.3"},
])
def test_acceptance_manifest_fails_closed_for_unaudited_contracts(changes):
    assert [contract.identity for contract in FLUXO_ACCEPTANCE_MANIFEST] == [
        ("google_drive", "google_drive-search-files", "0.0.2")
    ]
    with pytest.raises(AcceptanceFailure, match="action_not_in_audited_manifest"):
        _config(**changes)
