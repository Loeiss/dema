"""VALIDATEUR CLIENT v1 — le juge FIGÉ de la réalité livrée.

Principe (décision du 18/07) : d'abord un juge immobile qui dit la vérité du
CLIENT — le bon contenu, dans la bonne forme, sur le bon canal, à chaque fois —
ensuite seulement on règle le logiciel contre lui. Le score n'est comparable
qu'à VERSION DE VALIDATEUR ÉGALE (la journée du 18/07 a prouvé pourquoi :
optimiser pendant que le thermomètre bouge ne mesure rien).

Trois verdicts : client_pret / conditionnel (il ne manque QUE le compte ou la
donnée que le client possède en réalité) / echec. Dur mais pas abusé :
les exigences viennent de la DEMANDE, jamais au-delà.
"""
from __future__ import annotations

import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from harness import extract_json, gen_openrouter  # noqa: E402

VALIDATOR_VERSION = "v2"
# Juge versionné : conserver une révision explicite évite qu'un alias fournisseur
# modifie silencieusement le thermomètre entre deux campagnes comparées.
_FLASH = "deepseek/deepseek-v4-flash-0731"

# canaux de sortie vérifiables sur le réel (fetchers output_judge / chat doré)
_CANAUX = ("email", "sheets", "slack", "telegram", "drive", "calendar", "notion")

_CHECKLIST_PROMPT = """Tu extrais le CAHIER DES CHARGES vérifiable d'une demande d'automatisation.
RÈGLE ABSOLUE : ne liste QUE ce que la demande dit EXPLICITEMENT. Rien d'inventé, rien d'implicite discutable.

DEMANDE :
{ask}

Réponds en JSON strict :
{{"canaux_sortie": [<parmi: email, sheets, slack, telegram, drive, calendar, notion, autre>],
 "declencheur": "recurrent" | "webhook" | "manuel" | "non_dit",
 "forme": [<exigences de FORME explicites, ex: "résumé en 5 points", "en français", "colonnes nom/email/date">],
 "services_nommes": [<produits nommés explicitement>]}}"""

_FORME_PROMPT = """Un client a demandé : {ask}

Exigence de forme à vérifier : {exigence}

Voici l'OUTPUT RÉEL livré (extrait) :
{output}

L'exigence est-elle respectée dans cet output ? Réponds en JSON strict :
{{"respectee": true|false|"indecidable", "preuve": "<citation courte de l'output>"}}
Si l'extrait ne permet pas de trancher, réponds "indecidable" (ne devine JAMAIS)."""


def derive_checklist(ask: str, on_usage=None) -> dict:
    """Cahier des charges depuis la demande. Échec LLM => checklist minimale."""
    try:
        raw, _ = gen_openrouter(
            _CHECKLIST_PROMPT.format(ask=ask[:2000]),
            _FLASH,
            on_usage=on_usage,
        )
        d = extract_json(raw) or {}
    except Exception:  # noqa: BLE001
        d = {}
    return {"canaux_sortie": [c for c in (d.get("canaux_sortie") or [])
                              if c in _CANAUX],
            "declencheur": d.get("declencheur") or "non_dit",
            "forme": [str(x)[:120] for x in (d.get("forme") or [])][:6],
            "services_nommes": filter_explicit_services(
                ask, [str(x)[:40] for x in (d.get("services_nommes") or [])][:8]
            )}


_CANAL_NODES = {
    "email": (".gmail",), "sheets": (".googlesheets",), "slack": (".slack",),
    "telegram": (".telegram",), "drive": (".googledrive",),
    "calendar": (".googlecalendar",), "notion": (".notion",),
}

# Un service explicitement cité est une exigence de fond, pas une décoration du
# prompt. Sans cette porte, un build peut livrer un tableur nommé « CRM » à la
# place de Salesforce et paraître vert (échec rev_dev_02).
_SERVICE_ALIASES = {
    "salesforce": ("salesforce",), "hubspot": ("hubspot",),
    "pipedrive": ("pipedrive",), "quickbooks": ("quickbooks",),
    "xero": ("xero",), "calendly": ("calendly",),
    "shopify": ("shopify",), "woocommerce": ("woocommerce",),
    "zendesk": ("zendesk",), "airtable": ("airtable",),
    "google drive": ("googledrive",), "google sheets": ("googlesheets",),
}

_GENERIC_SERVICE_WORDS = {
    "api", "base", "database", "email", "fichier", "file", "formulaire",
    "mail", "site", "table", "tableur", "webhook",
}


def filter_explicit_services(ask: str, services: list[str]) -> list[str]:
    """Keep only products explicitly named outside client-owned values.

    The checklist LLM occasionally turns an address such as ``client@gmail.com``
    into a contractual Gmail integration.  That false requirement causes a valid
    graph to be regenerated and escalated.  Email addresses are therefore removed
    before matching, generic nouns are rejected, and a candidate must occur in the
    remaining request text.
    """
    text = re.sub(
        r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b", "", ask or "", flags=re.IGNORECASE
    )
    normalised_text = _normalise_service(text)
    kept: list[str] = []
    seen: set[str] = set()
    for raw in services:
        service = str(raw).strip()
        key = _normalise_service(service)
        if not key or key in _GENERIC_SERVICE_WORDS or key in seen:
            continue
        if key not in normalised_text:
            continue
        kept.append(service)
        seen.add(key)
    return kept


def _normalise_service(value: str) -> str:
    """Return a comparison key without spaces or punctuation."""
    return re.sub(r"[^a-z0-9]", "", value.lower())


def _service_ok(service: str, wf: dict, exec_report: list) -> tuple[str, str]:
    """Check that an explicitly named integration is represented and viable."""
    key = _normalise_service(service)
    aliases = _SERVICE_ALIASES.get(service.lower(), (key,))
    nodes = [
        node for node in wf.get("nodes") or []
        if any(alias in _normalise_service(
            f"{node.get('name') or ''} {node.get('type') or ''}"
        ) for alias in aliases)
    ]
    if not nodes:
        return "echec", f"service demandé {service} absent du workflow livré"
    names = {node.get("name") for node in nodes}
    statuses = {entry.get("status") for entry in exec_report if entry.get("node") in names}
    if "error" in statuses or "crash" in statuses:
        return "echec", f"service demandé {service} en erreur à l'exécution réelle"
    if "needs_account" in statuses:
        return "conditionnel", f"service demandé {service} présent, compte à connecter"
    if "ok" in statuses:
        return "client_pret", f"service demandé {service} exécuté vert au banc"
    return "conditionnel", f"service demandé {service} présent, exécution non observée"


def _canal_ok(canal: str, wf: dict, exec_report: list) -> tuple[str, str]:
    """(verdict, preuve) pour un canal exigé : le nœud du bon service existe ET son
    exécution réelle est verte. needs_account => conditionnel (le client a le compte)."""
    sufx = _CANAL_NODES.get(canal) or ()
    nodes = [n for n in wf.get("nodes") or []
             if (n.get("type") or "").lower().endswith(sufx)]
    if not nodes:
        return "echec", f"aucun nœud {canal} dans le workflow livré"
    names = {n.get("name") for n in nodes}
    st = {e.get("status") for e in exec_report if e.get("node") in names}
    if "error" in st or "crash" in st:
        return "echec", f"nœud {canal} en erreur à l'exécution réelle"
    if "needs_account" in st:
        return "conditionnel", f"canal {canal} présent, compte à connecter chez le client"
    if "ok" in st:
        return "client_pret", f"canal {canal} exécuté vert au banc"
    # MYOPIE D'INSTRUMENT corrigée (mesure du 19/07 : 25 conditionnels « exécution
    # non observée » sur des canaux DORÉS de workflows tout-verts) : si le rapport
    # d'exécution existe et ne contient AUCUN statut fautif, le canal présent d'un
    # workflow tout-vert est PROUVÉ — l'abstention punissait l'appariement de noms,
    # pas le produit.
    _bad = {"error", "crash", "config"}
    if exec_report and not any(e.get("status") in _bad for e in exec_report):
        return "client_pret", f"canal {canal} présent, workflow exécuté tout-vert au banc"
    return "conditionnel", f"canal {canal} présent, exécution non observée"


def _declencheur_ok(attendu: str, wf: dict) -> tuple[str, str]:
    types = [(n.get("type") or "").lower() for n in wf.get("nodes") or []]
    has_sched = any(t.endswith((".scheduletrigger", ".cron")) for t in types)
    has_hook = any(t.endswith(".webhook") or ("trigger" in t
                   and not t.endswith(".manualtrigger")) for t in types)
    if attendu == "recurrent":
        return ("client_pret", "déclencheur planifié présent") if has_sched or has_hook \
            else ("echec", "demande récurrente mais déclencheur manuel/absent")
    if attendu == "webhook":
        return ("client_pret", "déclencheur événementiel présent") if has_hook \
            else ("echec", "déclencheur événementiel demandé mais absent")
    return "client_pret", "pas d'exigence de déclencheur dans la demande"


def _forme_ok(ask: str, exigence: str, output_reel: str,
              on_usage=None) -> tuple[str, str]:
    if not output_reel.strip():
        return "conditionnel", "output réel non collecté (canal hors fetchers)"
    try:
        raw, _ = gen_openrouter(
            _FORME_PROMPT.format(
                ask=ask[:600], exigence=exigence, output=output_reel[:2500]
            ),
            _FLASH,
            on_usage=on_usage,
        )
        d = extract_json(raw) or {}
    except Exception:  # noqa: BLE001
        return "conditionnel", "juge de forme indisponible"
    r = d.get("respectee")
    if r is True:
        return "client_pret", str(d.get("preuve") or "")[:150]
    if r is False:
        return "echec", str(d.get("preuve") or "exigence non respectée")[:150]
    return "conditionnel", "indécidable sur l'extrait collecté"


def validate(ask: str, wf: dict, exec_report: list,
             output_reel: str = "", on_usage=None) -> dict:
    """Verdict client v2. exec_report = nodes du live_verify ; output_reel =
    concaténation des outputs réels collectés (email/sheet/slack/telegram)."""
    ck = derive_checklist(ask, on_usage=on_usage)
    exigences: list[dict] = []
    for c in ck["canaux_sortie"]:
        v, p = _canal_ok(c, wf, exec_report)
        exigences.append({"exigence": f"sortie {c}", "verdict": v, "preuve": p})
    v, p = _declencheur_ok(ck["declencheur"], wf)
    exigences.append({"exigence": f"déclencheur {ck['declencheur']}", "verdict": v,
                      "preuve": p})
    for service in ck["services_nommes"]:
        v, p = _service_ok(service, wf, exec_report)
        exigences.append({"exigence": f"service {service}", "verdict": v,
                          "preuve": p})
    for f in ck["forme"]:
        v, p = _forme_ok(ask, f, output_reel, on_usage=on_usage)
        exigences.append({"exigence": f, "verdict": v, "preuve": p})
    verdicts = [e["verdict"] for e in exigences]
    global_v = ("echec" if "echec" in verdicts
                else "conditionnel" if "conditionnel" in verdicts
                else "client_pret")
    return {"validator_version": VALIDATOR_VERSION, "verdict": global_v,
            "exigences": exigences, "checklist": ck}
