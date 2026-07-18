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
    "emails": ("gmail", "email"), "mails": ("gmail",),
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
        elif e.get("argent"):
            sc += 0.6    # niveau ARGENT : propre statiquement, jamais exécuté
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
        statut = ("CERTIFIÉ (exécuté vert)" if e.get("certifie")
                  else "ARGENT — propre statiquement, JAMAIS exécuté : adapte ET "
                       "vérifie chaque configuration" if e.get("argent")
                  else "non certifié")
        out.append(f"— « {e.get('nom')} » [{statut}, {e.get('taille')} nœuds, "
                   f"déclencheur {e.get('declencheur')}]")
        if e.get("chaine"):
            out.append(f"  chaîne : {e['chaine'][:160]}")
        for pa in (e.get("points_attention") or [])[:3]:
            out.append(f"  ⚠ {pa}")
    return "\n".join(out)


# ==== FACETTES (vision utilisateur 18/07) : a+b+c+d = w ====================
# a = déclencheur, b = sources (d'où viennent les données), c = transformations,
# d = sorties (où ça atterrit). La demande+questions+plan forment la même
# fonction ; on matche PAR FACETTE et on peut lier des morceaux de templates
# DIFFÉRENTS — la diversité (8 707 structures uniques) devient un jeu de briques.

_SRC_NODES = ("httprequest", "rssfeedread", "gmail", "googlesheets", "googledrive",
              "notion", "airtable", "postgres", "mysql", "hubspot", "stripe")
_OUT_NODES = ("gmail", "slack", "telegram", "googlesheets", "notion", "googledocs",
              "googlecalendar", "discord", "airtable", "respondtowebhook")


def facettes(entry: dict) -> dict:
    """Décompose la chaîne d'un template en facettes a/b/c/d."""
    # la chaîne garde la casse d'origine (scheduleTrigger, googleSheets) : tout
    # en minuscules sinon « trigger »/« googlesheets » ne matchent jamais (vu au test)
    ch = [t.lower() for t in (entry.get("chaine") or "").split(">") if t]
    decl = next((t for t in ch if "trigger" in t or t == "webhook"), "manuel")
    # position : un même type (sheets) est SOURCE en amont, SORTIE en aval
    mid = len(ch) / 2 or 1
    srcs = sorted({t for i, t in enumerate(ch)
                   if t in _SRC_NODES and i <= mid})
    outs = sorted({t for i, t in enumerate(ch)
                   if t in _OUT_NODES and i > mid})
    trans = sorted({t for t in ch if t in ("code", "set", "if", "merge", "filter",
                                           "splitout", "aggregate", "summarize")
                    or "agent" in t or "lmchat" in t or "gemini" in t})
    return {"declencheur": decl, "sources": srcs, "transformations": trans,
            "sorties": outs}


def retrouver_par_facettes(ask: str, contexte: str = "", k: int = 1) -> dict:
    """Pour chaque facette, LE template qui la sert le mieux (peut différer par
    facette). contexte = réponses aux questions + plan, même fonction que la demande."""
    q = f"{ask} {contexte}".lower()
    mots = set(re.findall(r"[a-zà-ÿ]{4,}", q)) - _STOP
    for m in list(mots):
        mots.update(_FR_EN.get(m, ()))
    recur = any(m in q for m in ("chaque", "tous les", "quotidien", "matin", "daily"))
    best = {"declencheur": None, "sources": None, "transformations": None,
            "sorties": None}
    score = {f: 0.0 for f in best}
    for e in _entries():
        fx = facettes(e)
        # déclencheur : si la demande est récurrente, SEULS les templates planifiés
        # concourent (calibrage : une démo manuelle certifiée gagnait à tort)
        if recur and "scheduletrigger" not in fx["declencheur"] \
                and "cron" not in fx["declencheur"]:
            sc_d = 0.0
        else:
            sc_d = (2.0 if recur else 0.5) + (0.5 if e.get("certifie") else 0.0)
        sc_s = sum(2.0 for s in fx["sources"] if s in q or s[:5] in q or s in mots)
        sc_o = sum(2.0 for s in fx["sorties"] if s in q or s[:5] in q or s in mots)
        sc_t = 0.5 * len(mots & set(e.get("mots_cles") or []))
        _d_tot = 0.0 if (recur and sc_d == 0.0) else sc_d + sc_t / 2
        for f, sc in (("declencheur", _d_tot), ("sources", sc_s + sc_t / 2),
                      ("transformations", sc_t), ("sorties", sc_o + sc_t / 2)):
            if sc > score[f]:
                score[f] = sc
                best[f] = e
    return {f: {"template": (e.get("nom") or "")[:70], "certifie": e.get("certifie"),
                "facette": facettes(e).get(f), "score": round(score[f], 1)}
            for f, e in best.items() if e}


def bloc_facettes(ask: str, contexte: str = "") -> str:
    """Bloc de prompt : la meilleure brique du marché PAR FACETTE."""
    r = retrouver_par_facettes(ask, contexte)
    if not r:
        return ""
    out = ["\n\n=== BRIQUES DU MARCHÉ PAR FACETTE (assemble : chaque partie vient "
           "du template qui la fait le MIEUX) ==="]
    noms = {"declencheur": "a) déclencheur", "sources": "b) sources",
            "transformations": "c) traitement", "sorties": "d) sorties"}
    for f, d in r.items():
        out.append(f"{noms[f]} : {d['facette']} — d'après « {d['template']} »"
                   + (" [certifié]" if d.get("certifie") else ""))
    return "\n".join(out)
