from __future__ import annotations

import json
import pathlib
import sys
from types import SimpleNamespace

ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import managed_production_acceptance as production  # noqa: E402


class Provider:
    def __init__(self):
        self.calls = 0

    def effect_for_action(self, key, version):
        return "write"

    def execute_action(self, workspace, key, version, account, inputs):
        self.calls += 1
        return {"ok": True}


def test_guard_blocks_unreviewed_write_before_provider_call():
    provider = Provider()
    guarded = production._CountingGuardedProvider(provider)
    try:
        guarded.execute_action(
            "workspace-a", "hubspot.create_contact", "1.0.0", "owned",
            {"email": "test@example.test"},
        )
    except production.ProductionAcceptanceError as exc:
        assert str(exc) == "acceptance_write_not_allowed"
    else:  # pragma: no cover
        raise AssertionError("écriture non revue acceptée")
    assert provider.calls == guarded.write_calls == 0


def test_guard_enforces_bounded_write_payloads():
    provider = Provider()
    guarded = production._CountingGuardedProvider(provider)
    for key, values in (
        ("gmail.create_draft", {"body": ""}),
        ("slack.send_message", {"markdown_text": "x" * 8_001}),
        ("google_sheets.upsert_rows", {"rows": [{}] * 101}),
    ):
        try:
            guarded.execute_action("workspace-a", key, "1.0.0", "owned", values)
        except production.ProductionAcceptanceError:
            pass
        else:  # pragma: no cover
            raise AssertionError("écriture non bornée acceptée")
    assert provider.calls == guarded.write_calls == 0


def test_safe_steps_never_serializes_output_values():
    secret = "customer-private-value"
    outcome = SimpleNamespace(steps=(SimpleNamespace(
        step_id="read", status="succeeded", error_category=None,
        output={"secret": secret},
    ),))
    serialized = json.dumps(production._safe_steps(outcome))
    assert secret not in serialized
    assert "output" not in serialized


def test_store_ledger_delegates_to_durable_graph_outbox():
    class Store:
        def __init__(self):
            self.calls = []

        def prepare_graph_effect(self, graph, key):
            self.calls.append(("prepare", graph, key))
            return "a" * 64

        def settle_graph_effect(self, graph, reservation, *, succeeded):
            self.calls.append(("settle", graph, reservation, succeeded))

        def graph_effect_status(self, graph, key):
            self.calls.append(("status", graph, key))
            return "sent"

    store = Store()
    ledger = production._StoreLedger(store)
    assert ledger.prepare("graph-a", "key-a") == "a" * 64
    ledger.settle("graph-a", "a" * 64, succeeded=True)
    assert ledger.status("graph-a", "key-a") == "sent"
    assert store.calls == [
        ("prepare", "graph-a", "key-a"),
        ("settle", "graph-a", "a" * 64, True),
        ("status", "graph-a", "key-a"),
    ]


def test_real_write_flag_is_mandatory(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", [
        "managed_production_acceptance", "--workspace-id", "workspace-a",
        "--catalog", str(tmp_path / "catalog.json"),
        "--report", str(tmp_path / "report.json"), "--case", "gmail_draft_review",
    ])
    try:
        production.main()
    except SystemExit as exc:
        assert "--allow-real-writes requis" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("écritures réelles activées implicitement")
