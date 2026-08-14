#!/usr/bin/env python3
"""Measure the managed runtime on new, connected-app development requests.

This is an authored development corpus, deliberately separate from the
historical n8n corpus and from any future hidden holdout.  It uses the same
managed selection, automatic read preflight, strict compiler and sandbox as
the product.  Provider reads may be real; writes are only captured by the
sandbox and are never delivered.

Reports are metadata-only: neither prompts, account/resource identifiers nor
provider outputs are written to disk.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import pathlib
import sys
from typing import Any, Callable

try:
    from .managed_dev30_campaign import _load_dotenv, _write_private, evaluate_case
    from .planner_candidate_benchmark import BenchmarkCase
except ImportError:  # pragma: no cover - direct script invocation
    from managed_dev30_campaign import _load_dotenv, _write_private, evaluate_case
    from planner_candidate_benchmark import BenchmarkCase


ROOT = pathlib.Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
DIFFICULTIES = ("easy", "medium", "hard")


@dataclass(frozen=True)
class ConnectedAppsCase:
    """One new, practical request authored for development measurement only."""

    case_id: str
    difficulty: str
    family: str
    apps: tuple[str, ...]
    request: str
    answers: str

    def runtime_case(self) -> BenchmarkCase:
        """Project onto the legacy-compatible case interface used by the runner."""
        return BenchmarkCase(
            self.case_id, f"connected_apps_{self.difficulty}", self.family,
            self.request, self.answers,
        )


# These requests were written after the core/long-tail/composition dev30.  They
# target applications actually connected in the pilot, but a missing/revoked
# account is still a measured result rather than silently treated as success.
CORPUS = (
    # Easy: one application, bounded read and a useful business interpretation.
    ConnectedAppsCase("contentful_editorial_gaps", "easy", "content_ops", ("contentful",),
        "Chaque matin, liste les entrées Contentful publiées sans image de couverture et prépare un inventaire éditorial.",
        "Lecture seule, limite 25, ne modifier aucun contenu."),
    ConnectedAppsCase("miro_stale_boards", "easy", "collaboration", ("miro",),
        "Chaque vendredi, repère les tableaux Miro sans activité récente et prépare une liste de relance pour le responsable.",
        "Lecture seule, considérer 30 jours comme inactif, maximum 30 tableaux."),
    ConnectedAppsCase("sentry_unresolved_regressions", "easy", "reliability", ("sentry",),
        "Toutes les deux heures, liste les erreurs Sentry non résolues apparues après la dernière version et prépare un résumé par service.",
        "Lecture seule, priorité haute uniquement, limite 50 incidents."),
    ConnectedAppsCase("google_tasks_overdue", "easy", "personal_productivity", ("googletasks",),
        "Chaque matin, liste les tâches Google en retard et regroupe-les par liste de tâches.",
        "Lecture seule, ignorer les tâches terminées, limite 100."),
    ConnectedAppsCase("outlook_flagged_followups", "easy", "email_ops", ("outlook",),
        "Toutes les quatre heures, inventorie les emails Outlook marqués comme importants qui n'ont reçu aucune réponse.",
        "Lecture seule, fenêtre des 14 derniers jours, aucun brouillon."),
    ConnectedAppsCase("youtube_comment_watch", "easy", "community", ("youtube",),
        "Chaque jour, repère les nouveaux commentaires YouTube contenant une question et prépare une liste de réponses à traiter.",
        "Lecture seule, limiter aux 30 commentaires les plus récents."),
    ConnectedAppsCase("reddit_brand_mentions", "easy", "market_intelligence", ("reddit",),
        "Chaque matin, recherche sur Reddit les mentions récentes de Fluxo et prépare une synthèse des sujets discutés.",
        "Lecture seule, requête textuelle Fluxo, limite 20 résultats."),
    ConnectedAppsCase("calendly_upcoming_events", "easy", "scheduling", ("calendly",),
        "Chaque matin, liste les rendez-vous Calendly des sept prochains jours et prépare un agenda quotidien compact.",
        "Lecture seule, fuseau Europe/Paris, aucun message envoyé."),
    ConnectedAppsCase("google_photos_recent_albums", "easy", "asset_management", ("googlephotos",),
        "Chaque lundi, inventorie les nouveaux albums Google Photos créés la semaine précédente.",
        "Lecture seule, limite 20 albums."),
    ConnectedAppsCase("telegram_support_scan", "easy", "support", ("telegram",),
        "Toutes les heures, relève les nouveaux messages Telegram contenant le mot urgent et prépare un bref état des demandes.",
        "Lecture seule, maximum 25 messages, ne répondre à personne."),

    # Medium: cross-app discovery, joins, filtering or a captured write.
    ConnectedAppsCase("figma_linear_design_handoff", "medium", "product_delivery", ("figma", "linear"),
        "Chaque matin, rapproche les commentaires Figma non résolus avec les issues Linear ouvertes et prépare les éléments bloqués par le design.",
        "Lecture seule, maximum 50 éléments par application."),
    ConnectedAppsCase("mailchimp_campaign_health", "medium", "marketing_ops", ("mailchimp", "googlesheets"),
        "Chaque lundi, analyse les dernières campagnes Mailchimp et ajoute dans Google Sheets un tableau de suivi des campagnes sous le seuil d'ouverture.",
        "Seuil 25 %, écriture capturée pendant le test, aucune campagne modifiée."),
    ConnectedAppsCase("bitbucket_review_queue", "medium", "engineering", ("bitbucket", "slack"),
        "Toutes les deux heures, repère les pull requests Bitbucket en attente de revue depuis plus de deux jours et prépare un résumé pour Slack.",
        "Lecture Bitbucket réelle ; message Slack capturé uniquement au test."),
    ConnectedAppsCase("discord_to_notion_faq", "medium", "support_knowledge", ("discord", "notion"),
        "Chaque soir, collecte les questions récurrentes du support Discord et prépare des entrées FAQ à ajouter dans Notion.",
        "Lecture Discord réelle ; création Notion capturée ; regrouper les questions similaires."),
    ConnectedAppsCase("salesforce_calendar_followup", "medium", "sales_ops", ("salesforce", "googlecalendar"),
        "Chaque matin, trouve les leads Salesforce sans rendez-vous à venir dans Google Agenda et prépare une liste de suivi commercial.",
        "Lecture seule, fenêtre Agenda de 21 jours, limite 100 leads."),
    ConnectedAppsCase("dropbox_contract_content_check", "medium", "document_ops", ("dropbox", "contentful"),
        "Chaque semaine, compare les nouveaux contrats PDF Dropbox avec les pages Contentful associées et prépare les contenus qui doivent être actualisés.",
        "Lecture seule, ne pas extraire ni enregistrer le texte intégral des PDF."),
    ConnectedAppsCase("asana_meetings_risk", "medium", "project_management", ("asana", "googlemeet"),
        "Chaque vendredi, liste les tâches Asana en retard dont le projet n'a eu aucune réunion Google Meet récente et prépare un rapport de risque.",
        "Lecture seule, période de 14 jours, maximum 50 tâches."),
    ConnectedAppsCase("supabase_data_quality", "medium", "data_ops", ("supabase", "slack"),
        "Chaque nuit, vérifie les tables Supabase configurées pour les champs email vides et prépare une alerte Slack avec les volumes par table.",
        "Lecture Supabase réelle seulement si les tables sont autorisées ; message Slack capturé au test."),
    ConnectedAppsCase("google_maps_sales_leads", "medium", "prospecting", ("google_maps", "hubspot"),
        "Chaque semaine, recherche des commerces récemment ouverts dans une zone définie et prépare les prospects absents de HubSpot.",
        "Lecture seule ; la zone est demandée si absente ; ne créer aucun contact durant le test."),
    ConnectedAppsCase("microsoft_teams_project_digest", "medium", "team_ops", ("microsoft_teams", "trello"),
        "Chaque soir, résume les discussions Microsoft Teams liées aux cartes Trello bloquées et prépare un bilan de projet.",
        "Lecture seule, maximum 20 cartes et 50 messages."),

    # Hard: workflow primitives, multiple discoveries and durable control flow.
    ConnectedAppsCase("release_readiness_control_tower", "hard", "release_management", ("github", "linear", "sentry", "slack"),
        "Avant chaque release, croise les issues GitHub ouvertes, les bugs Linear critiques et les erreurs Sentry récentes ; publie un feu vert ou les blocages dans Slack.",
        "Lectures réelles bornées ; publication Slack capturée au test ; dédupliquer par identifiant et conserver un historique de passage."),
    ConnectedAppsCase("trial_conversion_workbench", "hard", "revenue_ops", ("stripe", "hubspot", "mailchimp", "googlesheets"),
        "Chaque matin, identifie les clients Stripe en essai qui n'ont pas encore de contact HubSpot qualifié ni ouvert de campagne Mailchimp, puis alimente un tableau de suivi.",
        "Lecture réelle ; écriture Sheets capturée ; pagination et clé d'idempotence par client."),
    ConnectedAppsCase("customer_onboarding_exceptions", "hard", "customer_success", ("salesforce", "gmail", "notion", "slack"),
        "Toutes les six heures, détecte les nouveaux comptes Salesforce sans email d'onboarding récent, prépare une page Notion de suivi et un résumé Slack des exceptions.",
        "Les écritures Notion et Slack sont capturées au test ; jamais d'email envoyé ; reprise après interruption."),
    ConnectedAppsCase("creative_review_pipeline", "hard", "creative_ops", ("figma", "miro", "googledocs", "googlecalendar"),
        "Chaque lundi, rassemble les maquettes Figma à valider, les décisions Miro et les documents Google associés, puis propose les créneaux Agenda nécessaires aux revues.",
        "Lecture seule ; détecter les ressources manquantes par découverte ; aucune invitation créée au test."),
    ConnectedAppsCase("incident_communication_loop", "hard", "incident_management", ("sentry", "discord", "microsoft_teams", "notion"),
        "Lorsqu'une erreur Sentry critique apparaît, retrouve les discussions Discord et Teams associées, crée un journal d'incident Notion et suit les mises à jour jusqu'à résolution.",
        "Déclencheur à modéliser ; écritures capturées au test ; une seule fiche par incident."),
    ConnectedAppsCase("creator_content_pipeline", "hard", "content_marketing", ("youtube", "reddit", "contentful", "telegram"),
        "Chaque semaine, détecte les sujets qui émergent dans les commentaires YouTube et Reddit, prépare des idées d'articles Contentful et un récapitulatif Telegram.",
        "Lectures réelles limitées ; créations et messages capturés ; ne jamais publier automatiquement."),
    ConnectedAppsCase("event_followup_orchestrator", "hard", "event_ops", ("calendly", "googlemeet", "hubspot", "gmail"),
        "Après chaque rendez-vous Calendly, vérifie la présence Google Meet, enrichit le suivi HubSpot et prépare un brouillon Gmail de compte rendu si aucun suivi n'existe déjà.",
        "Écritures capturées au test ; clé d'idempotence par événement ; attente bornée pour les événements retardés."),
    ConnectedAppsCase("design_system_drift_audit", "hard", "design_governance", ("figma", "googledrive", "notion", "slack"),
        "Chaque mois, compare les composants Figma récemment modifiés aux documents Google Drive et aux standards Notion, puis alerte Slack des écarts à examiner.",
        "Lecture seule pendant le test ; découverte automatique des dossiers, pages et canaux."),
    ConnectedAppsCase("commerce_support_reconciliation", "hard", "commerce_ops", ("stripe", "airtable", "gmail", "slack"),
        "Chaque nuit, rapproche les paiements Stripe échoués avec les dossiers Airtable et les derniers échanges Gmail, puis prépare une file d'intervention priorisée dans Slack.",
        "Lecture réelle ; message Slack capturé ; aucun remboursement ni email envoyé."),
    ConnectedAppsCase("delivery_portfolio_risk", "hard", "portfolio_management", ("asana", "trello", "linear", "googlebigquery"),
        "Chaque semaine, agrège les tâches en retard Asana, les cartes Trello bloquées, les issues Linear critiques et les métriques BigQuery pour produire un tableau de risque portefeuille.",
        "Lecture seule, pagination obligatoire, maximum 100 éléments par source, aucune requête BigQuery non autorisée."),
)


def _validate(cases: tuple[ConnectedAppsCase, ...]) -> None:
    """Reject a malformed corpus before any provider or model call."""
    if len(cases) != 30 or len({case.case_id for case in cases}) != len(cases):
        raise ValueError("corpus connected-apps invalide")
    difficulties = Counter(case.difficulty for case in cases)
    if set(difficulties) != set(DIFFICULTIES) or any(
        difficulties[level] != 10 for level in DIFFICULTIES
    ):
        raise ValueError("strates connected-apps invalides")
    for case in cases:
        if (not case.family or not case.apps or not case.request or not case.answers
                or len(case.request) > 2_000 or len(case.answers) > 1_000
                or any(not app or app != app.lower() for app in case.apps)):
            raise ValueError("cas connected-apps invalide")


def _safe_result(result: dict[str, Any]) -> dict[str, Any]:
    """Project a runtime result onto a report schema that cannot hold outputs."""
    allowed = {
        "case_id", "stratum", "status", "failure_category",
        "automatic_reads_attempted", "automatic_reads_certified",
        "candidate_actions", "missing_capabilities", "missing_values",
        "steps", "reads_succeeded", "writes_captured", "steps_failed",
    }
    return {key: result[key] for key in allowed if key in result}


def run(
    workspace_id: str,
    cases: tuple[ConnectedAppsCase, ...] = CORPUS,
    *,
    evaluator: Callable[[Any, str, BenchmarkCase], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run the separate 30-case development campaign through real boundaries."""
    if not workspace_id or len(workspace_id) > 120:
        raise ValueError("workspace invalide")
    _validate(cases)
    if str(SITE) not in sys.path:
        sys.path.insert(0, str(SITE))
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    import server

    execute = evaluator or evaluate_case
    rows: list[dict[str, Any]] = []
    for case in cases:
        result = _safe_result(dict(execute(server, workspace_id, case.runtime_case())))
        result["difficulty"] = case.difficulty
        result["family"] = case.family
        result["apps"] = len(case.apps)
        rows.append(result)
    status_counts = Counter(str(row.get("status") or "unknown") for row in rows)
    by_difficulty = {
        level: {
            "cases": sum(row["difficulty"] == level for row in rows),
            "passed": sum(row["difficulty"] == level and row.get("status") == "passed" for row in rows),
            "status_counts": dict(sorted(Counter(
                str(row.get("status") or "unknown") for row in rows
                if row["difficulty"] == level
            ).items())),
        }
        for level in DIFFICULTIES
    }
    return {
        "schema_version": 1,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "evaluation_role": "authored_connected_apps_development",
        "eligible_as_holdout": False,
        "mode": "real_reads_captured_writes",
        "customer_outputs_persisted": False,
        "account_ids_persisted": False,
        "summary": {
            "cases": len(rows),
            "passed": status_counts.get("passed", 0),
            "status_counts": dict(sorted(status_counts.items())),
            "by_difficulty": by_difficulty,
            "families": len({row["family"] for row in rows}),
            "automatic_reads_attempted": sum(int(row.get("automatic_reads_attempted") or 0) for row in rows),
            "automatic_reads_certified": sum(int(row.get("automatic_reads_certified") or 0) for row in rows),
            "reads_succeeded": sum(int(row.get("reads_succeeded") or 0) for row in rows),
            "writes_captured": sum(int(row.get("writes_captured") or 0) for row in rows),
        },
        "results": rows,
    }


def main() -> int:
    """Run the full corpus and store a private aggregate report."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--workspace-id", required=True)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    _load_dotenv(ROOT / ".env")
    report = run(args.workspace_id)
    _write_private(args.output, report)
    print(json.dumps(report["summary"], ensure_ascii=False))
    return 0 if report["summary"]["passed"] == report["summary"]["cases"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
