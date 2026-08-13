from __future__ import annotations

import json
import os
import pathlib
import shutil
import subprocess
import sys

from cryptography.fernet import Fernet

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from automation_store import AutomationStore  # noqa: E402
from eval.managed_action_catalog import ManagedActionCatalog  # noqa: E402
from eval.managed_compiler import ManagedCompileContext, ManagedProviderCompiler  # noqa: E402
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor  # noqa: E402
from eval.vertical_common_managed import (BUILD_GMAIL_DRAFTS,  # noqa: E402
                                          NORMALIZE_GMAIL_THREAD_REFS,
                                          build_common_vertical_plan)
from managed_runtime import StoreIdempotencyLedger  # noqa: E402


REQUEST = (
    "Chaque matin, trouve les fils Gmail sans réponse depuis deux jours et "
    "prépare un brouillon de relance pour chacun."
)


class Provider:
    def __init__(self):
        self.writes = []

    def effect_for_action(self, key, version):
        return "write" if key == "gmail.create_draft" else "read"

    def action_is_idempotent(self, key, version):
        return False

    def action_delivery_semantics(self, key, version):
        return "at_most_once" if key == "gmail.create_draft" else None

    def execute_action(self, workspace, key, version, account, inputs):
        if key == "gmail.get_profile":
            return {"emailAddress": "owner@example.test"}
        if key == "gmail.list_threads":
            return {"threads": [{"id": "thread-1"}]}
        if key == "gmail.fetch_thread":
            return {"messages": [{
                "id": "message-1", "threadId": "thread-1",
                "payload": {"headers": [
                    {"name": "From", "value": "Client <client@example.test>"},
                    {"name": "Subject", "value": "Question"},
                ]},
            }]}
        if key == "gmail.create_draft":
            self.writes.append(dict(inputs))
            return {"created": True}
        raise AssertionError(key)


class Code:
    def effect_for_code(self, runtime, version):
        return "read"

    def execute_code(self, workspace, runtime, version, source, inputs):
        assert source in {NORMALIZE_GMAIL_THREAD_REFS.strip(), BUILD_GMAIL_DRAFTS.strip()}
        result = subprocess.run(
            [sys.executable, "-I", "-c", source], input=json.dumps(dict(inputs)),
            text=True, capture_output=True, timeout=5,
            env={"PATH": os.environ.get("PATH", "")}, check=True,
        )
        return json.loads(result.stdout)


def test_draft_write_is_captured_then_deduplicated_across_restart(tmp_path):
    manifest = tmp_path / "managed-actions.json"
    shutil.copyfile(
        ROOT / "config" / "managed-actions.composio.pilot.json.example", manifest,
    )
    os.chmod(manifest, 0o600)
    catalog = ManagedActionCatalog.from_file(manifest)
    planned = build_common_vertical_plan(
        REQUEST, catalog, "composio", build_id="draft-replay",
        python_runtime_version="3.12.8",
    )
    automation = ManagedProviderCompiler(
        catalog, ManagedCompileContext("composio", {"gmail": "gmail-owned"}),
    ).compile(planned.logical, trigger=planned.trigger)
    provider = Provider()
    sandbox = ManagedGraphExecutor(
        {"composio": provider, "isolated_code": Code()}, workspace_id="workspace-a",
        automation_id="draft-replay", mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert sandbox.status == "succeeded"
    assert sandbox.steps[-1].status == "captured" and provider.writes == []

    store = AutomationStore({
        "FLUXO_AUTOMATION_DB": str(tmp_path / "automation.sqlite3"),
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": Fernet.generate_key().decode(),
    })
    created = store.create_graph("workspace-a", "Drafts", automation, activate=False)
    first = ManagedGraphExecutor(
        {"composio": provider, "isolated_code": Code()}, workspace_id="workspace-a",
        automation_id=created["id"], mode=ExecutionMode.PRODUCTION,
        ledger=StoreIdempotencyLedger(store),
    ).execute(automation)
    # A new executor/ledger pair simulates a worker restart against the same DB.
    second = ManagedGraphExecutor(
        {"composio": provider, "isolated_code": Code()}, workspace_id="workspace-a",
        automation_id=created["id"], mode=ExecutionMode.PRODUCTION,
        ledger=StoreIdempotencyLedger(store),
    ).execute(automation)
    assert first.status == second.status == "succeeded"
    assert len(provider.writes) == 1
    assert provider.writes[0]["thread_id"] == "thread-1"
