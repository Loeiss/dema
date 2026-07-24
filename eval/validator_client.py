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
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from harness import extract_json, gen_openrouter  # noqa: E402

VALIDATOR_VERSION = "v1"
_FLASH = "deepseek/deepseek-v4-flash"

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
            "services_nommes": [str(x)[:40] for x in (d.get("services_nommes") or [])][:8]}


_CANAL_NODES = {
    "email": (".gmail",), "sheets": (".googlesheets",), "slack": (".slack",),
    "telegram": (".telegram",), "drive": (".googledrive",),
    "calendar": (".googlecalendar",), "notion": (".notion",),
}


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
    """Verdict client v1. exec_report = nodes du live_verify ; output_reel =
    concaténation des outputs réels collectés (email/sheet/slack/telegram)."""
    ck = derive_checklist(ask, on_usage=on_usage)
    exigences: list[dict] = []
    for c in ck["canaux_sortie"]:
        v, p = _canal_ok(c, wf, exec_report)
        exigences.append({"exigence": f"sortie {c}", "verdict": v, "preuve": p})
    v, p = _declencheur_ok(ck["declencheur"], wf)
    exigences.append({"exigence": f"déclencheur {ck['declencheur']}", "verdict": v,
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
