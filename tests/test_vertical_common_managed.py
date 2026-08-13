from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import pathlib
import shutil
import subprocess
import sys

import pytest

from eval.managed_action_catalog import ManagedActionCatalog
from eval.managed_compiler import ManagedCompileContext, ManagedProviderCompiler
from eval.managed_executor import ExecutionMode, ManagedGraphExecutor
from eval.mini_software import MiniSoftwareSpec, compile_mini_software
from eval.vertical_common_managed import (
    BUILD_COMPANY_REPORT, FORMAT_NOTION_DIGEST, FORMAT_SLACK_ALERT,
    build_common_vertical_plan, common_vertical_missing_values,
    common_vertical_mini_software_spec, common_vertical_required_operations,
)


ROOT = pathlib.Path(__file__).parent.parent
SLACK = (
    "Chaque heure, recherche dans Slack les messages contenant incident critique "
    "puis envoie une alerte structurée. Canal d'alerte alerts-test."
)
NOTION = (
    "Chaque matin, liste les pages Notion modifiées hier et envoie un résumé dans "
    "Slack. Canal Slack reports-test."
)
HUBSPOT = (
    "Chaque jour, cherche les entreprises HubSpot sans domaine et récupère leurs "
    "contacts pour un rapport. Rapport en lecture seule, limite 50."
)
GMAIL_DRAFT = "Chaque matin, trouve les fils Gmail sans réponse depuis deux jours et prépare un brouillon de relance."
HUBSPOT_DEALS = "Chaque soir, liste les transactions HubSpot encore ouvertes et prépare un résumé par étape."
NOTION_DATABASE = "Chaque lundi, interroge la base Notion Projets et résume les lignes dont le statut est Bloqué."
SLACK_THREADS = "Toutes les deux heures, récupère les nouveaux fils du canal Slack support et résume les conversations sans réponse."
SHEETS_QUALITY = "Chaque nuit, lis la feuille Google Sheets test-sheet, onglet Commandes, et compte les lignes sans email."


def _catalog(tmp_path: pathlib.Path) -> ManagedActionCatalog:
    target = tmp_path / "catalog.json"
    shutil.copyfile(ROOT / "config" / "managed-actions.composio.pilot.json.example", target)
    target.chmod(0o600)
    return ManagedActionCatalog.from_file(target)


def _plan(tmp_path: pathlib.Path, request: str):
    return build_common_vertical_plan(
        request, _catalog(tmp_path), "composio", build_id="common-family",
        python_runtime_version="3.12.8",
    )


def _run_code(source: str, payload: dict):
    result = subprocess.run(
        [sys.executable, "-I", "-c", source], input=json.dumps(payload),
        text=True, capture_output=True, timeout=5,
        env={"PATH": os.environ.get("PATH", "")}, check=True,
    )
    return json.loads(result.stdout)


def test_common_families_select_exact_server_owned_operations(tmp_path):
    assert common_vertical_required_operations(SLACK) == (
        "slack.find_channels", "slack.search_messages", "slack.send_message",
    )
    assert common_vertical_required_operations(NOTION) == (
        "notion.search_pages", "slack.find_channels", "slack.send_message",
    )
    assert common_vertical_required_operations(HUBSPOT) == (
        "hubspot.list_companies", "hubspot.list_contacts",
    )
    assert [step.step_id for step in _plan(tmp_path, SLACK).logical.steps] == [
        "resolve_channel", "search_messages", "format_alert", "send_alert",
    ]
    assert [step.step_id for step in _plan(tmp_path, NOTION).logical.steps] == [
        "read_notion_pages", "resolve_channel", "format_digest", "send_digest",
    ]
    assert [step.step_id for step in _plan(tmp_path, HUBSPOT).logical.steps] == [
        "read_companies", "read_contacts", "build_report",
    ]


@pytest.mark.parametrize(("request_text", "operations", "step_ids"), [
    (GMAIL_DRAFT,
     ("gmail.get_profile", "gmail.list_threads", "gmail.fetch_thread", "gmail.create_draft"),
     ["read_profile", "list_threads", "normalize_threads", "fetch_threads", "build_drafts", "create_drafts"]),
    (HUBSPOT_DEALS, ("hubspot.list_deals",), ["read_deals", "build_digest"]),
    (NOTION_DATABASE, ("notion.search_pages", "notion.query_database"),
     ["search_database", "resolve_database", "query_database", "build_digest"]),
    (SLACK_THREADS, ("slack.find_channels", "slack.conversation_history"),
     ["find_channel", "resolve_channel", "read_history", "build_digest"]),
    (SHEETS_QUALITY, ("google_drive.find_files", "google_sheets.get_values"),
     ["find_spreadsheet", "resolve_spreadsheet", "read_values", "build_report"]),
])
def test_additional_common_families_compile_without_provider_ids(
    tmp_path, request_text, operations, step_ids,
):
    assert common_vertical_required_operations(request_text) == operations
    plan = _plan(tmp_path, request_text)
    assert [step.step_id for step in plan.logical.steps] == step_ids
    assert common_vertical_missing_values(request_text) == ()
    assert common_vertical_mini_software_spec(request_text) is not None


def test_human_channel_name_is_resolved_instead_of_requesting_provider_id(tmp_path):
    plan = _plan(tmp_path, SLACK)
    assert plan.logical.steps[0].inputs["query"] == "alerts-test"
    assert plan.logical.steps[-1].inputs["channel"] == {
        "$ref": {"step": "format_alert", "path": ("channel_id",)},
    }
    missing = common_vertical_missing_values(
        "Recherche dans Slack les messages contenant incident critique et envoie une alerte."
    )
    assert {row["key"] for row in missing} == {"slack_channel"}


@pytest.mark.parametrize(("request_text", "expected"), [
    ("Surveille Slack chaque heure pour les messages avec les mots panne production et publie une alerte dans #ops.",
     ("slack.find_channels", "slack.search_messages", "slack.send_message")),
    ("Dans Slack, trouve les messages contenant erreur paiement et alerte le canal incidents.",
     ("slack.find_channels", "slack.search_messages", "slack.send_message")),
    ("Chaque heure, détecte sur Slack les messages avec timeout API et notifie #support.",
     ("slack.find_channels", "slack.search_messages", "slack.send_message")),
    ("Tous les matins, récapitule dans Slack #direction les pages Notion changées la veille.",
     ("notion.search_pages", "slack.find_channels", "slack.send_message")),
    ("Envoie sur Slack canal veille un digest des documents Notion édités hier.",
     ("notion.search_pages", "slack.find_channels", "slack.send_message")),
    ("Chaque jour, résume dans Slack canal general ce qui a changé dans Notion hier.",
     ("notion.search_pages", "slack.find_channels", "slack.send_message")),
    ("Crée un tableau quotidien des sociétés HubSpot sans site web, avec leurs contacts.",
     ("hubspot.list_companies", "hubspot.list_contacts")),
    ("Liste les compagnies sans nom de domaine dans HubSpot et associe leurs contacts dans un rapport.",
     ("hubspot.list_companies", "hubspot.list_contacts")),
    ("Rapport HubSpot des organisations sans domaine et de leurs contacts.",
     ("hubspot.list_companies", "hubspot.list_contacts")),
])
def test_development_paraphrases_keep_the_same_certified_family(request_text, expected):
    assert common_vertical_required_operations(request_text) == expected


@pytest.mark.parametrize(("request_text", "channel"), [
    ("Surveille Slack pour les messages avec panne et publie une alerte dans #ops.", "ops"),
    ("Recherche les messages Slack contenant panne puis alerte le canal incidents.", "incidents"),
])
def test_channel_labels_are_extracted_from_common_human_forms(tmp_path, request_text, channel):
    plan = _plan(tmp_path, request_text)
    assert plan.logical.steps[0].inputs["query"] == channel


def test_certified_transformations_produce_bounded_business_outputs():
    slack = _run_code(FORMAT_SLACK_ALERT, {
        "channel_name": "alerts-test",
        "channels": {"data": {"channels": [{"id": "C123", "name": "alerts-test"}]}},
        "messages": {"data": {"matches": [{"text": "incident critique API"}]}},
    })
    assert slack == {
        "channel_id": "C123", "count": 1,
        "markdown_text": "Alerte Slack — 1 message(s) correspondant(s)\n• incident critique API",
    }
    yesterday = (datetime.now(timezone.utc) - timedelta(days=1)).replace(
        hour=12, minute=0, second=0, microsecond=0,
    ).isoformat()
    notion = _run_code(FORMAT_NOTION_DIGEST, {
        "channel_name": "reports-test",
        "channels": {"channels": [{"id": "C456", "name": "reports-test"}]},
        "pages": {"results": [{
            "title": "Roadmap", "url": "https://notion.test/roadmap",
            "last_edited_time": yesterday,
        }]},
    })
    assert notion["channel_id"] == "C456"
    assert notion["count"] == 1
    report = _run_code(BUILD_COMPANY_REPORT, {
        "companies": {"results": [{
            "id": "company-1", "properties": {"name": "Sans Site", "domain": ""},
        }]},
        "contacts": {"results": [{
            "id": "contact-1", "properties": {"firstname": "Ada", "email": "a@test"},
            "associations": {"companies": {"results": [{"id": "company-1"}]}},
        }]},
    })
    assert report["company_count"] == 1
    assert report["contact_count"] == 1
    assert report["rows"][0]["contact_id"] == "contact-1"
    assert report["rows"][0]["row_id"] == "company-1:contact-1"


def test_hubspot_report_declares_a_bounded_dashboard():
    spec = common_vertical_mini_software_spec(HUBSPOT)
    assert spec is not None
    assert spec["tables"][0]["source_step"] == "build_report"
    assert spec["tables"][0]["source_path"] == ["rows"]
    assert [view["type"] for view in spec["views"]] == ["metric", "table"]
    assert common_vertical_mini_software_spec(SLACK) is None


def test_hubspot_dashboard_compiles_only_against_the_certified_read_step(tmp_path):
    planned = _plan(tmp_path, HUBSPOT)
    automation = ManagedProviderCompiler(
        _catalog(tmp_path), ManagedCompileContext("composio", {"hubspot": "owned-hubspot"}),
    ).compile(planned.logical, trigger=planned.trigger)
    compiled = compile_mini_software(
        MiniSoftwareSpec.from_dict(common_vertical_mini_software_spec(HUBSPOT)), automation,
    )
    assert compiled["tables"][0]["source_step"] == "build_report"
    assert compiled["runtime_ready"] is False


class _Provider:
    def effect_for_action(self, key, version):
        return "write" if key == "slack.send_message" else "read"

    def action_is_idempotent(self, key, version):
        return False

    def action_delivery_semantics(self, key, version):
        return "at_most_once" if key == "slack.send_message" else None

    def execute_action(self, workspace, key, version, account, inputs):
        if key == "slack.find_channels":
            return {"channels": [{"id": "C123", "name": inputs["query"]}]}
        if key == "slack.search_messages":
            return {"matches": [{"text": "incident critique"}]}
        raise AssertionError("a sandbox must capture the write")


class _Code:
    def effect_for_code(self, runtime, version):
        return "read"

    def execute_code(self, workspace, runtime, version, source, inputs):
        return _run_code(source, dict(inputs))


def test_slack_family_reads_real_shapes_and_captures_write(tmp_path):
    planned = _plan(tmp_path, SLACK)
    automation = ManagedProviderCompiler(
        _catalog(tmp_path), ManagedCompileContext("composio", {"slack": "owned-slack"}),
    ).compile(planned.logical, trigger=planned.trigger)
    result = ManagedGraphExecutor(
        {"composio": _Provider(), "isolated_code": _Code()},
        workspace_id="workspace-a", automation_id="slack-alert",
        mode=ExecutionMode.SANDBOX,
    ).execute(automation)
    assert result.status == "succeeded"
    assert [row.status for row in result.steps] == [
        "succeeded", "succeeded", "succeeded", "captured",
    ]
