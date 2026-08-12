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


def test_legacy_n8n_fallback_is_an_explicit_migration_switch(monkeypatch) -> None:
    monkeypatch.delenv("FLUXO_LEGACY_N8N_FALLBACK", raising=False)
    assert server._legacy_n8n_fallback_enabled() is True
    monkeypatch.setenv("FLUXO_LEGACY_N8N_FALLBACK", "false")
    assert server._legacy_n8n_fallback_enabled() is False

