from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent.parent / "site"))

from action_certification_store import ActionCertificationStore
from eval.action_candidate_planner import CandidateAction


def _row(effect="read", eligible=True):
    return CandidateAction(
        provider="composio", app="hubspot", action=f"HUBSPOT_{effect.upper()}",
        version="20260812_00", name="Action", effect=effect,
        status="candidate", sandbox_read_eligible=eligible,
        managed_auth_available=True, required_inputs=(),
    )


def test_queue_is_tenant_scoped_idempotent_and_metadata_only(tmp_path):
    path = tmp_path / "queue.sqlite3"
    store = ActionCertificationStore({"FLUXO_ACTION_CERTIFICATION_DB": str(path)}, clock=lambda: 12)
    first = store.enqueue("workspace-a", [_row()])
    second = store.enqueue("workspace-a", [_row()])
    assert first[0]["state"] == "needs_read_fixture"
    assert second[0]["request_count"] == 2
    assert store.list("workspace-b") == []
    raw = path.read_bytes()
    assert b"workspace-a" in raw
    assert b"prompt" not in raw and b"credential" not in raw
    assert path.stat().st_mode & 0o777 == 0o600


def test_write_and_destructive_actions_never_enter_read_certification(tmp_path):
    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "queue.sqlite3"),
    })
    rows = store.enqueue("workspace-a", [_row("write", False), _row("destructive", False)])
    assert {row["state"] for row in rows} == {
        "needs_write_review", "blocked_destructive",
    }


def test_real_read_outcome_closes_the_tenant_queue_without_values(tmp_path):
    path = tmp_path / "queue.sqlite3"
    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(path),
    }, clock=lambda: 42)
    candidate = _row()
    store.enqueue("workspace-a", [candidate])
    result = store.finish(
        "workspace-a", candidate.key, certified=True,
        operation="hubspot.read_contacts", output_shape="object",
    )
    assert result["state"] == "certified_read"
    assert result["certified_operation"] == "hubspot.read_contacts"
    assert result["output_shape"] == "object"
    assert result["certified_at"] == 42
    raw = path.read_bytes()
    assert b"contact@example" not in raw and b"provider_output" not in raw


def test_write_cannot_be_closed_by_read_certification(tmp_path):
    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "queue.sqlite3"),
    })
    candidate = _row("write", False)
    store.enqueue("workspace-a", [candidate])
    try:
        store.finish(
            "workspace-a", candidate.key, certified=True,
            operation="hubspot.update_contact", output_shape="object",
        )
    except Exception as exc:
        assert "non certifiable" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("écriture promue par la voie read")


def test_controlled_write_outcome_can_only_promote_a_queued_write(tmp_path):
    store = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "queue.sqlite3"),
    }, clock=lambda: 99)
    candidate = _row("write", False)
    store.enqueue("workspace-a", [candidate])
    result = store.finish_write(
        "workspace-a", candidate.key, operation="hubspot.update_contact",
        delivery_semantics="at_most_once",
    )
    assert result["state"] == "certified_write"
    assert result["delivery_semantics"] == "at_most_once"
    assert result["replay_verified"] == 1
    raw = (tmp_path / "queue.sqlite3").read_bytes()
    assert b"destination" not in raw and b"provider_output" not in raw
