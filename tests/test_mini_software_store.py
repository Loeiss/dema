from __future__ import annotations

import base64
import os
import pathlib
import sys

import pytest

from eval.automation_ir import AutomationIR, AutomationStep, Effect, StepKind
from eval.mini_software import MiniSoftwareSpec, compile_mini_software
ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

from mini_software_store import MiniSoftwareStore, MiniSoftwareStoreError  # noqa: E402


def _env(tmp_path):
    return {
        "FLUXO_AUTOMATION_ENCRYPTION_KEY": base64.urlsafe_b64encode(os.urandom(32)).decode(),
        "FLUXO_MINI_SOFTWARE_DB": str(tmp_path / "mini.sqlite3"),
    }


def _compiled(*, fields=None):
    automation = AutomationIR("build-1", (AutomationStep(
        step_id="contacts", kind=StepKind.INTEGRATION_ACTION, effect=Effect.READ,
        provider="composio", component_key="hubspot.search_contacts",
        component_version="1.0.0", inputs={},
    ),))
    spec = MiniSoftwareSpec.from_dict({
        "name": "Suivi commercial",
        "tables": [{
            "table_id": "contacts", "label": "Contacts", "source_step": "contacts",
            "source_path": ["rows"], "primary_key": "contact_id", "columns": [
                {"key": "contact_id", "label": "Contact", "type": "string"},
                {"key": "score", "label": "Score", "type": "number"},
                {"key": "qualified", "label": "Qualifié", "type": "boolean"},
                {"key": "updated_at", "label": "Mis à jour", "type": "datetime"},
            ],
        }],
        "views": [{
            "view_id": "contacts_table", "label": "Contacts", "type": "table",
            "table_id": "contacts", "fields": fields or ["contact_id", "score"],
        }],
    })
    return compile_mini_software(spec, automation)


def _row(contact_id="contact-1", score=10):
    return {
        "contact_id": contact_id, "score": score, "qualified": True,
        "updated_at": "2026-08-12T10:00:00Z",
    }


def test_publish_upsert_and_read_are_tenant_scoped(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    app = store.publish("workspace-a", "graph-a", _compiled())
    assert app["runtime_ready"] is True
    store.upsert_rows("workspace-a", app["app_id"], "contacts", [_row()])
    assert store.read_table("workspace-a", app["app_id"], "contacts") == [_row()]
    assert store.list_apps("workspace-a")[0]["row_count"] == 1
    assert store.list_apps("workspace-b") == []
    with pytest.raises(MiniSoftwareStoreError, match="introuvable"):
        store.read_table("workspace-b", app["app_id"], "contacts")


def test_upsert_is_idempotent_by_private_primary_digest(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    app_id = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    store.upsert_rows("workspace-a", app_id, "contacts", [_row(score=10)])
    store.upsert_rows("workspace-a", app_id, "contacts", [_row(score=42)])
    rows = store.read_table("workspace-a", app_id, "contacts")
    assert len(rows) == 1 and rows[0]["score"] == 42


def test_empty_publication_can_be_compensated_but_customer_rows_cannot(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    empty = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    assert store.delete_empty_app("workspace-b", empty, "graph-a") is False
    assert store.delete_empty_app("workspace-a", empty, "graph-b") is False
    assert store.delete_empty_app("workspace-a", empty, "graph-a") is True
    assert store.list_apps("workspace-a") == []

    populated = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    store.upsert_rows("workspace-a", populated, "contacts", [_row()])
    assert store.delete_empty_app("workspace-a", populated, "graph-a") is False
    assert store.read_table("workspace-a", populated, "contacts") == [_row()]


@pytest.mark.parametrize("bad_row", [
    {"contact_id": "x", "score": "fort", "qualified": True,
     "updated_at": "2026-08-12T10:00:00Z"},
    {"contact_id": "x", "score": 1, "qualified": True,
     "updated_at": "not-a-date"},
    {"contact_id": "x", "score": 1, "qualified": True,
     "updated_at": "2026-08-12T10:00:00Z", "secret": "escape"},
])
def test_rejects_wrong_types_and_schema_escape(tmp_path, bad_row):
    store = MiniSoftwareStore(_env(tmp_path))
    app_id = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    with pytest.raises(MiniSoftwareStoreError):
        store.upsert_rows("workspace-a", app_id, "contacts", [bad_row])
    assert store.read_table("workspace-a", app_id, "contacts") == []


def test_database_contains_no_business_plaintext(tmp_path):
    env = _env(tmp_path)
    store = MiniSoftwareStore(env)
    app_id = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    store.upsert_rows("workspace-a", app_id, "contacts", [_row("sensitive-contact")])
    raw = (tmp_path / "mini.sqlite3").read_bytes()
    assert b"sensitive-contact" not in raw
    assert (tmp_path / "mini.sqlite3").stat().st_mode & 0o777 == 0o600


def test_generic_renderer_exposes_only_declared_fields(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    app_id = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    store.upsert_rows("workspace-a", app_id, "contacts", [_row()])
    rendered = store.render_view("workspace-a", app_id, "contacts_table")
    assert rendered["rows"] == [{"contact_id": "contact-1", "score": 10}]
    assert rendered["columns"] == [
        {"key": "contact_id", "label": "Contact", "type": "string"},
        {"key": "score", "label": "Score", "type": "number"},
    ]
    assert "qualified" not in rendered["rows"][0]
    described = store.describe_app("workspace-a", app_id)
    assert described == {
        "app_id": app_id, "name": "Suivi commercial", "state": "active",
        "views": [{"view_id": "contacts_table", "label": "Contacts", "type": "table"}],
    }
    with pytest.raises(MiniSoftwareStoreError, match="introuvable"):
        store.describe_app("workspace-b", app_id)


def test_generic_renderer_preserves_safe_display_types_for_the_frontend(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    compiled = _compiled(fields=["contact_id", "score", "qualified", "updated_at"])
    app_id = store.publish("workspace-a", "graph-a", compiled)["app_id"]
    store.upsert_rows("workspace-a", app_id, "contacts", [_row()])

    rendered = store.render_view("workspace-a", app_id, "contacts_table")

    assert rendered["columns"] == [
        {"key": "contact_id", "label": "Contact", "type": "string"},
        {"key": "score", "label": "Score", "type": "number"},
        {"key": "qualified", "label": "Qualifié", "type": "boolean"},
        {"key": "updated_at", "label": "Mis à jour", "type": "datetime"},
    ]


def test_successful_step_output_materializes_only_matching_active_app(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    app_id = store.publish("workspace-a", "graph-a", _compiled())["app_id"]
    result = store.project_step_output(
        "workspace-a", "graph-a", "contacts", {"rows": [_row()]},
    )
    assert result == {"rows_projected": 1}
    assert store.read_table("workspace-a", app_id, "contacts") == [_row()]
    assert store.project_step_output(
        "workspace-b", "graph-a", "contacts", {"rows": [_row("foreign")]},
    ) == {"rows_projected": 0}


def test_projection_path_mismatch_fails_closed(tmp_path):
    store = MiniSoftwareStore(_env(tmp_path))
    store.publish("workspace-a", "graph-a", _compiled())
    with pytest.raises(MiniSoftwareStoreError, match="chemin"):
        store.project_step_output("workspace-a", "graph-a", "contacts", {"other": []})
