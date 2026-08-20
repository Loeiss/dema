from __future__ import annotations

import json
import pathlib
import sys
from types import SimpleNamespace

import pytest


ROOT = pathlib.Path(__file__).parent.parent
sys.path.insert(0, str(ROOT / "site"))

import server  # noqa: E402
from eval.action_candidate_planner import CandidateAction  # noqa: E402
from eval.action_catalog_sync import _schema_hash  # noqa: E402
from automation_ir import Effect  # noqa: E402
from eval.managed_action_catalog import (ManagedActionCatalog,  # noqa: E402
                                         ManagedActionContract)
from action_certification_store import ActionCertificationStore  # noqa: E402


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


def test_certified_apps_stay_discoverable_when_candidate_catalog_is_absent(
    monkeypatch,
) -> None:
    catalog = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="gmail.send_email", app="gmail",
        component_key="gmail.send", component_version="1.0.0",
        provider_action="GMAIL_SEND_EMAIL", provider_version="20260814_00",
        effect=Effect.WRITE,
        allowed_inputs=frozenset({"recipient_email", "subject", "body"}),
        required_inputs=frozenset({"recipient_email", "subject", "body"}),
    )])
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: catalog)
    monkeypatch.setattr(
        server, "_action_candidate_catalog",
        lambda: (_ for _ in ()).throw(server.CandidateCatalogError("absent")),
    )

    apps, unsupported = server._managed_request_apps("Envoie un email avec Gmail")

    assert apps == {"gmail"}
    assert unsupported == set()


def test_candidate_catalog_status_is_secret_free(monkeypatch) -> None:
    monkeypatch.setattr(
        server, "_action_candidate_catalog",
        lambda: (_ for _ in ()).throw(server.CandidateCatalogError("private path")),
    )
    assert server._action_candidate_catalog_status() == {
        "ready": False,
        "candidate_count": 0,
        "diagnostic_code": "candidate_catalog_unavailable",
    }


def test_candidate_and_managed_google_slugs_share_one_connection_bucket() -> None:
    assert server._canonical_managed_app("googlesheets") == "google_sheets"
    assert server._canonical_managed_app("google_sheets") == "google_sheets"
    assert server._canonical_managed_app("google_drive") == "googledrive"


def test_job_status_contract_exposes_capability_diagnostics() -> None:
    required = {
        "managed_stage", "candidate_catalog_ready", "capability_diagnostic_code",
        "required_apps", "certified_operations", "candidate_actions",
        "missing_capabilities", "missing_connections", "managed_failure_category",
    }
    assert required <= set(server._JOB_STATUS_FIELDS)


def test_explicit_site_webhook_is_bound_to_certified_fluxo_trigger() -> None:
    payload = {
        "applicable": True, "name": "Lead",
        "trigger": {"kind": "event", "config": {
            "provider": "composio", "operation": "webhook.received", "config": {},
        }},
        "steps": [], "mini_software": None,
    }
    normalized = server._canonicalize_managed_plan_trigger(
        payload, "Quand le formulaire de mon site envoie un webhook, traite le lead",
    )
    assert normalized["trigger"] == {
        "kind": "event", "config": {
            "provider": "fluxo", "operation": "fluxo.public_webhook", "config": {},
        },
    }
    assert payload["trigger"]["config"]["provider"] == "composio"


def test_synthetic_webhook_lead_family_uses_only_certified_writes(monkeypatch) -> None:
    catalog = ManagedActionCatalog([
        ManagedActionContract(
            provider="composio", operation="google_sheets.append_values",
            app="google_sheets", component_key="sheets.append",
            component_version="1.0.0", provider_action="SHEETS_APPEND",
            provider_version="20260814_00", effect=Effect.WRITE,
            allowed_inputs=frozenset({
                "spreadsheetId", "range", "valueInputOption", "values",
            }),
            required_inputs=frozenset({
                "spreadsheetId", "range", "valueInputOption", "values",
            }), delivery_semantics="idempotent",
        ),
        ManagedActionContract(
            provider="composio", operation="gmail.send_email", app="gmail",
            component_key="gmail.send", component_version="1.0.0",
            provider_action="GMAIL_SEND", provider_version="20260814_00",
            effect=Effect.WRITE,
            allowed_inputs=frozenset({"recipient_email", "subject", "body"}),
            required_inputs=frozenset({"recipient_email", "subject", "body"}),
            delivery_semantics="at_most_once",
        ),
    ])
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: catalog)
    result = server._deterministic_synthetic_webhook_lead_plan(
        "composio", ("google_sheets.append_values", "gmail.send_email"),
        "benchmark-lead", request_text=(
            "Quand le formulaire de mon site envoie un webhook, ajoute une ligne "
            "dans mon Google Sheet « Leads 2026 » et envoie un email Gmail à "
            "test@example.invalid."
        ),
    )
    assert result is not None
    payload, prepared = result
    assert [step.operation for step in prepared.logical.steps] == [
        "google_sheets.append_values", "gmail.send_email",
    ]
    assert prepared.trigger.config["operation"] == "fluxo.public_webhook"
    assert payload["steps"][0]["inputs"]["spreadsheetId"].startswith("benchmark-")
    assert payload["steps"][1]["inputs"]["recipient_email"] == "test@example.invalid"


def test_certified_simple_read_assembles_without_another_model_call(monkeypatch) -> None:
    catalog = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="linear.list_issues", app="linear",
        component_key="linear.list_issues", component_version="1.0.0",
        provider_action="LINEAR_LIST_ISSUES", provider_version="20260814_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )])
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: catalog)
    monkeypatch.setattr(server, "_managed_request_apps", lambda _text: ({"linear"}, set()))
    result = server._deterministic_certified_read_plan(
        "composio", ["linear.list_issues"], "build-read",
        request_text="Liste mes issues Linear toutes les 30 minutes.",
    )
    assert result is not None
    payload, prepared = result
    assert payload["steps"] == [{
        "step_id": "read", "operation": "linear.list_issues",
        "inputs": {}, "depends_on": [],
    }]
    assert prepared.logical.steps[0].operation == "linear.list_issues"


@pytest.mark.parametrize("prompt_text,operations", [
    ("Envoie mes issues Linear dans Slack.", ["linear.list_issues"]),
    ("Liste mes issues Linear et mes dépôts GitHub.", ["linear.list_issues"]),
])
def test_deterministic_read_never_replaces_a_multi_app_or_effectful_plan(
    monkeypatch, prompt_text, operations,
) -> None:
    catalog = ManagedActionCatalog([ManagedActionContract(
        provider="composio", operation="linear.list_issues", app="linear",
        component_key="linear.list_issues", component_version="1.0.0",
        provider_action="LINEAR_LIST_ISSUES", provider_version="20260814_00",
        effect=Effect.READ, allowed_inputs=frozenset(), required_inputs=frozenset(),
    )])
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: catalog)
    apps = {"linear", "slack"} if "Slack" in prompt_text else {"linear", "github"}
    monkeypatch.setattr(server, "_managed_request_apps", lambda _text: (apps, set()))
    assert server._deterministic_certified_read_plan(
        "composio", operations, "build-read", request_text=prompt_text,
    ) is None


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


def test_singular_application_name_resolves_plural_provider_slug() -> None:
    apps, unsupported = server._managed_request_apps(
        "Mets à jour mon Google Sheet sans doublon."
    )
    assert apps == {"google_sheets"}
    assert unsupported == set()


def test_selected_resource_label_is_bound_to_private_id_before_plan_validation(
    monkeypatch,
) -> None:
    contract = SimpleNamespace(
        app="slack", allowed_inputs=frozenset({"channel", "text"}),
        required_inputs=frozenset({"channel", "text"}), required_any_of=(),
    )
    monkeypatch.setattr(
        server, "_managed_action_catalog",
        lambda: SimpleNamespace(require_operation=lambda *_args: contract),
    )
    monkeypatch.setattr(server, "_managed_private_resource_bindings", lambda *_args: ({
        "app": "slack", "type": "channel", "label": "fluxo-certification",
        "identifier": "C-private", "identifier_key": "id",
        "source_operation": "slack.list_channels",
    },))
    payload = {
        "applicable": True, "name": "Test",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
        "steps": [{"step_id": "send", "operation": "slack.send_message",
                   "inputs": {"channel": "fluxo-certification", "text": "Résumé"},
                   "depends_on": []}], "mini_software": None,
    }

    resolved = server._resolve_managed_resource_inputs(
        "workspace-a", "composio", payload,
        "Publie dans fluxo-certification",
    )

    assert resolved["steps"][0]["inputs"]["channel"] == "C-private"
    assert payload["steps"][0]["inputs"]["channel"] == "fluxo-certification"


def test_ambiguous_unselected_resources_are_not_guessed(monkeypatch) -> None:
    contract = SimpleNamespace(
        app="slack", allowed_inputs=frozenset({"channel"}),
        required_inputs=frozenset({"channel"}), required_any_of=(),
    )
    monkeypatch.setattr(
        server, "_managed_action_catalog",
        lambda: SimpleNamespace(require_operation=lambda *_args: contract),
    )
    monkeypatch.setattr(server, "_managed_private_resource_bindings", lambda *_args: (
        {"app": "slack", "type": "channel", "label": "commercial", "identifier": "C1"},
        {"app": "slack", "type": "channel", "label": "support", "identifier": "C2"},
    ))
    payload = {
        "applicable": True, "name": "Test",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 300}},
        "steps": [{"step_id": "send", "operation": "slack.send_message",
                   "inputs": {}, "depends_on": []}], "mini_software": None,
    }

    resolved = server._resolve_managed_resource_inputs(
        "workspace-a", "composio", payload, "Publie dans un canal Slack",
    )

    assert resolved["steps"][0]["inputs"] == {}


def test_cached_sheets_preflight_restores_drive_discovery_companion(monkeypatch) -> None:
    captured = {}

    def snapshot(_workspace, _provider, apps):
        captured["apps"] = set(apps)
        return []

    monkeypatch.setattr(server, "_managed_connection_snapshot", snapshot)
    server._managed_intake_preflight(
        "workspace-test", "Utilise Google Sheets", "", "composio",
        required_apps={"google_sheets"},
    )
    assert captured["apps"] == {"google_sheets", "googledrive"}


def test_narrow_recipe_is_not_selected_for_a_larger_multi_app_request() -> None:
    request = (
        "Lis les contacts HubSpot, cherche leurs échanges Gmail sans réponse, "
        "prépare un brouillon, mets à jour Google Sheets, publie dans Slack et "
        "crée une entrée Notion."
    )
    assert server._complete_common_vertical_operations(request, "composio") is None


def test_narrow_recipe_remains_when_it_covers_the_whole_request() -> None:
    request = (
        "Chaque matin, trouve les fils Gmail sans réponse depuis deux jours et "
        "prépare un brouillon de relance."
    )
    assert server._complete_common_vertical_operations(request, "composio") == (
        "gmail.get_profile", "gmail.list_threads", "gmail.fetch_thread",
        "gmail.create_draft",
    )


def test_complex_crm_plan_gets_write_discovery_and_worker_guarantees() -> None:
    redundant_sheet_candidate = CandidateAction(
        provider="composio", app="googlesheets",
        action="GOOGLESHEETS_SEARCH_SPREADSHEETS", version="20260812_00",
        name="Search spreadsheets", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    )
    selected = server._complete_managed_capability_selection(
        "Récupère les contacts HubSpot, ajoute ou met à jour Google Sheets sans "
        "doublon, crée un brouillon Gmail, publie le résumé et le bilan dans "
        "Slack puis crée une entrée Notion. Reprend après interruption.",
        "composio",
        {
            "covered": False,
            "certified_operations": ["hubspot.list_contacts"],
            "candidate_actions": (redundant_sheet_candidate,),
            "internal_capabilities": ["compute.transform"],
            "missing_capabilities": [
                "Mettre à jour Google Sheets sans doublon",
                "Reprise après interruption avec état persistant",
            ],
        },
    )
    assert selected["covered"] is True
    assert selected["missing_capabilities"] == []
    assert selected["candidate_actions"] == ()
    assert set(selected["certified_operations"]) >= {
        "hubspot.list_contacts", "google_sheets.upsert_rows",
        "google_sheets.get_values",
        "gmail.get_profile", "gmail.fetch_emails", "gmail.create_draft",
        "slack.find_channels", "slack.send_message",
        "notion.search_pages", "notion.create_page",
    }


def test_complex_crm_companions_accept_imperative_singular_sheet_wording() -> None:
    selected = server._complete_managed_capability_selection(
        "Mets à jour mon Google Sheet sans doublon.",
        "composio",
        {
            "covered": True,
            "certified_operations": [],
            "candidate_actions": (),
            "internal_capabilities": ["compute.transform"],
            "missing_capabilities": [],
        },
    )
    assert set(selected["certified_operations"]) >= {
        "google_sheets.get_values", "google_sheets.upsert_rows",
    }


def test_contact_form_path_prefers_global_send_and_append_contracts(monkeypatch) -> None:
    catalog = ManagedActionCatalog([
        ManagedActionContract(
            provider="composio", operation="gmail.send_email", app="gmail",
            component_key="gmail.send_email", component_version="1.0.0",
            provider_action="GMAIL_SEND_EMAIL", provider_version="20260820_00",
            effect=Effect.WRITE, allowed_inputs=frozenset({"to", "subject", "body"}),
            required_inputs=frozenset({"to", "subject", "body"}),
            delivery_semantics="at_most_once",
        ),
        ManagedActionContract(
            provider="composio", operation="google_sheets.append_values",
            app="google_sheets", component_key="google_sheets.append_values",
            component_version="1.0.0", provider_action="GOOGLESHEETS_APPEND_VALUES",
            provider_version="20260820_00", effect=Effect.WRITE,
            allowed_inputs=frozenset({"values"}), required_inputs=frozenset({"values"}),
            delivery_semantics="at_most_once",
        ),
    ])
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: catalog)
    monkeypatch.setattr(
        server, "_managed_request_apps",
        lambda _text: ({"gmail", "google_sheets"}, set()),
    )
    draft = CandidateAction(
        provider="composio", app="gmail", action="GMAIL_SEND_DRAFT",
        version="20260820_00", name="Send draft", effect="write",
        status="quarantined_write", sandbox_read_eligible=False,
        managed_auth_available=True, required_inputs=("to",),
    )
    selected = server._complete_managed_capability_selection(
        "Ajoute une ligne dans mon Google Sheet et envoie un email de bienvenue Gmail.",
        "composio",
        {
            "covered": True, "certified_operations": [],
            "candidate_actions": (draft,), "internal_capabilities": [],
            "missing_capabilities": [],
        },
    )
    assert set(selected["certified_operations"]) == {
        "gmail.send_email", "google_sheets.append_values",
    }
    assert selected["candidate_actions"] == ()


def test_redundant_cross_app_read_candidate_does_not_block_build() -> None:
    candidate = CandidateAction(
        provider="composio", app="hubspot", action="HUBSPOT_LIST_EMAILS",
        version="20260721_00", name="List emails", effect="read",
        status="needs_effect_review", sandbox_read_eligible=False,
        managed_auth_available=True, required_inputs=(),
    )
    selected = server._complete_managed_capability_selection(
        "Lis les contacts HubSpot puis cherche leurs emails dans Gmail.",
        "composio",
        {
            "covered": True,
            "certified_operations": ["hubspot.list_contacts", "gmail.fetch_emails"],
            "candidate_actions": (candidate,),
            "internal_capabilities": [], "missing_capabilities": [],
        },
    )
    assert selected["candidate_actions"] == ()


def test_explicit_cross_app_read_candidate_is_preserved() -> None:
    candidate = CandidateAction(
        provider="composio", app="hubspot", action="HUBSPOT_LIST_EMAILS",
        version="20260721_00", name="List emails", effect="read",
        status="needs_effect_review", sandbox_read_eligible=False,
        managed_auth_available=True, required_inputs=(),
    )
    selected = server._complete_managed_capability_selection(
        "Compare les emails HubSpot avec les emails Gmail.",
        "composio",
        {
            "covered": True,
            "certified_operations": ["gmail.fetch_emails"],
            "candidate_actions": (candidate,),
            "internal_capabilities": [], "missing_capabilities": [],
        },
    )
    assert selected["candidate_actions"] == (candidate,)


def test_unassigned_candidate_read_is_not_silently_discarded() -> None:
    candidate = CandidateAction(
        provider="composio", app="hubspot", action="HUBSPOT_LIST_EMAILS",
        version="20260721_00", name="List emails", effect="read",
        status="needs_effect_review", sandbox_read_eligible=False,
        managed_auth_available=True, required_inputs=(),
    )
    selected = server._complete_managed_capability_selection(
        "Analyse HubSpot et les emails récents du compte.",
        "composio",
        {
            "covered": True,
            "certified_operations": ["gmail.fetch_emails"],
            "candidate_actions": (candidate,),
            "internal_capabilities": [], "missing_capabilities": [],
        },
    )
    assert selected["candidate_actions"] == (candidate,)


def test_managed_plan_cascade_repairs_after_strict_validation_failure(monkeypatch) -> None:
    invalid = {
        "applicable": True,
        "name": "Premier essai",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "bad", "operation": "data.project_table",
            "inputs": {"items": [], "columns": "incorrect"}, "depends_on": [],
        }],
        "mini_software": None,
    }
    valid = {
        "applicable": True,
        "name": "Deuxième essai",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "wait", "operation": "flow.wait",
            "inputs": {"seconds": 1}, "depends_on": [],
        }],
        "mini_software": None,
    }
    responses = iter([json.dumps(invalid), json.dumps(valid)])
    prompts = []

    def generate(prompt, _model, *, cap, on_usage=None):
        del cap, on_usage
        prompts.append(prompt)
        return next(responses)

    monkeypatch.setattr(server, "_managed_planner_models", lambda _text: ("m1", "m2"))
    monkeypatch.setattr(server, "_gen_capped", generate)
    attempts = list(server._managed_prepared_attempts(
        "PLAN", "Chaque heure", "composio", "build-test", cap=120,
    ))
    assert attempts[0][1] is None
    assert attempts[0][2] == "schema_de_primitive"
    assert attempts[1][1] is not None
    assert "CORRECTION OBLIGATOIRE" in prompts[1]
    assert "data.project_table" in prompts[1]


def test_managed_plan_pins_compute_step_to_certified_runtime(monkeypatch) -> None:
    payload = {
        "applicable": True,
        "name": "Calcul",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 1800}},
        "steps": [{
            "step_id": "score", "operation": "compute.transform",
            "kind": "code", "runtime": "python", "runtime_version": "obsolete",
            "source": "import json\nprint(json.dumps({}))",
            "inputs": {}, "depends_on": [],
        }],
        "mini_software": None,
    }
    monkeypatch.setattr(
        server, "_certified_polyglot_runtimes", lambda: {"python": "3.12-reviewed"},
    )
    monkeypatch.setattr(server, "_managed_planner_models", lambda _text: ("m1",))
    monkeypatch.setattr(server, "_gen_capped", lambda *args, **kwargs: json.dumps(payload))
    attempt, prepared, issue = next(server._managed_prepared_attempts(
        "PLAN", "Calcule un score", "composio", "build-test", cap=120,
    ))
    assert issue is None
    assert prepared is not None
    assert attempt["steps"][0]["runtime_version"] == "3.12-reviewed"


def test_hierarchical_planning_locks_structure_before_value_binding(monkeypatch) -> None:
    operations = ["linear.list_issues"]
    hierarchy = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "blocks": [{
            "step_id": "issues", "block": "discover",
            "operation": "linear.list_issues", "objective": "Lire les issues",
            "depends_on": [],
        }],
    }
    bound = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "steps": [{
            "step_id": "issues", "operation": "linear.list_issues",
            "inputs": {"first": 10}, "depends_on": [],
        }], "mini_software": None,
    }
    prepared = object()
    monkeypatch.setattr(
        server, "_managed_json_attempts", lambda *args, **kwargs: iter([hierarchy]),
    )
    monkeypatch.setattr(
        server, "_managed_prepared_attempts",
        lambda *args, **kwargs: iter([(bound, prepared, None)]),
    )
    attempts = list(server._managed_planning_attempts(
        "STRICT", "Lis Linear", "", "composio", "build-hierarchy",
        validated_operations=operations, validated_internal_capabilities=[], cap=120,
    ))
    assert attempts == [(bound, prepared, None)]


def test_hierarchical_planning_rejects_binder_structure_change(monkeypatch) -> None:
    hierarchy = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "blocks": [{
            "step_id": "issues", "block": "discover",
            "operation": "linear.list_issues", "objective": "Lire les issues",
            "depends_on": [],
        }],
    }
    changed = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "steps": [{
            "step_id": "issues", "operation": "linear.list_teams",
            "inputs": {}, "depends_on": [],
        }], "mini_software": None,
    }
    monkeypatch.setattr(
        server, "_managed_json_attempts", lambda *args, **kwargs: iter([hierarchy]),
    )
    monkeypatch.setattr(
        server, "_managed_prepared_attempts",
        lambda *args, **kwargs: iter([(changed, object(), None)]),
    )
    attempt = next(server._managed_hierarchical_prepared_attempts(
        "STRICT", "Lis Linear", "", "composio", "build-hierarchy",
        validated_operations=["linear.list_issues"],
        validated_internal_capabilities=[], cap=120,
    ))
    assert attempt[1] is None
    assert attempt[2] == "hierarchie_modifiee"


def test_empty_hierarchical_refusal_falls_back_to_legacy_strict_planner(monkeypatch) -> None:
    hierarchy_refusal = {
        "applicable": False, "candidate_actions": [], "missing_values": [],
    }
    legacy = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "steps": [{"step_id": "issues", "operation": "linear.list_issues",
                   "inputs": {"first": 10}, "depends_on": []}],
        "mini_software": None,
    }
    prepared = object()
    monkeypatch.setattr(
        server, "_managed_hierarchical_prepared_attempts",
        lambda *args, **kwargs: iter([(hierarchy_refusal, None, None)]),
    )
    monkeypatch.setattr(
        server, "_managed_prepared_attempts",
        lambda *args, **kwargs: iter([(legacy, prepared, None)]),
    )
    attempts = list(server._managed_planning_attempts(
        "STRICT", "Lis Linear", "", "composio", "build-fallback",
        validated_operations=["linear.list_issues"],
        validated_internal_capabilities=[], cap=120,
    ))
    assert attempts[-1] == (legacy, prepared, None)


def test_hierarchical_missing_value_is_deferred_until_strict_fallback(monkeypatch) -> None:
    premature_question = {
        "applicable": False, "candidate_actions": [],
        "missing_values": [{"key": "channel_id", "question": "Quel canal ?"}],
    }
    legacy = {
        "applicable": True, "name": "Issues Linear",
        "trigger": {"kind": "schedule", "config": {"interval_seconds": 3600}},
        "steps": [{"step_id": "issues", "operation": "linear.list_issues",
                   "inputs": {"first": 10}, "depends_on": []}],
        "mini_software": None,
    }
    prepared = object()
    monkeypatch.setattr(
        server, "_managed_hierarchical_prepared_attempts",
        lambda *args, **kwargs: iter([(premature_question, None, None)]),
    )
    monkeypatch.setattr(
        server, "_managed_prepared_attempts",
        lambda *args, **kwargs: iter([(legacy, prepared, None)]),
    )
    attempts = list(server._managed_planning_attempts(
        "STRICT", "Lis Linear", "", "composio", "build-fallback",
        validated_operations=["linear.list_issues"],
        validated_internal_capabilities=[], cap=120,
    ))
    assert attempts == [
        (premature_question, None, None),
        (legacy, prepared, None),
    ]


def test_managed_failure_category_never_contains_raw_error() -> None:
    assert server._safe_managed_failure_category(
        server.ManagedPlannerError("private-customer-value")
    ) == "managed_planner"
    assert "private" not in server._safe_managed_failure_category(
        RuntimeError("private-customer-value")
    )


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
    assert result["candidate_actions"][0] == selected
    assert all(row.app == "asana" for row in result["candidate_actions"])
    if selected.required_inputs:
        assert any(not row.required_inputs for row in result["candidate_actions"][1:])
    assert result["covered"] is True


def test_capability_selector_recovers_from_candidate_outside_dynamic_shortlist(monkeypatch) -> None:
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
    result = server._select_managed_capabilities(
        "Liste mes tâches Asana", "Liste mes tâches Asana", "", "composio",
        candidate, {}, False,
    )
    assert result["candidate_actions"]
    assert all(row.app == "asana" for row in result["candidate_actions"])
    assert all(row.effect == "read" for row in result["candidate_actions"])
    assert all(row.action != "SLACK_DELETE_CHANNEL" for row in result["candidate_actions"])


def test_selector_auto_certifies_then_resumes_same_build(monkeypatch) -> None:
    selected = CandidateAction(
        provider="composio", app="asana", action="ASANA_LIST_TASKS",
        version="20260812_00", name="List tasks", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    )
    candidates = (selected,)
    selections = iter([
            {
                "covered": True, "certified_operations": [],
                "candidate_actions": (selected,),
            "internal_capabilities": [], "missing_capabilities": [],
        },
        {
            "covered": True, "certified_operations": ["asana.list_tasks"],
            "candidate_actions": [],
            "internal_capabilities": [], "missing_capabilities": [],
        },
    ])
    monkeypatch.setattr(
        server, "_select_managed_capabilities",
        lambda *args, **kwargs: next(selections),
    )
    calls = []
    monkeypatch.setattr(
        server, "_automatic_read_certification",
        lambda workspace, rows, maximum=8: (
            calls.append((workspace, tuple(rows), maximum))
            or {"attempted": 1, "certified": 1, "pending": []}
        ),
    )
    result, certification = server._select_and_certify_managed_capabilities(
        "workspace-a", "Liste mes tâches Asana", "Liste mes tâches Asana", "",
        "composio", candidates, {}, False,
    )
    assert result["candidate_actions"] == []
    assert result["certified_operations"] == ["asana.list_tasks"]
    assert certification == {"attempted": 1, "certified": 1, "pending": []}
    assert calls == [("workspace-a", (selected,), 8)]


def test_connection_first_preflight_exposes_no_account_identifier(monkeypatch) -> None:
    class AuthProvider:
        def list_accounts(self, workspace):
            return [{"id": "private-account", "app": "slack", "healthy": True}]

        def get_app(self, app):
            return {"label": "Slack", "auth_mode": "oauth"}

    monkeypatch.setattr(server, "_managed_auth_provider", lambda provider: AuthProvider())
    snapshot = server._managed_connection_snapshot(
        "workspace-a", "composio", {"slack"},
    )
    assert snapshot == [{
        "app": "slack", "label": "Slack", "provider": "composio",
        "connected": True, "ambiguous": False, "auth_mode": "oauth",
    }]
    assert "private-account" not in repr(snapshot)


def test_connection_snapshot_normalizes_provider_native_app_slugs(monkeypatch) -> None:
    class AuthProvider:
        def list_accounts(self, workspace):
            return [{
                "id": "private-account", "app": "googlesheets", "healthy": True,
                "dead": False, "disconnect_supported": True,
            }]

        def get_app(self, app):
            return {"label": "Google Sheets", "auth_mode": "oauth"}

    monkeypatch.setattr(server, "_managed_auth_provider", lambda provider: AuthProvider())
    snapshot = server._managed_connection_snapshot(
        "workspace-a", "composio", {"google_sheets"},
    )
    assert snapshot == [{
        "app": "google_sheets", "label": "Google Sheets", "provider": "composio",
        "connected": True, "ambiguous": False, "auth_mode": "oauth",
    }]


def test_connection_snapshot_accepts_native_catalog_app_slug(monkeypatch) -> None:
    class AuthProvider:
        def list_accounts(self, workspace):
            return [{
                "id": "private-account", "app": "googledrive", "healthy": True,
                "dead": False, "disconnect_supported": True,
            }]

        def get_app(self, app):
            return {"label": "Google Drive", "auth_mode": "oauth"}

    monkeypatch.setattr(server, "_managed_auth_provider", lambda provider: AuthProvider())
    snapshot = server._managed_connection_snapshot(
        "workspace-a", "composio", {"googledrive"},
    )
    assert snapshot[0]["connected"] is True


def test_intake_preflight_discovers_resources_only_after_all_connections(monkeypatch) -> None:
    capabilities = {"covered": True, "certified_operations": ["slack.list_channels"]}
    monkeypatch.setattr(
        server, "_managed_intake_apps",
        lambda *args, **kwargs: ({"slack"}, (), capabilities),
    )
    monkeypatch.setattr(
        server, "_managed_connection_snapshot",
        lambda *args, **kwargs: [{
            "app": "slack", "label": "Slack", "provider": "composio",
            "connected": True, "ambiguous": False, "auth_mode": "oauth",
        }],
    )
    monkeypatch.setattr(
        server, "_managed_discover_resources",
        lambda *args, **kwargs: [{
            "app": "slack", "type": "channel", "label": "commercial",
            "source_operation": "slack.list_channels",
        }],
    )
    result = server._managed_intake_preflight(
        "workspace-a", "Envoie un résumé dans Slack", "{}", "composio",
    )
    assert result["ready_for_questions"] is True
    assert result["required_apps"] == ["slack"]
    assert result["resources"][0]["label"] == "commercial"


def test_selector_stops_without_recursive_loop_when_no_read_is_certified(monkeypatch) -> None:
    selected = CandidateAction(
        provider="composio", app="asana", action="ASANA_LIST_TASKS",
        version="20260812_00", name="List tasks", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    )
    candidates = (selected,)
    selections = []

    def select(*args, **kwargs):
        selections.append(True)
        return {
            "covered": True, "certified_operations": [],
            "candidate_actions": (selected,),
            "internal_capabilities": [], "missing_capabilities": [],
        }

    monkeypatch.setattr(server, "_select_managed_capabilities", select)
    monkeypatch.setattr(
        server, "_automatic_read_certification",
        lambda *args, **kwargs: {
            "attempted": 0, "certified": 0,
            "pending": [{"candidate_id": selected.key, "state": "needs_read_fixture"}],
        },
    )
    result, certification = server._select_and_certify_managed_capabilities(
        "workspace-a", "Liste mes tâches Asana", "Liste mes tâches Asana", "",
        "composio", candidates, {}, False,
    )
    assert result["candidate_actions"] == (selected,)
    assert certification["certified"] == 0
    assert len(selections) == 1


def test_selector_recovers_safe_read_preflights_when_capability_model_fails(monkeypatch) -> None:
    selected = CandidateAction(
        provider="composio", app="asana", action="ASANA_LIST_TASKS",
        version="20260812_00", name="List tasks", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    )
    monkeypatch.setattr(
        server, "_managed_json_attempts", lambda *args, **kwargs: (),
    )
    monkeypatch.setattr(server, "_managed_action_catalog", lambda: ManagedActionCatalog())
    result = server._select_managed_capabilities(
        "Liste mes tâches Asana", "Liste mes tâches Asana", "", "composio",
        (selected,), {}, False,
    )
    assert result["candidate_actions"] == (selected,)
    assert result["certified_operations"] == []


def test_selector_bounds_total_real_read_attempts_across_resumes(monkeypatch) -> None:
    monkeypatch.setenv("FLUXO_AUTO_CERT_MAX_ACTIONS", "3")
    candidates = tuple(
        CandidateAction(
            provider="composio", app="asana", action=f"ASANA_READ_{index}",
            version="20260812_00", name=f"Read {index}", effect="read",
            status="read_sandbox_candidate", sandbox_read_eligible=True,
            managed_auth_available=True, required_inputs=(),
        ) for index in range(4)
    )
    current = {"index": 0}

    def select(*args, **kwargs):
        index = min(current["index"], 3)
        return {
            "covered": True, "certified_operations": [],
            "candidate_actions": (candidates[index],),
            "internal_capabilities": [], "missing_capabilities": [],
        }

    maxima = []

    def certify(workspace, rows, maximum=3):
        maxima.append(maximum)
        current["index"] += 1
        return {"attempted": 1, "certified": 1, "pending": []}

    monkeypatch.setattr(server, "_select_managed_capabilities", select)
    monkeypatch.setattr(server, "_automatic_read_certification", certify)

    class Queue:
        def enqueue(self, workspace, rows):
            return [{"candidate_id": row.key, "state": "needs_read_fixture"}
                    for row in rows]

    monkeypatch.setattr(server, "_action_certification_store", lambda: Queue())
    result, certification = server._select_and_certify_managed_capabilities(
        "workspace-a", "Asana", "Asana", "", "composio", candidates, {}, False,
    )
    assert certification["attempted"] == 3
    assert certification["certified"] == 3
    assert certification["pending"] == [{
        "candidate_id": candidates[3].key, "state": "needs_read_fixture",
    }]
    assert maxima == [3, 2, 1]
    assert result["candidate_actions"] == (candidates[3],)


def test_selector_adapts_certification_budget_from_environment(monkeypatch) -> None:
    selected = tuple(CandidateAction(
        provider="composio", app="asana", action=f"ASANA_LIST_TASKS_{index}",
        version="20260812_00", name=f"List tasks {index}", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    ) for index in range(4))
    selections = iter([
        *({"covered": True, "certified_operations": [],
           "candidate_actions": (row,), "internal_capabilities": [],
           "missing_capabilities": []} for row in selected),
        {"covered": True, "certified_operations": ["asana.list_tasks"],
         "candidate_actions": (), "internal_capabilities": [],
         "missing_capabilities": []},
    ])
    maxima: list[int] = []
    monkeypatch.setenv("FLUXO_AUTO_CERT_MAX_ACTIONS", "11")
    monkeypatch.setattr(
        server, "_select_managed_capabilities", lambda *args, **kwargs: next(selections),
    )
    monkeypatch.setattr(
        server, "_automatic_read_certification",
        lambda workspace, rows, maximum=8: (
            maxima.append(maximum)
            or {"attempted": 1, "certified": 1, "pending": []}
        ),
    )
    result, certification = server._select_and_certify_managed_capabilities(
        "workspace-a", "Liste mes tâches Asana", "Liste mes tâches Asana", "",
        "composio", selected, {}, False,
    )
    assert result["certified_operations"] == ["asana.list_tasks"]
    assert certification["certified"] == 4
    assert maxima == [11, 10, 9, 8]


def test_queue_to_schema_read_promotion_hot_reload_needs_no_customer_data(tmp_path, monkeypatch) -> None:
    inputs = [{"name": "pageSize", "type": "integer", "required": False}]
    outputs = [{"name": "items", "type": "array", "required": True}]
    candidate_path = tmp_path / "candidates.json"
    candidate_path.write_text(json.dumps({
        "schema_version": "1.0",
        "authority": "candidate_only_reviewed_manifest_grants_execution",
        "candidates": [{
            "provider": "composio", "app": "asana",
            "action": "ASANA_LIST_TASKS", "version": "20260812_00",
            "name": "List tasks", "effect": "read",
            "status": "read_sandbox_candidate", "sandbox_read_eligible": True,
            "managed_auth_available": True, "inputs": inputs, "outputs": outputs,
            "schema_hash": _schema_hash(inputs, outputs),
        }],
    }))
    candidate_path.chmod(0o600)
    managed_path = tmp_path / "managed.json"
    managed_path.write_text("[]")
    managed_path.chmod(0o600)
    queue = ActionCertificationStore({
        "FLUXO_ACTION_CERTIFICATION_DB": str(tmp_path / "queue.sqlite3"),
    })
    calls = []

    class Provider:
        def __init__(self, catalog):
            self.catalog = catalog

        def list_accounts(self, workspace, app):
            return [{"id": "opaque-account", "healthy": True, "app": app}]

        def inspect_candidate_read(self, app, action, version):
            return {
                "app": app, "action": action, "version": version,
                "effect": "read", "strict_read": True,
                "inputs": inputs, "outputs": outputs,
                "schema_hash": _schema_hash(inputs, outputs),
            }

        def execute_action(self, workspace, key, version, account, values):
            calls.append((workspace, key, account, values))
            return {"items": [{"private_customer_value": "must-not-persist"}]}

    monkeypatch.setenv("FLUXO_ACTION_CANDIDATE_CATALOG", str(candidate_path))
    monkeypatch.setenv("FLUXO_MANAGED_ACTION_CATALOG", str(managed_path))
    monkeypatch.setattr(server, "_ACTION_CERTIFICATION_STORE", queue)
    monkeypatch.setattr(server, "_MANAGED_ACTION_CATALOG", ManagedActionCatalog())
    monkeypatch.setattr(server, "_COMPOSIO_PROVIDER", None)
    monkeypatch.setattr(
        server.ComposioProvider, "from_env",
        classmethod(lambda cls, **kwargs: Provider(kwargs["catalog"])),
    )
    candidate = CandidateAction(
        provider="composio", app="asana", action="ASANA_LIST_TASKS",
        version="20260812_00", name="List tasks", effect="read",
        status="read_sandbox_candidate", sandbox_read_eligible=True,
        managed_auth_available=True, required_inputs=(),
    )
    result = server._automatic_read_certification(
        "workspace-a", (candidate,), maximum=1,
    )
    assert result["attempted"] == 1 and result["certified"] == 1
    assert result["pending"][0]["state"] == "certified_read"
    assert calls == []
    assert server._managed_action_catalog().require_operation(
        "composio", "asana.list_tasks",
    ).provider_action == "ASANA_LIST_TASKS"
    assert "must-not-persist" not in managed_path.read_text()
    assert b"must-not-persist" not in (tmp_path / "queue.sqlite3").read_bytes()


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
