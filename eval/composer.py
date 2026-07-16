"""COMPOSEUR — assembler des workflows one-shot depuis des FRAGMENTS PROUVÉS.

L'idée (Loeis, 16/07) : un workflow n'est qu'un assemblage de CATÉGORIES de modules ;
les structures existent déjà dans les graphes prouvés ; il suffit de savoir lesquelles
associer pour une demande donnée, et de faire le câblage. Miné sur 118 recettes vertes :
~8 catégories couvrent tout, archétype dominant DÉCLENCHEUR→SOURCE→TRANSFORM→(IA)→
ENVOI(→STOCKAGE).

Chaque FRAGMENT est un sous-graphe découpé dans un artefact PROUVÉ EN EXÉCUTION RÉELLE
(le graphe CRM, vert ×2 sur le n8n doré) : ses nœuds, ses connexions internes, son nœud
d'entrée et son nœud de sortie. Composer = instancier les fragments choisis et câbler
sortie(k) -> entrée(k+1). Le modèle ne fournit que le CHOIX des fragments et les valeurs
métier (slots) — jamais la structure, jamais le code. One-shot par construction là où le
vocabulaire couvre la demande.
"""
from __future__ import annotations

import json
import pathlib

HERE = pathlib.Path(__file__).parent
sys_path_added = False


def _skeleton_wf() -> dict:
    """Le graphe CRM prouvé (source des fragments), depuis la bibliothèque de squelettes."""
    import sys
    global sys_path_added
    if not sys_path_added:
        sys.path.insert(0, str(HERE))
        sys_path_added = True
    from skeleton_lib import STORE
    for line in STORE.read_text().splitlines():
        if not line.strip():
            continue
        e = json.loads(line)
        if "Relance CRM" in (e.get("intent") or ""):
            return e["workflow"]
    raise RuntimeError("squelette CRM prouvé introuvable")


# FRAGMENTS : découpage du graphe prouvé. entry = où arrive le flux amont ;
# exit = d'où repart le flux aval ; extra_from_trigger = entrées secondaires à câbler
# sur le déclencheur (ex : la branche lecture de la dédup part du cron en parallèle).
FRAGMENTS: dict = {
    "declencheur_cron": {
        "nodes": ["Chaque jour 8h30 Paris"],
        "entry": None, "exit": "Chaque jour 8h30 Paris",
        "categorie": "DECLENCHEUR",
        "desc": "cron quotidien (heure = valeur métier)"},
    "source_hubspot": {
        "nodes": ["Lire contacts HubSpot"],
        "entry": "Lire contacts HubSpot", "exit": "Lire contacts HubSpot",
        "categorie": "SOURCE",
        "desc": "lit les contacts HubSpot (API search, retry)"},
    "transform_filtre_age": {
        "nodes": ["Calculer ancienneté et filtrer"],
        "entry": "Calculer ancienneté et filtrer", "exit": "Calculer ancienneté et filtrer",
        "categorie": "TRANSFORM",
        "desc": "normalise les contacts + filtre par ancienneté (jours = valeur métier)"},
    "memoire_dedup_sheet": {
        "nodes": ["Trouver feuille (lecture) 1", "Id feuille (lecture) 1",
                  "Lire Sheet Relances CRM", "Marquer déjà relancés -30j",
                  "IF contacts à traiter"],
        "entry": "Marquer déjà relancés -30j", "exit": "IF contacts à traiter",
        "extra_from_trigger": ["Trouver feuille (lecture) 1"],
        "categorie": "MEMOIRE",
        "desc": "déduplique contre un Sheet de mémoire (fenêtre jours = valeur métier)"},
    "ia_score_et_brouillon": {
        "nodes": ["IA Scoring Gemini", "Parser scoring IA", "IF contact chaud",
                  "IA Rédaction email relance", "Parser brouillon relance",
                  "Merge chauds et non-chauds"],
        "entry": "IA Scoring Gemini", "exit": "Merge chauds et non-chauds",
        "categorie": "IA",
        "desc": "score chaque item par IA + rédige un brouillon pour les chauds"},
    "recap_email": {
        "nodes": ["Agréger tous les contacts traités", "Préparer email de synthèse",
                  "Envoyer email synthèse"],
        "entry": "Agréger tous les contacts traités", "exit": "Envoyer email synthèse",
        "categorie": "ENVOI",
        "desc": "agrège tous les items et envoie le récap email (destinataire = valeur métier)"},
    "journal_sheet": {
        "nodes": ["Préparer lignes Sheet", "Trouver feuille 1", "Id feuille 1",
                  "Feuille 1 existe ?", "Feuille (id) 1", "Créer Sheet si absent",
                  "Ajouter lignes Sheet Relances CRM"],
        "entry": "Préparer lignes Sheet", "exit": "Ajouter lignes Sheet Relances CRM",
        "categorie": "STOCKAGE",
        "desc": "journalise les items dans un Sheet (trouver-ou-créer, idempotent)"},
}

# CHAÎNES CONNUES : demande-archétype -> fragments, dans l'ordre. (Miné + CRM prouvé.)
CHAINES: dict = {
    "crm_complet": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                    "memoire_dedup_sheet", "ia_score_et_brouillon", "recap_email",
                    "journal_sheet"],
    "source_vers_recap": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                          "recap_email"],
    "source_score_recap": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                           "ia_score_et_brouillon", "recap_email"],
}


def compose(chaine: list) -> dict:
    """Assemble un workflow depuis une liste de fragments prouvés. Structure et code
    sortent du graphe certifié ; seul le câblage inter-fragments est construit ici —
    et il est déterministe."""
    src = _skeleton_wf()
    byname = {n["name"]: n for n in src["nodes"]}
    conns_src = src.get("connections") or {}
    nodes, conns = [], {}
    frags = [FRAGMENTS[k] for k in chaine]
    trigger_name = None
    for f in frags:
        for nm in f["nodes"]:
            nodes.append(json.loads(json.dumps(byname[nm])))
        # connexions INTERNES au fragment (entre ses propres nœuds)
        inset = set(f["nodes"])
        for s, cc in conns_src.items():
            if s not in inset:
                continue
            kept = []
            for out in (cc.get("main") or []):
                kept.append([l for l in (out or [])
                             if l and l.get("node") in inset])
            if any(kept):
                conns[s] = {"main": kept}
        if f["categorie"] == "DECLENCHEUR":
            trigger_name = f["exit"]
    # câblage INTER-fragments : sortie(k) -> entrée(k+1)
    for a, b in zip(frags, frags[1:]):
        if b["entry"] is None:
            continue
        conns.setdefault(a["exit"], {}).setdefault("main", [[]])
        if not conns[a["exit"]]["main"]:
            conns[a["exit"]]["main"] = [[]]
        conns[a["exit"]]["main"][0].append(
            {"node": b["entry"], "type": "main", "index": 0})
        # entrées secondaires à brancher sur le déclencheur (branche parallèle prouvée)
        for extra in b.get("extra_from_trigger") or []:
            if trigger_name:
                conns.setdefault(trigger_name, {}).setdefault("main", [[]])
                conns[trigger_name]["main"][0].append(
                    {"node": extra, "type": "main", "index": 0})
    # CONTRATS INTER-FRAGMENTS : un fragment peut référencer par $('X') un nœud d'un
    # AUTRE fragment de son graphe d'origine (ex : le parser IA lit la sortie de la
    # dédup). Si ce fragment-là n'est pas dans la chaîne, la référence pend -> crash.
    # Câblage déterministe : toute référence $('X') vers un nœud absent est remappée
    # vers la SORTIE DU FRAGMENT AMONT (c'est lui qui fournit les items désormais).
    import re as _re
    valid = {n["name"] for n in nodes}
    upstream_exit = {}
    for a, b in zip(frags, frags[1:]):
        for nm in b["nodes"]:
            upstream_exit[nm] = a["exit"]
    remapped = 0
    for n in nodes:
        up = upstream_exit.get(n["name"])
        if not up:
            continue
        blob = json.dumps(n.get("parameters") or {}, ensure_ascii=False)
        refs = set(_re.findall(r"\$\(\s*['\"]([^'\"]+)['\"]\s*\)", blob))
        dead = [r for r in refs if r not in valid]
        if not dead:
            continue
        for r in dead:
            blob = blob.replace(f"$('{r}')", f"$('{up}')").replace(
                f'$("{r}")', f"$('{up}')")
            remapped += 1
        n["parameters"] = json.loads(blob)
    return {"name": "Workflow composé (fragments prouvés)",
            "nodes": nodes, "connections": conns,
            "settings": {"executionOrder": "v1"}}


if __name__ == "__main__":
    import sys
    ch = sys.argv[1] if len(sys.argv) > 1 else "source_vers_recap"
    wf = compose(CHAINES[ch])
    print(json.dumps(wf, ensure_ascii=False))
