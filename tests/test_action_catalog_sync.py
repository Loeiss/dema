from __future__ import annotations

import json
import pathlib
import stat

from eval.action_catalog_sync import (
    CatalogSyncError,
    ComposioCatalogSource,
    N8nIndex,
    build_snapshot,
    classify_effect,
    diff_snapshots,
    write_private_json,
)
from eval.automation_ir import Effect
from eval.managed_action_catalog import ManagedActionCatalog, ManagedActionContract


class FakeFetch:
    def __init__(self):
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, dict(headers)))
        assert headers.get("x-api-key") == "secret" or "api.github.com" in url
        if "/toolkits?" in url:
            return {"items": [{
                "slug": "gmail", "name": "Gmail", "version": "20260801_00",
                "composio_managed_auth_schemes": ["oauth2"],
            }, {
                "slug": "notion", "name": "Notion", "version": "20260802_00",
                "composio_managed_auth_schemes": ["oauth2"],
            }], "next_cursor": None}
        if "/tools?" in url:
            return {"items": [{
                "slug": "GMAIL_LIST_MESSAGES", "name": "List messages",
                "description": "List messages from a Gmail mailbox",
                "version": "20260801_00", "toolkit": {"slug": "gmail"},
                "input_parameters": {"q": {"type": "string", "required": False}},
                "output_parameters": {"messages": {"type": "array"}},
                "scopes": ["gmail.readonly"],
            }, {
                "slug": "GMAIL_SEND_EMAIL", "name": "Send email",
                "version": "20260801_00", "toolkit": {"slug": "gmail"},
                "input_parameters": {
                    "to": {"type": "string", "required": True},
                    "body": {"type": "string", "required": True},
                }, "output_parameters": {}, "scopes": ["gmail.send"],
            }, {
                "slug": "NOTION_DELETE_PAGE", "name": "Delete page",
                "version": "20260802_00", "toolkit": {"slug": "notion"},
                "input_parameters": {"page_id": {"type": "string", "required": True}},
                "output_parameters": {}, "scopes": [],
            }], "next_cursor": None}
        raise AssertionError(url)


def _certified():
    return ManagedActionCatalog((ManagedActionContract(
        provider="composio", operation="gmail.list_messages", app="gmail",
        component_key="gmail.list_messages", component_version="1.0.0",
        provider_action="GMAIL_LIST_MESSAGES", provider_version="20260801_00",
        effect=Effect.READ, allowed_inputs=frozenset({"q"}), required_inputs=frozenset(),
    ),))


def test_effect_classifier_is_conservative_about_optional_side_effects():
    assert classify_effect("GMAIL_LIST_MESSAGES") == ("read", True)
    assert classify_effect("GMAIL_LIST_MESSAGES", ["mark_as_read"]) == ("read", False)
    assert classify_effect("NOTION_DELETE_PAGE") == ("destructive", False)
    assert classify_effect("SLACK_SEND_MESSAGE") == ("write", False)
    assert classify_effect("APIPIE_AI_TRANSCRIBE_AUDIO") == ("read", True)
    assert classify_effect("OPENAI_GENERATE_VIDEO") == ("write", False)
    assert classify_effect("ABLY_UNREGISTER_PUSH_DEVICE") == ("destructive", False)
    assert classify_effect("MYSTERY_DO_THING") == ("unknown", False)


def test_sync_separates_certified_reads_and_quarantined_side_effects():
    snapshot = build_snapshot(
        ComposioCatalogSource("secret", fetch=FakeFetch()),
        certified=_certified(), n8n=N8nIndex("sha", ("Gmail", "Notion")),
        generated_at="2026-08-12T00:00:00+00:00",
    )
    rows = {row["action"]: row for row in snapshot["candidates"]}
    assert rows["GMAIL_LIST_MESSAGES"]["status"] == "certified"
    assert rows["GMAIL_LIST_MESSAGES"]["executable"] is True
    assert rows["GMAIL_LIST_MESSAGES"]["operation"] == "gmail.list_messages"
    assert rows["GMAIL_LIST_MESSAGES"]["summary"] == (
        "List messages from a Gmail mailbox"
    )
    assert rows["GMAIL_SEND_EMAIL"]["status"] == "quarantined_write"
    assert rows["GMAIL_SEND_EMAIL"]["executable"] is False
    assert rows["NOTION_DELETE_PAGE"]["status"] == "quarantined_destructive"
    assert all(row["n8n_reference"]["matched"] for row in rows.values())
    assert snapshot["summary"]["certified_contracts"] == 1
    assert snapshot["summary"]["missing_certified_contracts"] == 0
    assert "secret" not in json.dumps(snapshot)


def test_new_read_is_sandbox_candidate_but_never_executable():
    snapshot = build_snapshot(
        ComposioCatalogSource("secret", fetch=FakeFetch()),
        certified=ManagedActionCatalog(), generated_at="fixed",
    )
    read = next(row for row in snapshot["candidates"] if row["action"] == "GMAIL_LIST_MESSAGES")
    assert read["status"] == "read_sandbox_candidate"
    assert read["sandbox_read_eligible"] is True
    assert read["executable"] is False


def test_broad_scope_or_side_effect_input_quarantines_ambiguous_read():
    fetch = FakeFetch()
    original = fetch.__call__

    def broad(url, headers):
        result = original(url, headers)
        if "/tools?" in url:
            result["items"][0]["scopes"] = ["gmail.modify"]
        return result

    snapshot = build_snapshot(
        ComposioCatalogSource("secret", fetch=broad),
        certified=ManagedActionCatalog(), generated_at="fixed",
    )
    read = next(row for row in snapshot["candidates"] if row["action"] == "GMAIL_LIST_MESSAGES")
    assert read["status"] == "quarantined_read_ambiguous"
    assert read["sandbox_read_eligible"] is False


def test_version_and_schema_drift_close_existing_certificate():
    fetch = FakeFetch()
    original = fetch.__call__

    def changed(url, headers):
        result = original(url, headers)
        if "/tools?" in url:
            result["items"][0]["version"] = "20260802_00"
        return result

    snapshot = build_snapshot(
        ComposioCatalogSource("secret", fetch=changed), certified=_certified(), generated_at="fixed",
    )
    row = next(row for row in snapshot["candidates"] if row["action"] == "GMAIL_LIST_MESSAGES")
    assert row["status"] == "version_drift" and row["executable"] is False


def test_missing_certified_provider_action_is_reported():
    fetch = FakeFetch()
    original = fetch.__call__

    def missing(url, headers):
        result = original(url, headers)
        if "/tools?" in url:
            result["items"] = [row for row in result["items"] if row["slug"] != "GMAIL_LIST_MESSAGES"]
        return result

    snapshot = build_snapshot(
        ComposioCatalogSource("secret", fetch=missing),
        certified=_certified(), generated_at="fixed",
    )
    assert snapshot["summary"]["missing_certified_contracts"] == 1
    assert snapshot["contract_health"]["missing"] == [{
        "operation": "gmail.list_messages", "action": "GMAIL_LIST_MESSAGES",
        "version": "20260801_00",
    }]


def test_diff_reports_changes_without_copying_schemas():
    before = {"candidates": [{
        "app": "gmail", "action": "GMAIL_LIST", "version": "v1",
        "schema_hash": "a", "status": "certified",
    }]}
    after = {"generated_at": "now", "candidates": [{
        "app": "gmail", "action": "GMAIL_LIST", "version": "v2",
        "schema_hash": "b", "status": "version_drift",
    }, {"app": "slack", "action": "SLACK_SEND", "version": "v1",
         "schema_hash": "c", "status": "quarantined_write"}]}
    report = diff_snapshots(before, after)
    assert report["counts"] == {
        "added": 1, "removed": 0, "version_changed": 1,
        "schema_changed": 1, "status_changed": 1,
    }
    assert "schema_hash" not in json.dumps(report)


def test_private_writer_is_atomic_and_refuses_symlink(tmp_path):
    target = tmp_path / "catalog.json"
    write_private_json(target, {"ok": True})
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert json.loads(target.read_text()) == {"ok": True}
    link = tmp_path / "link.json"
    link.symlink_to(target)
    try:
        write_private_json(link, {"bad": True})
    except CatalogSyncError:
        pass
    else:  # pragma: no cover
        raise AssertionError("symlink output accepted")


def test_n8n_index_uses_node_names_only_and_rejects_truncation():
    def fetch(url, headers):
        return {"sha": "commit", "truncated": False, "tree": [
            {"path": "packages/nodes-base/nodes/Google/Gmail/Gmail.node.ts"},
            {"path": "packages/nodes-base/nodes/Google/Gmail/GmailTrigger.node.ts"},
            {"path": "packages/cli/src/nope.node.ts"},
        ]}
    index = N8nIndex.fetch(fetch)
    assert index.nodes == ("Gmail", "GmailTrigger")
    assert index.matches("gmail") == ("Gmail", "GmailTrigger")
    try:
        N8nIndex.fetch(lambda *_: {"truncated": True, "tree": []})
    except CatalogSyncError:
        pass
    else:  # pragma: no cover
        raise AssertionError("truncated n8n tree accepted")
