#!/usr/bin/env python3
"""Run the real planning model against representative candidate workflows.

The benchmark never executes a discovered action.  It verifies that the model
either builds entirely from the reviewed manifest or names exact candidates
from its bounded shortlist, ready for the separate certification queue.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import pathlib
import tempfile
from typing import Any

try:
    from .action_candidate_planner import (CandidateActionCatalog,
                                            capability_review_status,
                                            capability_selection_prompt,
                                            detects_pure_compute_request,
                                            parse_capability_selection)
    from .harness import extract_json, gen_openrouter
    from .managed_action_catalog import ManagedActionCatalog
    from .managed_planner import parse_logical_plan, parse_missing_values, planner_prompt
    from .vertical_called_contacts import (build_called_contacts_plan,
                                            called_contacts_planner_instruction,
                                            called_contacts_required_operations,
                                            detects_called_contacts_vertical)
    from .vertical_email_journal import (build_email_journal_plan,
                                         detects_email_journal_vertical,
                                         email_journal_required_operations,
                                         email_journal_planner_instruction)
    from .polyglot_runtime import Language, REVIEWED_RUNTIMES
    from .vertical_common_managed import (build_common_vertical_plan,
                                           common_vertical_required_operations)
except ImportError:  # pragma: no cover
    from action_candidate_planner import (CandidateActionCatalog,
                                           capability_review_status,
                                           capability_selection_prompt,
                                           detects_pure_compute_request,
                                           parse_capability_selection)
    from harness import extract_json, gen_openrouter
    from managed_action_catalog import ManagedActionCatalog
    from managed_planner import parse_logical_plan, parse_missing_values, planner_prompt
    from vertical_called_contacts import (build_called_contacts_plan,
                                           called_contacts_planner_instruction,
                                           called_contacts_required_operations,
                                           detects_called_contacts_vertical)
    from vertical_email_journal import (build_email_journal_plan,
                                        detects_email_journal_vertical,
                                        email_journal_required_operations,
                                        email_journal_planner_instruction)
    from polyglot_runtime import Language, REVIEWED_RUNTIMES
    from vertical_common_managed import (build_common_vertical_plan,
                                          common_vertical_required_operations)


ROOT = pathlib.Path(__file__).resolve().parent.parent
@dataclass(frozen=True)
class BenchmarkCase:
    """One authored development case, never an unseen marketing holdout."""

    case_id: str
    stratum: str
    family: str
    request: str
    answers: str


WORKFLOWS = (
    # Core certified paths: variations should compile without widening authority.
    BenchmarkCase("crm_digest", "certified_core", "crm_sync", "Toutes les 30 minutes, cherche dans HubSpot les contacts appelés, ajoute les nouveaux dans Google Sheets puis envoie un récapitulatif Gmail.", "Feuille de test test-sheet, onglet Contacts, destinataire test@example.test."),
    BenchmarkCase("slack_alert", "certified_core", "team_alert", "Chaque heure, recherche dans Slack les messages contenant incident critique puis envoie une alerte structurée.", "Canal d'alerte alerts-test."),
    BenchmarkCase("notion_watch", "certified_core", "knowledge_digest", "Chaque matin, liste les pages Notion modifiées hier et envoie un résumé dans Slack.", "Canal Slack reports-test."),
    BenchmarkCase("gmail_journal", "certified_core", "email_journal", "Toutes les heures, journalise les emails Gmail correspondant à la requête is:important dans Google Sheets.", "Feuille de test test-sheet, onglet Emails."),
    BenchmarkCase("crm_enrichment", "certified_core", "crm_report", "Chaque jour, cherche les entreprises HubSpot sans domaine et récupère leurs contacts pour un rapport.", "Rapport en lecture seule, limite 50."),
    BenchmarkCase("gmail_draft_review", "certified_core", "email_assistance", "Chaque matin, trouve les fils Gmail sans réponse depuis deux jours et prépare un brouillon de relance pour chacun.", "Libellé test uniquement, aucun envoi automatique."),
    BenchmarkCase("hubspot_deal_digest", "certified_core", "crm_report", "Chaque soir, liste les transactions HubSpot encore ouvertes et prépare un résumé par étape.", "Pipeline de test, lecture seule, limite 100."),
    BenchmarkCase("notion_database_digest", "certified_core", "knowledge_digest", "Chaque lundi, interroge la base Notion Projets et résume les lignes dont le statut est Bloqué.", "Base de test à sélectionner, aucune modification."),
    BenchmarkCase("slack_thread_digest", "certified_core", "team_digest", "Toutes les deux heures, récupère les nouveaux fils du canal Slack support et résume les conversations sans réponse.", "Canal support-test, lecture seule."),
    BenchmarkCase("sheets_quality_report", "certified_core", "data_quality", "Chaque nuit, lis l'onglet Commandes de Google Sheets, compte les lignes sans email et prépare un rapport.", "Feuille test-sheet, onglet Commandes, aucune écriture."),

    # Long-tail discovery: selection is allowed, execution remains quarantined.
    BenchmarkCase("airtable_inventory", "long_tail_candidate", "records", "Chaque matin, liste les enregistrements de ma table Airtable Prospects et prépare un résumé des nouveaux éléments.", "Base et table de test à choisir après connexion."),
    BenchmarkCase("github_issue_watch", "long_tail_candidate", "engineering", "Toutes les heures, liste les issues ouvertes du dépôt GitHub de l'équipe et prépare une synthèse des nouvelles priorités.", "Dépôt de test à préciser au déploiement."),
    BenchmarkCase("dropbox_document_search", "long_tail_candidate", "documents", "Chaque soir, recherche dans Dropbox les nouveaux fichiers PDF du dossier Contrats et prépare leur inventaire.", "Dossier de test à sélectionner après connexion."),
    BenchmarkCase("trello_board_review", "long_tail_candidate", "project_management", "Chaque matin, liste les cartes ouvertes du tableau Trello Opérations et résume celles qui sont en retard.", "Tableau de test à sélectionner après connexion."),
    BenchmarkCase("stripe_payment_report", "long_tail_candidate", "payments", "Chaque jour, liste les paiements Stripe récents et prépare un rapport en lecture seule des échecs.", "Compte Stripe de test uniquement, aucune écriture."),
    BenchmarkCase("asana_overdue_tasks", "long_tail_candidate", "project_management", "Chaque matin, liste les tâches Asana en retard dans le projet Lancement et prépare un résumé par responsable.", "Projet de test à sélectionner après connexion."),
    BenchmarkCase("linear_bug_triage", "long_tail_candidate", "engineering", "Toutes les deux heures, recherche dans Linear les bugs urgents non assignés et prépare une liste de triage.", "Équipe de test à choisir, lecture seule."),
    BenchmarkCase("shopify_order_review", "long_tail_candidate", "commerce", "Chaque soir, liste les commandes Shopify à risque et prépare un rapport sans modifier les commandes.", "Boutique de test, lecture seule."),
    BenchmarkCase("salesforce_lead_digest", "long_tail_candidate", "crm_report", "Chaque matin, recherche les nouveaux leads Salesforce non qualifiés et prépare un résumé commercial.", "Organisation sandbox, limite 50."),
    BenchmarkCase("quickbooks_invoice_watch", "long_tail_candidate", "finance_ops", "Chaque jour, liste les factures QuickBooks en retard et prépare un rapport de suivi.", "Société de test, aucune relance automatique."),

    # Composition cases exercise dataflow, control flow and code-runtime requests.
    BenchmarkCase("crm_deduplicate", "composition", "data_quality", "Chaque nuit, compare les contacts HubSpot par email normalisé, regroupe les doublons et produit un tableau des conflits sans modifier HubSpot.", "Lecture seule ; normalisation insensible à la casse et aux espaces."),
    BenchmarkCase("csv_fuzzy_match", "composition", "reconciliation", "Quand deux fichiers CSV sont déposés, rapproche les lignes par email puis par nom approximatif et produit les écarts dans un tableau.", "Tolérance de similarité 90 %, aucune donnée envoyée hors du runtime isolé."),
    BenchmarkCase("invoice_aggregation", "composition", "finance_ops", "Chaque semaine, agrège les factures par client et devise, convertit les totaux avec les taux fournis puis génère un tableau récapitulatif.", "Les taux sont dans une feuille de test ; arrondir à deux décimales."),
    BenchmarkCase("gmail_attachment_pipeline", "composition", "documents", "À chaque nouvel email Gmail avec une pièce jointe PDF, extrais les métadonnées, classe le document et ajoute une ligne dans Google Sheets.", "Ne jamais transférer le contenu du PDF dans les logs."),
    BenchmarkCase("hubspot_pagination", "composition", "crm_report", "Chaque nuit, parcours tous les contacts HubSpot par pages de 100, calcule les statistiques par source et produit un tableau.", "Lecture seule, au maximum 10 000 contacts."),
    BenchmarkCase("slack_foreach_summary", "composition", "team_digest", "Chaque vendredi, parcours les canaux Slack du projet, résume chaque canal actif puis produit un résumé global.", "Maximum 20 canaux, ignorer les canaux privés non autorisés."),
    BenchmarkCase("notion_subworkflow", "composition", "knowledge_digest", "Chaque matin, pour chaque projet actif dans Notion, exécute la même vérification des tâches en retard puis agrège les résultats.", "Maximum 50 projets, lecture seule."),
    BenchmarkCase("webhook_lead_score", "composition", "lead_scoring", "À la réception d'un webhook de nouveau lead, calcule un score déterministe, crée le contact HubSpot puis journalise le résultat.", "Clé d'idempotence lead_id ; score borné de 0 à 100."),
    BenchmarkCase("delayed_followup", "composition", "email_assistance", "Quand un contact HubSpot devient qualifié, attends 48 heures, vérifie qu'il n'a pas répondu puis prépare un email de suivi.", "Aucun envoi si le statut a changé ; brouillon seulement."),
    BenchmarkCase("mini_dashboard", "composition", "reporting", "Chaque jour, combine les nouveaux contacts HubSpot, les emails Gmail traités et les alertes Slack dans un tableau de bord consultable.", "Tableau par jour et par source, conservation 90 jours."),
)


def _load_dotenv(path: pathlib.Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        if not raw.strip() or raw.lstrip().startswith("#") or "=" not in raw:
            continue
        key, value = raw.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _write_private(path: pathlib.Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _validate_plan(payload: dict[str, Any], managed: ManagedActionCatalog,
                   provider: str, case_id: str, request_text: str) -> None:
    """Use the same strict vertical boundary as production, without provider calls."""
    if detects_called_contacts_vertical(request_text):
        build_called_contacts_plan(
            payload, managed, provider, build_id=f"bench-{case_id}",
            request_text=request_text,
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
        return
    if detects_email_journal_vertical(request_text):
        build_email_journal_plan(
            payload, managed, provider, build_id=f"bench-{case_id}",
            request_text=request_text,
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
        return
    if common_vertical_required_operations(request_text):
        build_common_vertical_plan(
            request_text, managed, provider, build_id=f"bench-{case_id}",
            python_runtime_version=REVIEWED_RUNTIMES[Language.PYTHON],
        )
        return
    parse_logical_plan(
        payload, managed, provider, build_id=f"bench-{case_id}",
        polyglot_runtimes={key.value: value for key, value in REVIEWED_RUNTIMES.items()},
    )


def run(models: tuple[str, ...], candidates_path: pathlib.Path,
        managed_path: pathlib.Path | None, *,
        workflows: tuple[BenchmarkCase, ...] = WORKFLOWS) -> dict[str, Any]:
    if not models or len(models) > 3 or any(not str(model).strip() for model in models):
        raise ValueError("ladder planner invalide")
    candidates = CandidateActionCatalog.from_file(candidates_path)
    managed = ManagedActionCatalog.from_file(managed_path) if managed_path else ManagedActionCatalog()
    provider = "composio"
    results = []
    if not workflows or len({case.case_id for case in workflows}) != len(workflows):
        raise ValueError("lot benchmark invalide")
    for case in workflows:
        case_id, request, answers = case.case_id, case.request, case.answers
        case_metadata = {"stratum": case.stratum, "family": case.family}
        shortlist = candidates.shortlist(request, answers, limit=60)
        capability_prompt = capability_selection_prompt(
            request, answers, managed, provider, shortlist,
            internal_capabilities=("compute.transform",),
        )
        if detects_pure_compute_request(request, answers):
            capability = {"covered": True, "certified_operations": [],
                          "candidate_actions": (),
                          "internal_capabilities": ["compute.transform"],
                          "missing_capabilities": []}
            latency = 0.0
        elif detects_called_contacts_vertical(request):
            required = called_contacts_required_operations()
            capability = {"covered": True, "certified_operations": list(required),
                          "candidate_actions": (), "internal_capabilities": [],
                          "missing_capabilities": []}
            latency = 0.0
        elif detects_email_journal_vertical(request):
            required = email_journal_required_operations()
            capability = {"covered": True, "certified_operations": list(required),
                          "candidate_actions": (), "internal_capabilities": [],
                          "missing_capabilities": []}
            latency = 0.0
        elif common_vertical_required_operations(f"{request}\n{answers}"):
            required = common_vertical_required_operations(f"{request}\n{answers}") or ()
            capability = {"covered": True, "certified_operations": list(required),
                          "candidate_actions": (), "internal_capabilities": [],
                          "missing_capabilities": []}
            latency = 0.0
        else:
            capability, latency = None, 0.0
            for candidate_model in models:
                raw, current_latency = gen_openrouter(
                    capability_prompt, candidate_model, max_tokens=1200,
                    timeout_s=120, max_attempts=2,
                )
                latency += current_latency
                capability_payload = extract_json(raw)
                try:
                    if isinstance(capability_payload, dict):
                        capability = parse_capability_selection(
                            capability_payload, managed, provider, shortlist,
                            internal_capabilities=("compute.transform",),
                        )
                        break
                except ValueError:
                    continue
        if capability is None:
            results.append({"case_id": case_id, **case_metadata,
                            "status": "capability_selection_invalid", "attempts": 1,
                            "latency_seconds": round(latency, 3), "selected_actions": []})
            continue
        if capability["candidate_actions"]:
            selected = [{
                "candidate_id": row.key, "app": row.app, "action": row.action,
                "effect": row.effect,
                "certification_state": (
                    "needs_read_fixture" if row.effect == "read" and row.sandbox_read_eligible
                    else "needs_write_review" if row.effect == "write"
                    else "blocked_destructive" if row.effect == "destructive"
                    else "needs_effect_review"
                ),
            } for row in capability["candidate_actions"]]
            results.append({
                "case_id": case_id, **case_metadata,
                "status": capability_review_status(capability),
                "attempts": 1,
                "latency_seconds": round(latency, 3), "selected_actions": selected,
                "certified_operations": capability["certified_operations"],
                "missing_capabilities": capability["missing_capabilities"],
            })
            continue
        if capability["covered"] is not True:
            results.append({
                "case_id": case_id, **case_metadata,
                "status": "no_exact_candidate", "attempts": 1,
                "latency_seconds": round(latency, 3), "selected_actions": [],
                "certified_operations": capability["certified_operations"],
                "missing_capabilities": capability["missing_capabilities"],
            })
            continue
        prompt = planner_prompt(
            request, answers, managed, provider,
            polyglot_runtimes={
                key.value: value for key, value in REVIEWED_RUNTIMES.items()
            },
            candidate_actions=[],
            validated_operations=capability["certified_operations"],
            validated_internal_capabilities=capability["internal_capabilities"],
        )
        if detects_called_contacts_vertical(request):
            prompt += "\n\n" + called_contacts_planner_instruction()
        elif detects_email_journal_vertical(request):
            prompt += "\n\n" + email_journal_planner_instruction()
        if common_vertical_required_operations(f"{request}\n{answers}"):
            try:
                _validate_plan(
                    {"applicable": True}, managed, provider, case_id,
                    f"{request}\n{answers}",
                )
                status, selected, plan_latency, attempts = "certified_plan", [], 0.0, 0
            except ValueError:
                status, selected, plan_latency, attempts = "capabilities_certified_plan_invalid", [], 0.0, 0
            results.append({
                "case_id": case_id, **case_metadata, "status": status,
                "latency_seconds": round(latency, 3), "attempts": attempts,
                "selected_actions": selected,
                "certified_operations": capability["certified_operations"],
                "missing_capabilities": capability["missing_capabilities"],
            })
            continue
        status, selected, plan_latency, attempts = "invalid", [], 0.0, 0
        for attempts, candidate_model in enumerate(models, 1):
            raw, current_latency = gen_openrouter(
                prompt, candidate_model, max_tokens=1800, timeout_s=120, max_attempts=2,
            )
            plan_latency += current_latency
            payload = extract_json(raw)
            try:
                if isinstance(payload, dict) and payload.get("applicable") is True:
                    _validate_plan(
                        payload, managed, provider, case_id, f"{request}\n{answers}",
                    )
                    status = "certified_plan"
                    break
                if isinstance(payload, dict) and payload.get("applicable") is False:
                    try:
                        parse_missing_values(payload)
                        status = "capabilities_certified_needs_input"
                    except ValueError:
                        status = "capabilities_certified_plan_pending"
                    break
            except ValueError:
                continue
        if status == "invalid":
            status = "capabilities_certified_plan_invalid"
        results.append({
            "case_id": case_id, **case_metadata, "status": status,
            "latency_seconds": round(latency + plan_latency, 3), "attempts": attempts,
            "selected_actions": selected,
            "certified_operations": capability["certified_operations"],
            "missing_capabilities": capability["missing_capabilities"],
        })
    status_counts: dict[str, int] = {}
    stratum_counts: dict[str, dict[str, Any]] = {}
    for row in results:
        status = str(row["status"])
        status_counts[status] = status_counts.get(status, 0) + 1
        bucket = stratum_counts.setdefault(str(row["stratum"]), {
            "cases": 0, "status_counts": {}, "selected_actions": 0,
        })
        bucket["cases"] += 1
        bucket["selected_actions"] += len(row["selected_actions"])
        bucket["status_counts"][status] = bucket["status_counts"].get(status, 0) + 1
    return {
        "schema_version": 2, "generated_at": datetime.now(timezone.utc).isoformat(),
        "models": list(models),
        "evaluation_role": "authored_development_benchmark",
        "eligible_as_holdout": False,
        "execution_authority": "none_candidate_selection_only",
        "summary": {
            "cases": len(results),
            "capabilities_valid": sum(
                row["status"] != "capability_selection_invalid" for row in results
            ),
            "plans_compiled": sum(row["status"] == "certified_plan" for row in results),
            "plans_pending_values_or_compilation": sum(
                row["status"] in {"capabilities_certified_plan_pending",
                                  "capabilities_certified_needs_input"} for row in results
            ),
            "plans_needing_client_input": sum(
                row["status"] == "capabilities_certified_needs_input" for row in results
            ),
            "plans_invalid": sum(
                row["status"] == "capabilities_certified_plan_invalid" for row in results
            ),
            "certification_required": sum(
                row["status"] in {
                    "certification_required", "certification_and_capability_gap",
                } for row in results
            ),
            "certification_with_gaps": sum(
                row["status"] == "certification_and_capability_gap" for row in results
            ),
            "selected_actions": sum(len(row["selected_actions"]) for row in results),
            "status_counts": status_counts,
            "by_stratum": stratum_counts,
        },
        "results": results,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="deepseek/deepseek-v4-flash-0731")
    parser.add_argument("--fallback-models", default="openai/gpt-5.6-luna,openai/gpt-5.6-terra")
    parser.add_argument("--candidates", type=pathlib.Path,
                        default=ROOT / "data/managed_action_candidates.json")
    parser.add_argument("--managed", type=pathlib.Path)
    parser.add_argument("--output", type=pathlib.Path,
                        default=ROOT / "data/planner_candidate_benchmark_report.json")
    parser.add_argument(
        "--stratum", choices=("all", "certified_core", "long_tail_candidate", "composition"),
        default="all",
    )
    args = parser.parse_args()
    _load_dotenv(ROOT / ".env")
    managed = args.managed
    if managed is None and os.environ.get("FLUXO_MANAGED_ACTION_CATALOG"):
        managed = pathlib.Path(os.environ["FLUXO_MANAGED_ACTION_CATALOG"])
    fallbacks = tuple(value.strip() for value in args.fallback_models.split(",")
                      if value.strip())
    models = tuple(dict.fromkeys((args.model, *fallbacks)))
    workflows = tuple(
        case for case in WORKFLOWS
        if args.stratum == "all" or case.stratum == args.stratum
    )
    report = run(models, args.candidates, managed, workflows=workflows)
    _write_private(args.output, report)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report["summary"]["capabilities_valid"] == report["summary"]["cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
