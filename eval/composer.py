"""COMPOSEUR — assembler des workflows one-shot depuis des FRAGMENTS PROUVÉS.

L'idée (Loeis, 16/07) : un workflow n'est qu'un assemblage de CATÉGORIES de modules ;
les structures existent déjà dans les graphes prouvés ; il suffit de savoir lesquelles
associer pour une demande donnée, et de faire le câblage. Miné sur 118 recettes vertes :
~8 catégories couvrent tout, archétype dominant DÉCLENCHEUR→SOURCE→TRANSFORM→(IA)→
ENVOI(→STOCKAGE).

v2 : fragments MULTI-SOURCES. Chaque fragment est découpé dans un squelette PROUVÉ EN
EXÉCUTION RÉELLE de la bibliothèque (CRM vert ×2, leads webhook prouvé de bout en bout,
veille tarifs, notification Slack). Composer = instancier les fragments choisis et câbler
sortie(k) -> entrée(k+1) — y compris les chaînes INTER-squelettes (webhook+IA+Slack...)
qui n'existent dans aucun squelette entier : c'est ça, la croissance du vocabulaire.
Le modèle ne fournit que le CHOIX de la chaîne et les valeurs métier (slots) — jamais la
structure, jamais le code.

Garde-fous : toutes les connexions INTERNES d'un fragment sont copiées (main ET
ai_languageModel — le lien modèle->agent était invisible en v0) ; collision de noms entre
fragments -> ValueError (l'appelant retombe sur la génération : jamais un graphe cassé) ;
si un squelette source a été remplacé par la promotion automatique (noms changés),
KeyError -> même retombée propre.
"""
from __future__ import annotations

import json
import pathlib

HERE = pathlib.Path(__file__).parent
sys_path_added = False

# clés de squelette source : sous-chaîne UNIQUE de l'intent dans data/skeletons.jsonl
SRC_CRM = "Relance CRM"
SRC_LEADS = "agent+lmchatgooglegemini"
SRC_VEILLE = "googlegemini+code+gmail+httprequest+scheduletrigger+set"
SRC_SLACK = "code+httprequest+if+respondtowebhook+set+slack+webhook"


_LIB_CACHE: tuple | None = None


def _lib() -> list:
    import sys
    global sys_path_added, _LIB_CACHE
    if not sys_path_added:
        sys.path.insert(0, str(HERE))
        sys_path_added = True
    from skeleton_lib import STORE
    mt = STORE.stat().st_mtime
    if _LIB_CACHE and _LIB_CACHE[0] == mt:
        return _LIB_CACHE[1]
    lib = [json.loads(l) for l in STORE.read_text().splitlines() if l.strip()]
    _LIB_CACHE = (mt, lib)
    return lib


def _src_wf(match: str, must_have=()) -> dict:
    """Squelette prouvé dont l'intent contient `match` ET qui porte les nœuds
    demandés. La bibliothèque grossit toute seule (certification) : plusieurs
    intents peuvent contenir la même sous-chaîne — les noms de nœuds du fragment
    départagent (vu en réel : 4 squelettes matchant « agent+lmchatgooglegemini »)."""
    fallback = None
    need = set(must_have)
    for e in _lib():
        if match not in (e.get("intent") or ""):
            continue
        wf = e["workflow"]
        if not need:
            return wf
        names = {n.get("name") for n in wf.get("nodes") or []}
        if need <= names:
            return wf
        if fallback is None:
            fallback = wf
    raise KeyError(f"squelette source absent de la bibliothèque : {match}")


# FRAGMENTS : découpage des graphes prouvés. src = squelette d'origine ; entry = où
# arrive le flux amont (None pour un déclencheur) ; exit = d'où repart le flux aval ;
# extra_from_trigger = entrées secondaires à câbler sur le déclencheur.
FRAGMENTS: dict = {
    # ── source : CRM (vert ×2) ──────────────────────────────────────────────
    "declencheur_cron": {
        "src": SRC_CRM, "nodes": ["Chaque jour 8h30 Paris"],
        "entry": None, "exit": "Chaque jour 8h30 Paris",
        "categorie": "DECLENCHEUR",
        "desc": "cron quotidien (heure = valeur métier)"},
    "source_hubspot": {
        "src": SRC_CRM, "nodes": ["Lire contacts HubSpot"],
        "entry": "Lire contacts HubSpot", "exit": "Lire contacts HubSpot",
        "categorie": "SOURCE",
        "desc": "lit les contacts HubSpot (API search, retry)"},
    "transform_filtre_age": {
        "src": SRC_CRM, "nodes": ["Calculer ancienneté et filtrer"],
        "entry": "Calculer ancienneté et filtrer", "exit": "Calculer ancienneté et filtrer",
        "categorie": "TRANSFORM",
        "desc": "normalise les contacts + filtre par ancienneté (jours = valeur métier)"},
    "memoire_dedup_sheet": {
        "src": SRC_CRM,
        "nodes": ["Trouver feuille (lecture) 1", "Id feuille (lecture) 1",
                  "Lire Sheet Relances CRM", "Marquer déjà relancés -30j",
                  "IF contacts à traiter"],
        "entry": "Marquer déjà relancés -30j", "exit": "IF contacts à traiter",
        "extra_from_trigger": ["Trouver feuille (lecture) 1"],
        "categorie": "MEMOIRE",
        "desc": "déduplique contre un Sheet de mémoire (fenêtre jours = valeur métier)"},
    "ia_score_et_brouillon": {
        "src": SRC_CRM,
        "nodes": ["IA Scoring Gemini", "Parser scoring IA", "IF contact chaud",
                  "IA Rédaction email relance", "Parser brouillon relance",
                  "Merge chauds et non-chauds"],
        "entry": "IA Scoring Gemini", "exit": "Merge chauds et non-chauds",
        "categorie": "IA",
        "desc": "score chaque item par IA + rédige un brouillon pour les chauds"},
    "recap_email": {
        "src": SRC_CRM,
        "nodes": ["Agréger tous les contacts traités", "Préparer email de synthèse",
                  "Envoyer email synthèse"],
        "entry": "Agréger tous les contacts traités", "exit": "Envoyer email synthèse",
        "categorie": "ENVOI",
        "desc": "agrège tous les items et envoie le récap email (destinataire = valeur métier)"},
    "journal_sheet": {
        "src": SRC_CRM,
        "nodes": ["Préparer lignes Sheet", "Trouver feuille 1", "Id feuille 1",
                  "Feuille 1 existe ?", "Feuille (id) 1", "Créer Sheet si absent",
                  "Ajouter lignes Sheet Relances CRM"],
        "entry": "Préparer lignes Sheet", "exit": "Ajouter lignes Sheet Relances CRM",
        "categorie": "STOCKAGE",
        "desc": "journalise les items dans un Sheet (trouver-ou-créer, idempotent)"},
    # ── source : leads webhook (prouvé de bout en bout au réel) ─────────────
    "declencheur_webhook": {
        "src": SRC_LEADS, "nodes": ["Webhook entrant lead"],
        "entry": None, "exit": "Webhook entrant lead",
        "categorie": "DECLENCHEUR",
        "desc": "webhook entrant (chemin = valeur métier)"},
    "validation_champs": {
        "src": SRC_LEADS,
        "nodes": ["Structurer lead entrant", "Valider champs requis",
                  "Formater rejet", "Répondre rejet"],
        "entry": "Structurer lead entrant", "exit": "Valider champs requis",
        "categorie": "TRANSFORM",
        "desc": "structure les champs reçus + rejette proprement si invalide "
                "(champs requis = valeur métier)"},
    "ia_agent_extraction": {
        "src": SRC_LEADS,
        "nodes": ["Préparer prompt IA", "Agent qualification lead", "Modèle Gemini",
                  "Extraire analyse + prioriser"],
        "entry": "Préparer prompt IA", "exit": "Extraire analyse + prioriser",
        "categorie": "IA",
        "desc": "analyse chaque item par agent IA (prompt = valeur métier) et extrait "
                "un JSON structuré priorisé"},
    "stockage_sheet_trouvercreer": {
        "src": SRC_LEADS,
        "nodes": ["Trouver feuille 1", "Id feuille 1", "Feuille 1 existe ?",
                  "Feuille (id) 1", "Créer Google Sheet CRM", "Écrire lead dans Sheet"],
        "entry": "Trouver feuille 1", "exit": "Écrire lead dans Sheet",
        "categorie": "STOCKAGE",
        "desc": "écrit chaque item dans un Sheet (trouver-ou-créer par nom, idempotent)"},
    "reponse_succes": {
        "src": SRC_LEADS, "nodes": ["Confirmer succès"],
        "entry": "Confirmer succès", "exit": "Confirmer succès",
        "categorie": "REPONSE",
        "desc": "répond au webhook en JSON (statut + champs utiles)"},
    # ── source : veille page web (prouvé) ───────────────────────────────────
    "declencheur_cron_matin": {
        "src": SRC_VEILLE, "nodes": ["Déclencheur quotidien 8h"],
        "entry": None, "exit": "Déclencheur quotidien 8h",
        "categorie": "DECLENCHEUR",
        "desc": "cron quotidien matin (heure = valeur métier)"},
    "source_page_web": {
        "src": SRC_VEILLE,
        "nodes": ["Configurer les paramètres", "Récupérer la page tarifs",
                  "Extraire le contenu texte"],
        "entry": "Configurer les paramètres", "exit": "Extraire le contenu texte",
        "categorie": "SOURCE",
        "desc": "va chercher une page web (URL = valeur métier) et en extrait le texte"},
    "ia_resume_gemini": {
        "src": SRC_VEILLE, "nodes": ["Résumé par IA"],
        "entry": "Résumé par IA", "exit": "Résumé par IA",
        "categorie": "IA",
        "desc": "résume/analyse le contenu par IA (consigne = valeur métier)"},
    "envoi_email_recap": {
        "src": SRC_VEILLE,
        "nodes": ["Préparer email", "Envoyer email Gmail", "Confirmation"],
        "entry": "Préparer email", "exit": "Confirmation",
        "categorie": "ENVOI",
        "desc": "met en forme et envoie l'email (destinataire/objet = valeurs métier)"},
    # ── source : notification Slack (prouvé) ────────────────────────────────
    "notif_slack": {
        "src": SRC_SLACK,
        "nodes": ["Preparer Notification Slack", "Notifier Agent Slack"],
        "entry": "Preparer Notification Slack", "exit": "Notifier Agent Slack",
        "categorie": "ENVOI",
        "desc": "met en forme et poste un message Slack (canal = valeur métier)"},
}

# CHAÎNES CONNUES : demande-archétype -> fragments, dans l'ordre. Les 3 premières datent
# du v0 (CRM). Les suivantes viennent des squelettes prouvés par la campagne — dont des
# chaînes INTER-squelettes qui n'existent dans aucun graphe entier.
# RÈGLE : toute chaîne contenant validation_champs (qui répond au webhook côté rejet)
# DOIT finir par reponse_succes, sinon l'appelant du webhook attend indéfiniment.
CHAINES: dict = {
    "crm_complet": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                    "memoire_dedup_sheet", "ia_score_et_brouillon", "recap_email",
                    "journal_sheet"],
    "source_vers_recap": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                          "recap_email"],
    "source_score_recap": ["declencheur_cron", "source_hubspot", "transform_filtre_age",
                           "ia_score_et_brouillon", "recap_email"],
    "webhook_ia_stockage": ["declencheur_webhook", "validation_champs",
                            "ia_agent_extraction", "stockage_sheet_trouvercreer",
                            "reponse_succes"],
    "webhook_vers_stockage": ["declencheur_webhook", "validation_champs",
                              "stockage_sheet_trouvercreer", "reponse_succes"],
    "veille_page_resume_email": ["declencheur_cron_matin", "source_page_web",
                                 "ia_resume_gemini", "envoi_email_recap"],
    "veille_page_email": ["declencheur_cron_matin", "source_page_web",
                          "envoi_email_recap"],
    "veille_page_resume_slack": ["declencheur_cron_matin", "source_page_web",
                                 "ia_resume_gemini", "notif_slack"],
    "webhook_ia_email": ["declencheur_webhook", "validation_champs",
                         "ia_agent_extraction", "envoi_email_recap",
                         "reponse_succes"],
    "cron_page_stockage": ["declencheur_cron_matin", "source_page_web",
                           "stockage_sheet_trouvercreer"],
}


_CAT_CACHE: tuple | None = None   # (mtime de skeletons.jsonl, catalogue)


def catalogue() -> dict:
    """Vocabulaire COMPLET : fragments manuels (curés) + fragments MINÉS automatiquement
    dans chaque squelette prouvé de la bibliothèque. Les clés manuelles gagnent.
    Mis en cache sur le mtime de la bibliothèque : avec des centaines de squelettes
    certifiés, re-miner à chaque build coûterait plusieurs secondes."""
    global _CAT_CACHE
    try:
        from skeleton_lib import STORE
        mt = STORE.stat().st_mtime
    except Exception:  # noqa: BLE001
        mt = 0
    if _CAT_CACHE and _CAT_CACHE[0] == mt:
        return _CAT_CACHE[1]
    out = {}
    try:
        from fragment_miner import mine_fragments
        out.update(mine_fragments(_lib()))
    except Exception:  # noqa: BLE001
        pass
    out.update(FRAGMENTS)
    # Les fragments curés historiques précèdent le champ ``services``. Indexe-les
    # aussi à partir de leur clé/description/noms : sinon le fragment Slack certifié
    # serait paradoxalement moins visible qu'un fragment auto récent.
    try:
        from fragment_miner import service_tags
        for key, fragment in out.items():
            if "services" not in fragment:
                evidence = " ".join((key, fragment.get("desc", ""),
                                     " ".join(fragment.get("nodes") or [])))
                fragment["services"] = service_tags(evidence)
    except Exception:  # noqa: BLE001
        pass
    _CAT_CACHE = (mt, out)
    return out


def catalogue_pertinent(ask: str, k: int = 60) -> dict:
    """Sous-catalogue PERTINENT pour une demande : le catalogue complet grossit tout
    seul (certification) — on ne montre au modèle que les fragments dont la
    description/les nœuds recoupent la demande, plus les déclencheurs et une base
    par catégorie. Sinon le menu devient un prompt géant payé à chaque build."""
    cat_ = catalogue()
    if len(cat_) <= k:
        return cat_
    try:
        from skeleton_lib import _tokens
        from fragment_miner import service_tags
    except Exception:  # noqa: BLE001
        return dict(list(cat_.items())[:k])
    q = _tokens(ask)
    required_services = set(service_tags(ask))
    scored = []
    for key, f in cat_.items():
        blob = (key + " " + f.get("desc", "") + " " + " ".join(f.get("nodes") or []))
        s = len(q & _tokens(blob))
        # Garantit qu'un Shopify derrière HTTP Request n'est pas évincé du menu par
        # un fragment CRM dont le texte a davantage de mots ordinaires en commun.
        s += 12 * len(required_services & set(f.get("services") or ()))
        if f["categorie"] == "DECLENCHEUR" or key in FRAGMENTS:
            s += 2      # déclencheurs + fragments curés : toujours candidats
        scored.append((s, key))
    scored.sort(reverse=True)
    keep = {key for _, key in scored[:k]}
    # Une couverture contractuelle ne doit jamais disparaître simplement parce que
    # le catalogue dépasse la fenêtre de prompt. On conserve le meilleur fragment
    # certifié pour chaque service explicitement demandé (au plus un par service).
    for service in required_services:
        for _, key in scored:
            if service in set(cat_[key].get("services") or ()):
                keep.add(key)
                break
    return {key: f for key, f in cat_.items() if key in keep}


# grammaire des transitions minée sur les 9 156 templates du marché : une chaîne
# libre n'est acceptée que si chaque transition de catégories y est courante
_GRAM_CACHE: set | None = None


def _grammaire() -> set:
    global _GRAM_CACHE
    if _GRAM_CACHE is None:
        try:
            a = json.load(open(HERE.parent / "data" / "chain_atlas.json"))
            _GRAM_CACHE = {(t["from"], t["to"]) for t in a.get("transitions") or []
                           if t.get("count", 0) >= 5}
        except Exception:  # noqa: BLE001
            _GRAM_CACHE = set()
    return _GRAM_CACHE


_GCAT = {"MEMOIRE": "TRANSFORM", "REPONSE": "REPONSE"}   # catégories locales -> atlas


def valider_chaine(keys: list, cat_: dict | None = None) -> list:
    """Problèmes d'une chaîne LIBRE (liste vide = valide) : clés connues, un seul
    déclencheur en tête, transitions conformes à la grammaire du marché, et si un
    fragment répond au webhook côté rejet, la chaîne doit finir par une réponse."""
    cat_ = cat_ or catalogue()
    probs = []
    if not keys:
        return ["chaîne vide"]
    unknown = [k for k in keys if k not in cat_]
    if unknown:
        return [f"fragment(s) inconnu(s) : {', '.join(unknown[:4])}"]
    frs = [cat_[k] for k in keys]
    if frs[0]["categorie"] != "DECLENCHEUR":
        probs.append("la chaîne doit commencer par un DECLENCHEUR")
    if any(f["categorie"] == "DECLENCHEUR" for f in frs[1:]):
        probs.append("un seul déclencheur, en tête")
    g = _grammaire()
    if g:
        for a, b in zip(frs, frs[1:]):
            ca = _GCAT.get(a["categorie"], a["categorie"])
            cb = _GCAT.get(b["categorie"], b["categorie"])
            if ca != cb and (ca, cb) not in g:
                probs.append(f"transition inhabituelle {ca}->{cb} "
                             "(jamais vue assez sur le marché)")
    has_respond = any(f.get("has_respond") or
                      k == "validation_champs" for k, f in zip(keys, frs))
    is_webhook = "webhook" in json.dumps(frs[0].get("nodes") or []).lower() or \
                 "webhook" in keys[0]
    if is_webhook and has_respond and frs[-1]["categorie"] != "REPONSE" \
            and not (frs[-1].get("has_respond")):
        probs.append("un fragment répond au webhook (rejet) : la chaîne doit "
                     "finir par une RÉPONSE succès")
    return probs


def compose(chaine: list, cat_: dict | None = None) -> dict:
    """Assemble un workflow depuis une liste de fragments prouvés. Structure et code
    sortent des graphes certifiés ; seul le câblage inter-fragments est construit ici —
    et il est déterministe. Collision de noms entre fragments -> RENOMMAGE
    déterministe (suffixe (2), (3)...) appliqué aux nœuds, aux connexions internes et
    aux références $('...') du fragment — c'est ce qui permet les chaînes longues et
    la réutilisation d'un même fragment. Lève KeyError si un squelette source a
    changé : l'appelant retombe sur la génération, jamais sur un graphe cassé."""
    cat_ = cat_ or catalogue()
    frags_def = [cat_[k] for k in chaine]
    srcs: dict[str, dict] = {}
    nodes, conns = [], {}
    seen: set = set()
    frags = []        # instances (entry/exit/extra renommés)
    trigger_name = None
    for f in frags_def:
        _ck = (f["src"], tuple(sorted(f["nodes"])))
        src = srcs.get(_ck)
        if src is None:
            src = srcs[_ck] = _src_wf(f["src"], f["nodes"])
        byname = {n["name"]: n for n in src["nodes"]}
        conns_src = src.get("connections") or {}
        # RENOMMAGE anti-collision, déterministe
        ren = {}
        for nm in f["nodes"]:
            if nm not in byname:
                raise KeyError(f"nœud absent du squelette source : {nm}")
            new = nm
            i = 2
            while new in seen:
                new = f"{nm} ({i})"
                i += 1
            ren[nm] = new
            seen.add(new)
        inst = {**f,
                "entry": ren.get(f.get("entry")) if f.get("entry") else None,
                "exit": ren[f["exit"]],
                "placed": [ren[nm] for nm in f["nodes"]],
                "extra_from_trigger": [ren[x] for x in
                                       (f.get("extra_from_trigger") or [])
                                       if x in ren]}
        frags.append(inst)
        for nm in f["nodes"]:
            blob = json.dumps(byname[nm], ensure_ascii=False)
            for old, new in ren.items():
                if old != new:
                    blob = blob.replace(f"$('{old}')", f"$('{new}')").replace(
                        f'$("{old}")', f"$('{new}')")
            node = json.loads(blob)
            node["name"] = ren[nm]
            nodes.append(node)
        # connexions INTERNES au fragment — TOUS les types (main, ai_languageModel...)
        inset = set(f["nodes"])
        for s, cc in conns_src.items():
            if s not in inset:
                continue
            kept_all = {}
            for ctype, outs in cc.items():
                kept = [[{**l, "node": ren[l["node"]]}
                         for l in (out or []) if l and l.get("node") in inset]
                        for out in (outs or [])]
                if any(kept):
                    kept_all[ctype] = kept
            if kept_all:
                cur = conns.setdefault(ren[s], {})
                for ctype, kept in kept_all.items():
                    cur[ctype] = kept
        if f["categorie"] == "DECLENCHEUR":
            trigger_name = inst["exit"]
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
        for nm in b["placed"]:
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
