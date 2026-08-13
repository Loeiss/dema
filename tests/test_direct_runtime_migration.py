from __future__ import annotations

import pathlib
import sys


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
