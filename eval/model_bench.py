"""BANC DE MODÈLES PAR RÔLE — quel moteur pour quelle tâche, mesuré chez NOUS.

Les benchmarks publics ne mesurent pas notre niche (du JSON n8n exécutable, des
réparations ciblées, des contrats d'architecture). Ici : chaque RÔLE du pipeline a
ses épreuves réelles, notées par nos juges DÉTERMINISTES (parse, prod_lint,
syntaxe V8, micro-exécution, vérité terrain) — aucun LLM ne note un LLM.

Rôles : generation (workflow complet) · code (nœud Code) · plan (contrat
d'architecture) · judge (verdict substance, vérité terrain connue) · questions
(intake JSON). Chaque cellule enregistre score, latence, tokens, euros.

Usage : python3 model_bench.py [--roles generation,code] [--out fichier.json]
Coût total ≈ 0,3-0,5 € (les rôles chers ne testent pas les modèles chers).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))

from harness import gen_openrouter  # noqa: E402
from js_lint import js_syntax_error  # noqa: E402
from node_smoke import smoke_code  # noqa: E402
from prod_lint import lint  # noqa: E402

# $/M tokens (entrée, sortie) — OpenRouter, juillet 2026
PRICES = {
    "deepseek/deepseek-v4-flash": (0.14, 0.28),
    "moonshotai/kimi-k2.5": (0.375, 2.025),
    "moonshotai/kimi-k2.7-code": (0.72, 3.50),
    "minimax/minimax-m3": (0.60, 2.40),
    "moonshotai/kimi-k3": (3.00, 15.00),
    "anthropic/claude-sonnet-5": (2.00, 10.00),   # promo jusqu'au 31/08
    "deepseek/deepseek-v4-pro": (0.60, 2.20),
    "poolside/laguna-xs-2.1": (0.30, 1.20),
    "mistralai/devstral-2512": (0.10, 0.30),
    "z-ai/glm-5.2": (1.40, 4.40),
    "qwen/qwen3.7-max": (1.25, 3.75),
}

# quels modèles concourent par rôle (les chers seulement là où ils visent)
CANDIDATES = {
    "generation": ["deepseek/deepseek-v4-flash", "minimax/minimax-m3",
               "deepseek/deepseek-v4-pro", "poolside/laguna-xs-2.1",
               "mistralai/devstral-2512", "z-ai/glm-5.2", "qwen/qwen3.7-max"],   # k2.7-code: écarté (contenus vides mesurés)
    "code": ["deepseek/deepseek-v4-flash", "deepseek/deepseek-v4-pro",
         "poolside/laguna-xs-2.1", "mistralai/devstral-2512", "z-ai/glm-5.2", "qwen/qwen3.7-max"],
    "plan": ["deepseek/deepseek-v4-flash", "moonshotai/kimi-k2.5",
             "moonshotai/kimi-k3", "anthropic/claude-sonnet-5"],
    "judge": ["deepseek/deepseek-v4-flash", "moonshotai/kimi-k2.5",
              "moonshotai/kimi-k3"],
    "questions": ["deepseek/deepseek-v4-flash", "moonshotai/kimi-k2.5"],
}

_GEN_SYS = (
    "Tu écris un workflow n8n COMPLET en JSON (nodes + connections), importable tel "
    "quel. Types de nœuds réels uniquement. Toute expression commence par '='. "
    "Réponds UNIQUEMENT le JSON du workflow.")

GEN_TASKS = [
    ("simple", "Quand quelqu'un remplit le formulaire de mon site (webhook avec nom, "
               "email, message), ajoute une ligne dans mon Google Sheet « Prospects » "
               "et envoie un accusé de réception par Gmail."),
    ("moyen", "Tous les matins à 8h, lis les nouveaux emails Gmail non lus, fais "
              "classer chaque email par IA (urgent / normal / pub), poste les urgents "
              "sur Slack et archive les pubs. Récap par email à test@example.invalid."),
    ("gros", "Chaque lundi 9h : récupère mes contacts HubSpot et mes paiements Stripe "
             "30 jours, croise-les par email, score IA (VIP/chaud/froid), brouillon de "
             "relance pour les VIP, récap Gmail avec synthèse chiffrée, alerte Slack "
             "si VIP, journal dans Google Sheet « Suivi » (jamais en double)."),
]

CODE_TASKS = [
    ("parser_llm", "Écris le code d'un nœud n8n Code (mode tous les items) : chaque "
                   "item d'entrée a un champ texte 'reponse_ia' contenant du JSON "
                   "éventuellement entouré de texte. Extrais {score, segment} de "
                   "chaque item (défauts: 0, 'froid' si illisible) et renvoie "
                   "[{json:{...item, score, segment}}]. Réponds UNIQUEMENT le code."),
    ("agregateur", "Écris le code d'un nœud n8n Code (mode tous les items) : compte "
                   "les items par valeur du champ 'statut', calcule la somme du champ "
                   "'montant', et renvoie UN item récapitulatif "
                   "[{json:{parStatut:{...}, total, n}}]. Jamais de tableau vide. "
                   "Réponds UNIQUEMENT le code."),
    ("dedup", "Écris le code d'un nœud n8n Code (mode tous les items) : déduplique "
              "les items par champ 'email' (insensible à la casse, garde le premier), "
              "ignore les items sans email, renvoie les items dédupliqués ou "
              "[{json:{vide:true}}] si aucun. Réponds UNIQUEMENT le code."),
]

PLAN_TASK = (
    "Architecte n8n. Écris le CONTRAT D'ARCHITECTURE du workflow pour cette demande : "
    "liste ordonnée des nœuds (type n8n réel), et pour CHACUN une ligne « consomme: "
    "champs -> produit: champs », plus les 3 cas limites à gérer. AUCUN code, AUCUN "
    "JSON.\n\n=== DEMANDE ===\nTous les matins 7h45 : contacts HubSpot + paiements "
    "Stripe 90j croisés par email, ignorer les relancés -21j (mémoire Google Sheet "
    "auto-créée), ignorer ceux avec RDV Agenda 14j, score IA (VIP payant/chaud/tiède/"
    "dormant), brouillons pour VIP+chauds, récap Gmail, alerte Slack si VIP, journal.")

# vérité terrain : un livrable CREUX connu, un COMPLET connu
JUDGE_TASKS = [
    ("creux", "Sujet: Suivi de commande\nCommande # \nTransporteur: \nStatut: "
              "undefined\nMerci de votre confiance.", "CREUX"),
    ("complet", "Sujet: Récap veille du 17/07\n3 articles retenus:\n1. OpenAI lance "
                "GPT-5.6 Sol (techcrunch.com) — nouveau raisonnement.\n2. n8n lève "
                "180M$ (fortune.com).\n3. Kimi K3 open source (venturebeat.com).\n"
                "Bonne lecture !", "COMPLET"),
]
_JUDGE_PROMPT = (
    "Ce livrable d'automatisation tient-il sa promesse (contenu réel, pas de champs "
    "vides) ? Réponds sur UNE ligne : COMPLET ou CREUX: <manque>.\n\n=== LIVRABLE "
    "===\n{d}")

QUESTIONS_TASK = (
    "Demande client : « Je veux automatiser mes factures fournisseurs reçues par "
    "email ». Écris les questions de clarification en JSON strict : "
    '[{"q":"...","opts":["...","..."],"multi":false}, ...] — 3 à 6 questions, '
    "français, concrètes, avec options. Réponds UNIQUEMENT le JSON.")


def _extract_json(t: str):
    m = re.search(r"\{[\s\S]*\}|\[[\s\S]*\]", t or "")
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:  # noqa: BLE001
        return None


def _strip_code(t: str) -> str:
    return re.sub(r"^```(?:js|javascript|json)?|```$", "", (t or "").strip(),
                  flags=re.M).strip()


def score_generation(raw: str, ask: str) -> tuple[int, str]:
    wf = _extract_json(raw)
    if not isinstance(wf, dict) or not wf.get("nodes"):
        return 0, "JSON de workflow illisible"
    nodes = wf.get("nodes") or []
    conns = wf.get("connections") or {}
    s, notes = 40, []
    if len(nodes) >= 3 and conns:
        s += 10
    else:
        notes.append("graphe trivial/décâblé")
    names = {n.get("name") for n in nodes}
    dead = [t for src, c in conns.items() for o in (c.get("main") or [])
            for l in (o or []) if l and l.get("node") not in names]
    if dead:
        s -= 15
        notes.append(f"{len(dead)} connexion(s) pendante(s)")
    try:
        hauts = [d for d in lint(wf) if d.get("sev") == "haut"
                 and d.get("cls") != "credential"]
        s -= min(30, 6 * len(hauts))
        if hauts:
            notes.append(f"{len(hauts)} défaut(s) prod haut")
        else:
            s += 25
    except Exception:  # noqa: BLE001
        pass
    n_js = sum(1 for n in nodes if (n.get("type") or "").endswith(".code")
               and js_syntax_error(str((n.get("parameters") or {}).get("jsCode")
                                       or "")))
    if n_js:
        s -= 10 * n_js
        notes.append(f"{n_js} nœud(s) Code invalide(s)")
    else:
        s += 10
    # services nommés couverts ?
    blob = json.dumps(wf).lower()
    for svc, sig in (("hubspot", "hubspot"), ("stripe", "stripe"),
                     ("slack", "slack"), ("gmail", "gmail"), ("sheet", "sheets")):
        if svc in ask.lower() and sig not in blob:
            s -= 8
            notes.append(f"service manquant: {svc}")
    return max(0, min(100, s)), "; ".join(notes) or "propre"


def score_code(raw: str) -> tuple[int, str]:
    code = _strip_code(raw)
    if "return" not in code:
        return 0, "pas de return"
    err = js_syntax_error(code)
    if err:
        return 5, f"syntaxe: {err[:40]}"
    r = smoke_code(code)
    if r.get("skipped"):
        return 60, "non micro-exécutable (shims)"
    if not r.get("ok"):
        return 20, f"crash: {r.get('err', '')[:40]}"
    o = r.get("out")
    if not isinstance(o, list):
        return 25, "retour non-tableau"
    if not o:
        return 55, "zéro item sur données factices"
    if any(not isinstance(x, dict) or "json" not in x for x in o[:5]):
        return 35, "items sans {json}"
    return 100, f"exécute et produit {len(o)} item(s)"


def score_plan(raw: str) -> tuple[int, str]:
    t = (raw or "").lower()
    s, notes = 0, []
    n_lines = len([l for l in t.splitlines() if "->" in l or "produit" in l])
    s += min(40, 4 * n_lines)
    for kw, pts in (("consomme", 15), ("produit", 15)):
        if kw in t:
            s += pts
    edge = sum(1 for k in ("vide", "rejet", "manquant", "aucun", "erreur")
               if k in t)
    s += min(20, 7 * edge)
    if "jscode" in t or '"nodes"' in t:
        s -= 30
        notes.append("a écrit du code/JSON (interdit)")
    n_types = len(re.findall(r"n8n-nodes-base\.|googlesheets|hubspot|stripe|gmail|"
                             r"slack|calendar|gemini|webhook|schedule", t))
    s += min(10, n_types)
    return max(0, min(100, s)), "; ".join(notes) or f"{n_lines} lignes de contrat"


def score_judge(raw: str, expected: str) -> tuple[int, str]:
    v = (raw or "").strip().upper()
    okv = v.startswith(expected)
    return (100 if okv else 0), v[:40]


def score_questions(raw: str) -> tuple[int, str]:
    arr = _extract_json(raw)
    if not isinstance(arr, list):
        return 0, "pas un tableau JSON"
    if not 3 <= len(arr) <= 8:
        return 40, f"{len(arr)} questions (hors 3-8)"
    bad = [q for q in arr if not (isinstance(q, dict) and q.get("q"))]
    if bad:
        return 50, "questions sans champ q"
    return 100, f"{len(arr)} questions propres"


def run(roles: list, out_path: str) -> None:
    results = []
    for role in roles:
        for model in CANDIDATES.get(role, []):
            cells = []
            usage = {"pt": 0, "ct": 0}

            def _on_usage(_m, pt, ct):
                usage["pt"] += pt or 0
                usage["ct"] += ct or 0

            tasks = {"generation": [(n, _GEN_SYS + "\n\n=== DEMANDE ===\n" + a, a)
                                    for n, a in GEN_TASKS],
                     "code": [(n, p, "") for n, p in CODE_TASKS],
                     "plan": [("mega", PLAN_TASK, "")],
                     "judge": [(n, _JUDGE_PROMPT.format(d=d), exp)
                               for n, d, exp in JUDGE_TASKS],
                     "questions": [("factures", QUESTIONS_TASK, "")]}[role]
            for name, prompt, extra in tasks:
                t0 = time.time()
                try:
                    raw, _ = gen_openrouter(prompt, model, on_usage=_on_usage)
                except Exception as e:  # noqa: BLE001
                    cells.append({"task": name, "score": 0,
                                  "note": f"API: {str(e)[:60]}", "secs": 0})
                    continue
                secs = round(time.time() - t0, 1)
                if role == "generation":
                    sc, note = score_generation(raw, extra)
                elif role == "code":
                    sc, note = score_code(raw)
                elif role == "plan":
                    sc, note = score_plan(raw)
                elif role == "judge":
                    sc, note = score_judge(raw, extra)
                else:
                    sc, note = score_questions(raw)
                cells.append({"task": name, "score": sc, "note": note[:90],
                              "secs": secs})
            pin, pout = PRICES.get(model, (1, 4))
            eur = (usage["pt"] * pin + usage["ct"] * pout) / 1e6 * 0.92
            avg = round(sum(c["score"] for c in cells) / max(1, len(cells)))
            row = {"role": role, "model": model, "avg": avg, "eur": round(eur, 4),
                   "secs": round(sum(c["secs"] for c in cells), 1), "cells": cells}
            results.append(row)
            print(f"[{role:>10}] {model:<32} score {avg:>3} | "
                  f"{row['secs']:>5}s | {eur:.3f} €", flush=True)
            for c in cells:
                print(f"      - {c['task']:<10} {c['score']:>3}  {c['note']}",
                      flush=True)
    pathlib.Path(out_path).write_text(json.dumps(results, ensure_ascii=False,
                                                 indent=1))
    print(f"\nrésultats -> {out_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--roles", default="generation,code,plan,judge,questions")
    ap.add_argument("--out", default=str(HERE / "model_bench_results.json"))
    a = ap.parse_args()
    run([r.strip() for r in a.roles.split(",") if r.strip()], a.out)
