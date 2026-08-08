"""BOUCLE DE FEEDBACK FERMÉE — côté DIAGNOSTIC (déterministe, sans LLM, sans risque).

Le problème structurel (mesuré) : lessons_queue accumule 248+ échecs mais rien ne les
convertit en amélioration ; seul un humain, en lançant un CLI, regarde les 40 derniers.
Résultat : le système ne progresse que quand quelqu'un est dans la boucle -> on repasse
36000 fois sur les mêmes bugs.

Ce module ferme la MOITIÉ DIAGNOSTIC de la boucle, en sécurité totale :
  1. lit TOUTES les leçons (pas les 40 dernières) ;
  2. clusterise chaque échec en CLASSE, de façon déterministe ;
  3. croise chaque classe avec ce qui la COUVRE déjà (classes prod_lint, réparations _fix_,
     blocs code) ;
  4. sort les LACUNES classées par fréquence réelle -> la prochaine amélioration à plus
     fort impact, en continu, sans qu'un humain fouille build par build.

Il ne MODIFIE rien de vivant. La conversion d'une lacune en règle/bloc reste décidée en
amont et passe la batterie de tests avant d'entrer en production (les propositions LLM ne
s'auto-appliquent jamais : c'est la frontière de sécurité, volontaire).
"""
from __future__ import annotations

import json
import pathlib

HERE = pathlib.Path(__file__).parent
LESSONS = HERE / "lessons_queue.jsonl"

# Classes d'échec + COUVERTURE actuelle (mécanismes qui adressent la classe). Une classe
# sans couverture = lacune à combler en priorité (si fréquente).
CLASSES: list[dict] = [
    {"key": "flux_donnees",
     "label": "flux de données : nœud Code qui sort du vide / la mauvaise donnée",
     "match": ["0 élément", "renvoie 0", "amont",
               "hasownproperty", "agrégat", "figé", "source non identifi", "n'en lit qu'une",
               "creux", "hollow", "aucune donnée", "no data", "undefined"],
     "covered_by": ["prod_lint:dataflow (contrats produits/consommés)",
                    "dataflow_fix:canonical_field,unmerged_inputs",
                    "code_blocks:agg_summary,multi_source_union"]},
    {"key": "livrable_substance",
     "label": "substance métier : livrable creux, incomplet ou non transformé",
     "match": ["livrable", "substance", "seed brute", "non transform", "numéro remplacé",
               "numero remplace", "bouche-trou", "contenu métier", "contenu metier"],
     "covered_by": ["output_judge", "runtime_substance_defects"]},
    {"key": "http_api",
     "label": "appel HTTP/API externe (429/5xx/timeout, URL vide)",
     "match": ["http 0", "http 4", "http 5", "429", "timeout", "url", "injoignable",
               "overpass", "rate limit", "réessai", "retry"],
     "covered_by": ["prod_lint:retry", "_fix_flaky_http_retry", "_autofill_urls"]},
    {"key": "sheets_config",
     "label": "google sheets : mapping/append/colonnes/sheetName",
     "match": ["could not get parameter", "column", "colonne", "append", "definebelow",
               "automap", "sheetname", "gid=", "can not get sheet"],
     "covered_by": ["prod_lint:config (defineBelow, sheetName vide)", "_fix_sheets_append",
                    "prod_lint:dataflow (sheetName/documentId lisant clé absente)"]},
    {"key": "idempotence",
     "label": "idempotence : ressource recréée à chaque run / recherche malformée",
     "match": ["idempot", "trouver-ou", "recréé", "chaque run", "dossier drive",
               "bad request", "filefolder", "spreadsheetid"],
     "covered_by": ["prod_lint:idempotence", "_fix_idempotent_storage",
                    "_fix_malformed_idem_search"]},
    {"key": "reference_expr",
     "label": "référence/expression ($('X') cassé, lecture après envoi, préfixe =)",
     "match": ["$(", "référence", "reference", "invalid expression", "hasn't been executed",
               "expression", "préfixe", "prefix"],
     "covered_by": ["prod_lint:reference", "_fix_expression_prefix", "_carry_context"]},
    {"key": "merge_branches",
     "label": "merge/recombinaison de branches (chooseBranch, combine croisé)",
     "match": ["merge", "choosebranch", "branche", "combine", "recombin"],
     "covered_by": ["prod_lint:merge", "_fix_merge_recombine"]},
    {"key": "parse_ia",
     "label": "parsing de réponse IA (Gemini/OpenAI) en JSON",
     "match": ["gemini", "parts", "openai", "gpt", "[object object]", "json.parse",
               "réponse ia", "scoring ia"],
     "covered_by": ["prod_lint:parse", "code_blocks:parse_llm"]},
    {"key": "js_runtime",
     "label": "crash JS à l'exécution dans un nœud Code (type/null/const/return)",
     "match": ["is not a function", "cannot read propert", "assignment to constant",
               "read only property", "doesn't return items", "can't use .first",
               "is not defined", "reading '", ".split"],
     # const/syntaxe attrapés statiquement (node --check -> ligne exacte -> régénération
     # ciblée) ; les erreurs de TYPE (Cannot read undefined) exigent le typage -> non
     # détectables en statique à 0 FP, la barrière live est l'oracle correct (établi).
     "covered_by": ["validator: const + syntaxe (node --check, ligne exacte)",
                    "barrière live: erreurs de type (infaisables en statique proprement)"]},
    {"key": "js_syntax",
     "label": "erreur de syntaxe JS dans un nœud Code",
     "match": ["invalid syntax", "unexpected token", "invalid or unexpected"],
     "covered_by": ["validator: node --check (ligne exacte)"]},
    {"key": "placeholder",
     "label": "valeur d'exemple/placeholder laissée par le générateur",
     "match": ["valeur d'exemple", "laissée par le génér", "votre_", "your_", "placeholder",
               "a_remplacer", "clé api_"],
     "covered_by": ["server: détecteur placeholder (VOTRE_/YOUR_/REPLACE_ME)"]},
    {"key": "n8n_schema",
     "label": "config de nœud invalide / activation n8n refusée / sous-nœud non câblé",
     "match": ["additional properties", "activation n8n", "paramètre requis",
               "chat model sub-node", "must not have", "sub-node must be connected",
               "must be connected and enabled"],
     "covered_by": ["validate/repair + verrou d'activation live"]},
    {"key": "param_vide",
     "label": "paramètre critique résolu à vide/invalide au runtime (sheet '', email, canal)",
     "match": ["with a value of ''", "invalid email", "channel_not_found",
               "could not be found", "resource you are requesting", "multiple matches",
               "introuvable dans"],
     "covered_by": ["prod_lint:dataflow (dead_param_refs, params critiques)"]},
    {"key": "credential",
     "label": "credential/compte manquant ou incohérent",
     "match": ["credential", "compte", "auth", "token account", "oauth", "clé api"],
     "covered_by": ["prod_lint:credential", "_fix_missing_sibling_credential",
                    "reconcile_credentials"]},
    {"key": "catalogue",
     "label": "type de nœud inventé, ou réel mais pas installé sur l'instance",
     "match": ["catalogue", "unrecognized", "type de nœud", "absent du catalog",
               "n'existe pas dans", "inventé", "node_unavailable", "à installer"],
     "covered_by": ["static: type inventé (catalogue réel 1000) ; barrière live: nœud non "
                    "installé -> livraison honnête « installez ce nœud », non-régénérable"]},
    {"key": "structure",
     "label": "structure (noms/ids dupliqués, réf fantôme, auto-boucle)",
     "match": ["en double", "dupliqu", "n'existe pas", "auto-boucle", "self-loop",
               "structure"],
     "covered_by": ["prod_lint:structure (verrou avant déploiement)"]},
]


def _is_gap(covered_by: list) -> bool:
    """Lacune de CONVERGENCE : pas de mécanisme, ou seulement 'détecté au live' (régénère
    sans réparer) / 'pas de garde'. Une classe attrapée ET réparée/assemblée n'est PAS une
    lacune."""
    if not covered_by:
        return True
    txt = " ".join(covered_by).lower()
    return any(m in txt for m in ("non convergé", "pas de garde", "détecté mais"))


def _classify(issue: dict) -> str:
    status = str(issue.get("status") or "").lower()
    message = str(issue.get("msg") or "").lower()
    t = (message + " " + str(issue.get("node") or "") + " " + status).lower()

    # Le statut provient de l'oracle qui a réellement constaté l'échec. Il est plus
    # précis qu'un mot générique tel que « vide » dans le message : sans cette priorité,
    # un sujet d'email vide (configuration) était compté comme flux de données.
    if status == "substance":
        return "livrable_substance"
    if status == "config":
        if any(marker in message for marker in (
                "sheet", "feuille", "documentid", "spreadsheet", "colonne", "column")):
            return "sheets_config"
        return "n8n_schema"
    if status in ("empty", "empty_field", "undefined"):
        return "flux_donnees"
    if status in ("crash", "live", "error") and any(marker in message for marker in (
            "sheet", "feuille", "documentid", "spreadsheet", "can not get sheet")):
        return "sheets_config"
    if status in ("crash", "live", "error") and any(marker in message for marker in (
            "cannot read", "is not defined", "is not a function", "reading '",
            "assignment to constant", "doesn't return items", "can't use .first")):
        return "js_runtime"
    for c in CLASSES:
        if any(m in t for m in c["match"]):
            return c["key"]
    return "non_classe"


def analyze(lessons_path: pathlib.Path | None = None) -> dict:
    """Compte les échecs par classe (toutes les leçons) et croise avec la couverture."""
    p = lessons_path or LESSONS
    if not p.exists():
        return {"total_lessons": 0, "total_issues": 0, "classes": [], "unclassified": 0}
    lessons = [json.loads(l) for l in p.read_text().splitlines() if l.strip()]
    issues = [it for l in lessons for it in l.get("issues", [])]
    counts: dict = {}
    for it in issues:
        k = _classify(it)
        counts[k] = counts.get(k, 0) + 1
    bykey = {c["key"]: c for c in CLASSES}
    rows = []
    for k, n in counts.items():
        c = bykey.get(k)
        rows.append({
            "key": k,
            "label": c["label"] if c else "non classé",
            "count": n,
            "pct": round(100 * n / max(len(issues), 1)),
            "covered_by": c["covered_by"] if c else [],
            "gap": _is_gap(c["covered_by"]) if c else True,
        })
    rows.sort(key=lambda r: -r["count"])
    return {"total_lessons": len(lessons), "total_issues": len(issues),
            "classes": rows, "unclassified": counts.get("non_classe", 0)}


def report_md(res: dict) -> str:
    lines = [f"# Couverture des échecs — {res['total_lessons']} leçons, "
             f"{res['total_issues']} échecs\n",
             "Classé par fréquence réelle. `LACUNE` = classe fréquente sans mécanisme "
             "dédié -> prochaine amélioration à plus fort impact.\n"]
    for r in res["classes"]:
        tag = "  **LACUNE**" if r["gap"] and r["count"] >= 5 else ""
        cov = ", ".join(r["covered_by"]) if r["covered_by"] else "— (rien de dédié)"
        lines.append(f"- **{r['count']}** ({r['pct']}%) {r['label']}{tag}\n"
                     f"    couvert par : {cov}")
    return "\n".join(lines)


def top_gap(res: dict) -> dict | None:
    """La lacune la plus fréquente non couverte (>=5 occurrences), ou None."""
    for r in res["classes"]:
        if r["gap"] and r["count"] >= 5 and r["key"] != "non_classe":
            return r
    return None


def refresh(out_path: pathlib.Path | None = None) -> dict:
    """Recalcule et écrit le rapport. Déterministe, idempotent, sans LLM. Appelé
    automatiquement (throttlé) après l'ajout de leçons -> le système s'auto-diagnostique
    sans qu'un humain lance quoi que ce soit."""
    res = analyze()
    out = out_path or (HERE.parent / "data" / "coverage_report.md")
    out.parent.mkdir(exist_ok=True)
    out.write_text(report_md(res) + "\n")
    return res


if __name__ == "__main__":
    res = analyze()
    print(report_md(res))
    g = top_gap(res)
    print("\n=> Prochaine lacune prioritaire :",
          f"{g['label']} ({g['count']} échecs)" if g else "aucune (tout couvert)")
