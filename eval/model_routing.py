"""Deterministic workflow difficulty assessment for model routing.

The router must not mistake a long paragraph for a hard automation, nor a short
request for an easy one.  It therefore scores structural signals that affect n8n
generation: number of integrations/actions, joins, persistent state, branches,
long-running sequences and agentic/document reasoning.
"""
from __future__ import annotations

import re
from typing import Literal, TypedDict


Difficulty = Literal["simple", "medium", "hard"]


class DifficultyAssessment(TypedDict):
    """Serializable explanation of one routing decision."""

    tier: Difficulty
    score: int
    reasons: list[str]
    features: dict[str, int | bool | list[str]]


_SERVICE_ALIASES = {
    "gmail": ("gmail",),
    "outlook": ("outlook",),
    "slack": ("slack",),
    "telegram": ("telegram",),
    "discord": ("discord",),
    "notion": ("notion",),
    "sheets": ("google sheet", "google sheets", "sheet"),
    "drive": ("google drive", "drive"),
    "calendar": ("google calendar", "agenda", "calendrier"),
    "hubspot": ("hubspot",),
    "salesforce": ("salesforce",),
    "pipedrive": ("pipedrive",),
    "airtable": ("airtable",),
    "shopify": ("shopify",),
    "woocommerce": ("woocommerce",),
    "stripe": ("stripe",),
    "quickbooks": ("quickbooks",),
    "xero": ("xero",),
    "zendesk": ("zendesk",),
    "openai": ("openai", "chatgpt"),
    "twilio": ("twilio",),
    "whatsapp": ("whatsapp", "whapi"),
    "apify": ("apify",),
    "instantly": ("instantly",),
    "vinted": ("vinted",),
    "youtube": ("youtube",),
    "instagram": ("instagram",),
    "elevenlabs": ("elevenlabs",),
    "creatomate": ("creatomate",),
    "shipstation": ("shipstation",),
}

_ACTION_STEMS = (
    "ajout", "analys", "archiv", "calcul", "class", "compar", "cré", "cre",
    "dédupli", "dedupli", "enregistr", "envo", "extrai", "filtr", "génér",
    "gener", "journal", "match", "mettr", "notif", "post", "récup", "recup",
    "relanc", "résum", "resum", "route", "sauvegard", "score", "synchron",
    "trait", "vérifi", "verifi", "confirm", "collect", "répond", "repond",
    "transf", "upload", "assembl", "programm", "parse", "prend",
)

_JOIN_MARKERS = (
    "crois", "rapproch", "réconcili", "reconcili", "match", "fusion",
    "synchronisation bidirectionnelle", "sync bidirectionnelle", "corrél",
)
_STATE_MARKERS = (
    "sans doublon", "jamais de doublon", "sans jamais traiter deux fois",
    "dédupli", "dedupli",
    "idempot", "anti-boucle", "boucle infinie", "déjà traité", "deja traite",
    "jamais en double", "mémoire", "memoire", "dernière relance",
    "derniere relance", "sync_source", "tant que", "boucle retour",
)
_SEQUENCE_MARKERS = (
    "j+", "attendre", "wait", "séquence", "sequence", "relance 2", "retry",
    "nouvelle tentative", "avant chaque", "après chaque", "apres chaque",
    "tant que", "relance automatiquement",
)
_AGENT_MARKERS = (
    "agent ia", "agent ai", "multi-agent", "rag", "base de connaissance",
    "ocr", "vision", "llm", "openai", "chatgpt", "intelligence artificielle",
    " par ia", " score ia", " ia ", "l'ia", "gpt", "agent vocal",
    "agent whatsapp",
)
_SAFETY_MARKERS = (
    "revue manuelle", "validation humaine", "approbation", "ne doit pas",
    "ne jamais", "aucune compensation", "aucun remboursement", "cas ambigu",
    "exception sensible", "garde-fou",
)
_DOCUMENT_MARKERS = (
    "pièce jointe", "piece jointe", "pdf", "document kyc", "passeport",
    "rent roll", "ocr", "parser le cv", "parse le cv", "csv",
)


def _detect_services(text: str, checklist: dict | None) -> set[str]:
    visible = re.sub(r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", "", text)
    detected = {
        service
        for service, aliases in _SERVICE_ALIASES.items()
        if any(alias in visible for alias in aliases)
    }
    for value in (checklist or {}).get("services_nommes") or []:
        raw = str(value).strip().lower()
        if not raw:
            continue
        matched = {
            service for service, aliases in _SERVICE_ALIASES.items()
            if any(alias in raw for alias in aliases)
        }
        if matched:
            detected.update(matched)
            continue
        # Nodes de contrôle ne sont pas des intégrations externes. Pour les services
        # encore inconnus du dictionnaire, conserver un identifiant stable.
        key = re.sub(r"\b(trigger|online|api|cloud)\b", "", raw)
        key = re.sub(r"[^a-z0-9]+", " ", key).strip()
        if key and key not in {"if", "code", "cron", "webhook", "email", "pdf"}:
            detected.add(key)
    return detected


def assess_workflow_difficulty(
    ask: str,
    answers: str = "",
    checklist: dict | None = None,
) -> DifficultyAssessment:
    """Classify an automation as simple, medium or hard with an audit trail.

    The primary request and its verified checklist drive the score. Answers are
    deliberately excluded: they contain client values and, in the campaign,
    a generic inventory of every available test account. Counting that inventory
    would turn a simple Typeform flow into a hard multi-service workflow.
    """
    request = (ask or "").lower()
    del answers
    text = request
    score = 0
    reasons: list[str] = []

    service_names = _detect_services(text, checklist)
    services = len(service_names)
    service_points = 4 if services >= 5 else 2 if services == 4 else 1 if services >= 2 else 0
    if service_points:
        score += service_points
        reasons.append(f"{services} intégrations (+{service_points})")

    actions = sum(1 for stem in _ACTION_STEMS if stem in request)
    action_points = 3 if actions >= 7 else 2 if actions >= 5 else 1 if actions >= 3 else 0
    if action_points:
        score += action_points
        reasons.append(f"{actions} familles d'actions (+{action_points})")

    numbered_steps = len(set(re.findall(r"(?:^|[\s;])(?:étape\s*)?(\d{1,2})\s*[).:-]", request)))
    step_points = 2 if numbered_steps >= 6 else 1 if numbered_steps >= 3 else 0
    if step_points:
        score += step_points
        reasons.append(f"{numbered_steps} étapes explicites (+{step_points})")

    joins = any(marker in text for marker in _JOIN_MARKERS)
    stateful = any(marker in text for marker in _STATE_MARKERS)
    sequenced = any(marker in text for marker in _SEQUENCE_MARKERS)
    agentic = any(marker in text for marker in _AGENT_MARKERS) or any(
        "openai" in str(service).lower() or "gpt" in str(service).lower()
        for service in (checklist or {}).get("services_nommes") or []
    )
    safety = any(marker in text for marker in _SAFETY_MARKERS)
    documents = any(marker in text for marker in _DOCUMENT_MARKERS)
    branches = len(re.findall(r"\b(?:si|sinon|selon|dans le cas|pour chaque)\b", request))

    for enabled, points, label in (
        (joins, 2, "croisement/synchronisation"),
        (stateful, 2, "état persistant/idempotence"),
        (sequenced, 1, "séquence temporelle"),
        (agentic, 2, "raisonnement IA/agent"),
        (documents, 1, "pipeline documentaire"),
        (branches >= 2, 1, "plusieurs branches métier"),
        (safety, 1, "garde-fous métier"),
    ):
        if enabled:
            score += points
            reasons.append(f"{label} (+{points})")

    if joins and stateful:
        score += 1
        reasons.append("jointure avec état anti-boucle (+1)")
    if stateful and sequenced:
        score += 1
        reasons.append("séquence avec état persistant (+1)")
    if joins and safety:
        score += 1
        reasons.append("jointure ambiguë avec garde-fou (+1)")
    if agentic and safety:
        score += 2
        reasons.append("décision IA avec garde-fous sensibles (+2)")

    long_request = len(request) >= 900
    if long_request:
        score += 1
        reasons.append("demande détaillée ≥900 caractères (+1)")

    tier: Difficulty = "hard" if score >= 6 else "medium" if score >= 3 else "simple"
    return {
        "tier": tier,
        "score": score,
        "reasons": reasons or ["flux linéaire court"],
        "features": {
            "services": services,
            "service_names": sorted(service_names),
            "actions": actions,
            "numbered_steps": numbered_steps,
            "joins": joins,
            "stateful": stateful,
            "sequenced": sequenced,
            "agentic": agentic,
            "branches": branches,
            "safety": safety,
            "documents": documents,
            "long_request": long_request,
        },
    }
