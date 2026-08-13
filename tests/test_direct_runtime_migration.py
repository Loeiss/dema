from __future__ import annotations

import pathlib
import sys

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

import server  # noqa: E402


def test_first_five_direct_apps_are_recognized_without_false_unsupported() -> None:
    apps, unsupported = server._managed_request_apps(
        "Toutes les heures, lire HubSpot et Notion, écrire dans Google Sheets, "
        "puis prévenir Gmail et Slack."
    )
    assert apps == {"hubspot", "notion", "google_sheets", "gmail", "slack"}
    assert unsupported == set()


def test_newly_certified_apps_reach_the_direct_managed_builder() -> None:
    apps, unsupported = server._managed_request_apps(
        "Toutes les deux heures, lire Linear et GitHub, rechercher dans Google Drive "
        "et afficher les bases Airtable."
    )
    assert apps == {"linear", "github", "googledrive", "airtable"}
    assert unsupported == set()


def test_uncertified_catalog_apps_are_recognized_without_server_edits() -> None:
    apps, unsupported = server._managed_request_apps(
        "Liste mes tâches Asana et mes tickets Zendesk puis consulte Salesforce."
    )
    assert apps == {"asana", "zendesk", "salesforce"}
    assert unsupported == set()


def test_email_value_does_not_invent_a_gmail_integration() -> None:
    apps, _ = server._managed_request_apps(
        "Envoie le rapport Stripe à client@gmail.com"
    )
    assert apps == {"stripe"}


def test_main_build_capability_selector_queues_exact_uncertified_action(monkeypatch) -> None:
    candidate = server._action_candidate_catalog().shortlist(
        "Liste mes tâches Asana", limit=20,
    )
    selected = next(row for row in candidate if row.app == "asana")
    monkeypatch.setattr(server, "_managed_json_attempts", lambda *args, **kwargs: iter([{
        "covered": True, "certified_operations": [],
        "candidate_actions": [selected.key],
        "internal_capabilities": [], "missing_capabilities": [],
    }]))
    result = server._select_managed_capabilities(
        "Liste mes tâches Asana", "Liste mes tâches Asana", "", "composio",
        candidate, {}, False,
    )
    assert result["candidate_actions"] == (selected,)
    assert result["covered"] is True


def test_capability_selector_rejects_candidate_outside_dynamic_shortlist(monkeypatch) -> None:
    candidate = server._action_candidate_catalog().shortlist(
        "Liste mes tâches Asana", limit=20,
    )
    monkeypatch.setattr(server, "_managed_json_attempts", lambda *args, **kwargs: iter([{
        "covered": True, "certified_operations": [],
        "candidate_actions": [
            "composio:slack:SLACK_DELETE_CHANNEL@20260812_00"
        ],
        "internal_capabilities": [], "missing_capabilities": [],
    }]))
    with pytest.raises(server.ManagedPlannerError, match="sélection de capacités absente"):
        server._select_managed_capabilities(
            "Liste mes tâches Asana", "Liste mes tâches Asana", "", "composio",
            candidate, {}, False,
        )


def test_legacy_n8n_fallback_is_an_explicit_migration_switch(monkeypatch) -> None:
    monkeypatch.delenv("FLUXO_LEGACY_N8N_FALLBACK", raising=False)
    assert server._legacy_n8n_fallback_enabled() is False
    monkeypatch.setenv("FLUXO_LEGACY_N8N_FALLBACK", "true")
    assert server._legacy_n8n_fallback_enabled() is True


def test_direct_startup_does_not_require_n8n(monkeypatch) -> None:
    monkeypatch.setenv("FLUXO_LEGACY_N8N_FALLBACK", "false")
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: ("reviewed",))
    monkeypatch.setattr(server, "_managed_runtime_providers", lambda: {"composio": object()})
    monkeypatch.setattr(
        server, "_require_live_n8n_key",
        lambda: (_ for _ in ()).throw(AssertionError("n8n must not be consulted")),
    )

    assert server._require_delivery_runtime() == "managed"


def test_legacy_startup_still_validates_n8n(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setenv("FLUXO_LEGACY_N8N_FALLBACK", "true")
    monkeypatch.setattr(server, "_require_live_n8n_key", lambda: calls.append("checked"))

    assert server._require_delivery_runtime() == "legacy_n8n"
    assert calls == ["checked"]


def test_direct_startup_fails_closed_without_catalog(monkeypatch) -> None:
    monkeypatch.setenv("FLUXO_LEGACY_N8N_FALLBACK", "false")
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: ())

    try:
        server._require_delivery_runtime()
    except SystemExit as exc:
        assert "manifeste d'actions certifiées absent" in str(exc)
    else:
        raise AssertionError("startup must fail without a reviewed catalog")
