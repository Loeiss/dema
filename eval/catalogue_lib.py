"""RETROUVAGE dans le catalogue COMPLET (9 155 templates, vision utilisateur du
18/07) : chaque demande retrouve LE template précis — certifié ou non — qui lui
ressemble, et sa structure + points d'attention guident la génération.
Un template non certifié GUIDE (chaîne de nœuds, services, pièges) mais n'est
jamais copié aveuglément : la chaîne déterministe et le banc restent le filtre."""
from __future__ import annotations

import json
import pathlib
import re

CAT = pathlib.Path(__file__).parent.parent / "data" / "catalogue_templates.jsonl"
_CACHE: dict = {"mtime": 0, "entries": []}

_STOP = {"avec", "pour", "dans", "vers", "chaque", "quand", "tous", "toutes",
         "matin", "soir", "puis", "envoie", "envoyer", "crée", "creer", "faire",
         "mets", "ajoute", "nouveau", "nouvelle", "notification"}

# PASSERELLE FR->EN : le catalogue vient du marché anglophone, les demandes sont
# en français — sans alias, « factures » ne retrouve jamais « invoice » (vu au test).
_FR_EN = {
    "facture": ("invoice", "billing"), "factures": ("invoice", "invoices"),
    "avis": ("review", "reviews"), "devis": ("quote", "proposal"),
    "commande": ("order",), "commandes": ("orders",),
    "client": ("customer", "client", "contact"), "clients": ("customers", "clients"),
    "prospect": ("lead",), "prospects": ("leads",),
    "résumé": ("summary", "digest"), "résume": ("summary", "summarize"),
    "veille": ("monitoring", "digest", "news"), "rappel": ("reminder",),
    "relance": ("follow", "reminder"), "relances": ("follow", "reminders"),
    "tableur": ("sheet", "sheets"), "feuille": ("sheet",),
    "courriel": ("email",), "mail": ("email", "gmail"), "email": ("gmail",),
    "quotidien": ("daily",), "hebdomadaire": ("weekly",),
    "réunion": ("meeting",), "rendez": ("appointment", "booking", "calendar"),
    "candidature": ("application", "applicant"), "recrutement": ("hiring", "recruitment"),
    "stock": ("inventory",), "paiement": ("payment",), "paiements": ("payments",),
    "vente": ("sales", "sale"), "ventes": ("sales",),
    "dossier": ("folder",), "fichier": ("file",), "fichiers": ("files",),
    "pièce": ("attachment",), "jointe": ("attachment",), "jointes": ("attachments",),
    "contrat": ("contract",), "salarié": ("employee",), "salariés": ("employees",),
    "tâche": ("task",), "tâches": ("tasks",), "billet": ("ticket",),
    "météo": ("weather",), "actualité": ("news",), "actualités": ("news",),
}


def _entries() -> list[dict]:
    try:
        mt = CAT.stat().st_mtime
    except OSError:
        return []
    if mt != _CACHE["mtime"]:
        _CACHE["entries"] = [json.loads(l) for l in open(CAT) if l.strip()]
        _CACHE["mtime"] = mt
    return _CACHE["entries"]


def retrouver(ask: str, k: int = 2) -> list[dict]:
    """Meilleurs templates du catalogue pour la demande (score service+mots+déclencheur)."""
    a = ask.lower()
    mots = set(re.findall(r"[a-zà-ÿ]{4,}", a)) - _STOP
    for m in list(mots):
        mots.update(_FR_EN.get(m, ()))
    recur = any(m in a for m in ("chaque", "tous les", "quotidien", "matin",
                                 "hebdo", "daily"))
    hook = any(m in a for m in ("formulaire", "webhook", "reçois", "recois",
                                "soumission", "arrive", "nouveau", "nouvelle"))
    scored = []
    for e in _entries():
        # service normalisé : « zohocrm » doit matcher « CRM Zoho » (racine sans
        # suffixe crm/api ; vu au test : Zoho manqué, RSS-Telegram servi à la place)
        sc = 0.0
        for s in e.get("services") or []:
            root = re.sub(r"(crm|api|oauth.*|trigger)$", "", s)
            gsuf = root[6:] if root.startswith("google") and len(root) > 9 else ""
            if (s in a or (len(root) >= 4 and root in a)
                    or (gsuf and gsuf in a)          # googlesheets -> « sheets »
                    or root in mots or s in mots):    # alias FR->EN (email->gmail)
                sc += 2.0
        sc += 0.5 * len(mots & set(e.get("mots_cles") or []))
        if recur and e.get("declencheur") == "planifié":
            sc += 1.5
        if hook and e.get("declencheur") in ("webhook", "événement"):
            sc += 1.0
        if e.get("certifie"):
            sc += 1.0
        if sc >= 4.0:
            scored.append((sc, e))
    scored.sort(key=lambda x: (-x[0], -(x[1].get("vues") or 0)))
    out = []
    for sc, e in scored[:k]:
        e = dict(e)
        e["_score"] = sc
        out.append(e)
    return out


def bloc_references(ask: str, k: int = 2) -> str:
    """Bloc de prompt : références du marché (structure + points d'attention)."""
    refs = retrouver(ask, k)
    if not refs:
        return ""
    out = ["\n\n=== RÉFÉRENCES DU MARCHÉ (guide de structure — points d'attention "
           "à RESPECTER, ne PAS copier aveuglément) ==="]
    for e in refs:
        statut = "CERTIFIÉ (exécuté vert)" if e.get("certifie") else "non certifié"
        out.append(f"— « {e.get('nom')} » [{statut}, {e.get('taille')} nœuds, "
                   f"déclencheur {e.get('declencheur')}]")
        if e.get("chaine"):
            out.append(f"  chaîne : {e['chaine'][:160]}")
        for pa in (e.get("points_attention") or [])[:3]:
            out.append(f"  ⚠ {pa}")
    return "\n".join(out)
