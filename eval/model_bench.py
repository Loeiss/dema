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
import os
import pathlib
import re
import sys
import time
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
_CTX = verified_tls_context()


def _load_dotenv(path: pathlib.Path) -> None:
    """Load ignored local API keys without overriding an explicit shell value."""
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


_load_dotenv(HERE.parent / ".env")

from harness import gen_openrouter  # noqa: E402
from js_lint import js_syntax_error  # noqa: E402
from node_smoke import smoke_code  # noqa: E402
from prod_lint import lint  # noqa: E402


def _write_results(out_path: str, results: list[dict]) -> None:
    """Persist completed cells immediately so a slow provider loses no evidence."""
    path = pathlib.Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(results, ensure_ascii=False, indent=1))
    tmp.replace(path)

# USD / million tokens (entrée, sortie).  Snapshot is intentionally only a
# fallback: OpenRouter prices and routes change, so a paid run fetches the
# official public model catalogue once at its start and records its source.
# Snapshot refreshed from https://openrouter.ai/api/v1/models on 13/08/2026.
PRICES = {
    "deepseek/deepseek-v4-flash-0731": (0.08, 0.18),
    "deepseek/deepseek-v4-pro-0813": (0.435, 0.87),
    "meta/muse-spark-1.2": (1.25, 4.25),
    "meta/muse-glimmer-30b": (0.35, 1.50),
    "muse-spark-1.2-contributor": (0.10, 0.20),
    "openai/gpt-5.6-luna": (0.10, 0.60),
    "openai/gpt-5.6-terra": (1.00, 6.00),
    "openai/gpt-5.6-sol": (5.00, 30.00),
    "moonshotai/kimi-k2.5": (0.57, 2.85),
    "moonshotai/kimi-k2.7-code": (0.72, 3.50),
    "minimax/minimax-m3": (0.30, 1.20),
    "moonshotai/kimi-k3": (3.00, 15.00),
    "anthropic/claude-sonnet-5": (2.00, 10.00),
    "anthropic/claude-opus-4.8": (5.00, 25.00),
    # The moving alias became substantially more expensive. Production must
    # use the immutable 0813 checkpoint above; the alias remains here only so
    # historical benchmark files are costed honestly.
    "deepseek/deepseek-v4-pro": (1.168, 2.336),
    "poolside/laguna-xs-2.1": (0.06, 0.12),
    "mistralai/devstral-2512": (0.40, 2.00),
    "z-ai/glm-5.2": (0.6692, 2.1032),
    "qwen/qwen3.7-max": (1.475, 4.425),
    "qwen/qwen3.5-flash-02-23": (0.065, 0.26),
    "qwen/qwen3.5-9b": (0.10, 0.15),
    "qwen/qwen3-coder-30b-a3b-instruct": (0.07, 0.27),
    "z-ai/glm-4.7-flash": (0.06, 0.40),
    "openai/gpt-oss-120b": (0.037, 0.17),
    "xiaomi/mimo-v2.5": (0.14, 0.28),
    "bytedance-seed/seed-1.6-flash": (0.075, 0.30),
    "nvidia/nemotron-3-super-120b-a12b": (0.085, 0.40),
    "nvidia/nemotron-3-nano-30b-a3b": (0.05, 0.20),
    "poolside/laguna-s-2.1": (0.10, 0.20),
    "poolside/laguna-xs-2.1": (0.06, 0.12),
    "google/gemini-2.5-flash-lite": (0.10, 0.40),
    "openai/gpt-5-nano": (0.05, 0.40),
    "poolside/laguna-s-2.1": (0.10, 0.20),
    "kwaipilot/kat-coder-air-v2.5": (0.15, 0.60),
}


def prices_from_openrouter_catalog(payload: dict, fallback: dict[str, tuple[float, float]] | None = None
                                  ) -> dict[str, tuple[float, float]]:
    """Merge OpenRouter's public per-token catalogue into a known price table.

    OpenRouter returns USD per token as decimal strings.  Keeping unknown or
    malformed entries on the fallback makes a temporary catalogue outage unable
    to turn a benchmark into a fictional zero-cost result.
    """
    prices = dict(fallback or PRICES)
    for row in payload.get("data") or []:
        model = row.get("id")
        values = row.get("pricing") or {}
        if model not in prices:
            continue
        try:
            prompt = float(values["prompt"]) * 1_000_000
            completion = float(values["completion"]) * 1_000_000
        except (KeyError, TypeError, ValueError):
            continue
        if prompt >= 0 and completion >= 0:
            prices[model] = (prompt, completion)
    return prices


def load_live_prices(timeout: int = 12) -> tuple[dict[str, tuple[float, float]], str]:
    """Fetch the official OpenRouter catalogue once, with a reproducible fallback."""
    try:
        with urllib.request.urlopen(
                "https://openrouter.ai/api/v1/models", timeout=timeout,
                context=_CTX) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return prices_from_openrouter_catalog(payload), "openrouter-live"
    except Exception:  # noqa: BLE001 - a benchmark must still be runnable offline
        return dict(PRICES), "snapshot-2026-07-26"

# quels modèles concourent par rôle (les chers seulement là où ils visent)
CANDIDATES = {
    "generation": ["deepseek/deepseek-v4-flash-0731", "minimax/minimax-m3",
               "deepseek/deepseek-v4-pro-0813", "poolside/laguna-xs-2.1",
               "mistralai/devstral-2512", "z-ai/glm-5.2", "qwen/qwen3.7-max"],   # k2.7-code: écarté (contenus vides mesurés)
    "code": ["deepseek/deepseek-v4-flash-0731", "deepseek/deepseek-v4-pro-0813",
         "poolside/laguna-xs-2.1", "mistralai/devstral-2512", "z-ai/glm-5.2", "qwen/qwen3.7-max"],
    "plan": ["deepseek/deepseek-v4-flash-0731", "moonshotai/kimi-k2.5",
             "moonshotai/kimi-k3", "anthropic/claude-sonnet-5"],
    "judge": ["deepseek/deepseek-v4-flash-0731", "moonshotai/kimi-k2.5",
              "moonshotai/kimi-k3"],
    "questions": ["deepseek/deepseek-v4-flash-0731", "moonshotai/kimi-k2.5"],
}

# Candidats payants très efficaces repérés dans le catalogue OpenRouter du
# 26/07/2026.  Ils ne remplacent PAS la production : ce profil sert à trouver
# une frontière coût/qualité dans notre propre banc avant toute promotion.
# Les variantes ``:free`` sont volontairement exclues : elles sont utiles pour
# prototyper, mais ne donnent ni disponibilité ni reproductibilité à un client.
EFFICIENCY_CANDIDATES = {
    "generation": [
        "qwen/qwen3.5-flash-02-23",
        "openai/gpt-oss-120b",
        "xiaomi/mimo-v2.5",
        "bytedance-seed/seed-1.6-flash",
        "z-ai/glm-4.7-flash",
        "minimax/minimax-m3",
        "poolside/laguna-s-2.1",
        "kwaipilot/kat-coder-air-v2.5",
    ],
    "code": [
        "poolside/laguna-xs-2.1",
        "poolside/laguna-s-2.1",
        "qwen/qwen3-coder-30b-a3b-instruct",
        "openai/gpt-oss-120b",
        "minimax/minimax-m3",
    ],
    "plan": [
        "qwen/qwen3.5-9b",
        "openai/gpt-oss-120b",
        "nvidia/nemotron-3-nano-30b-a3b",
        "minimax/minimax-m3",
    ],
    "judge": [
        "qwen/qwen3.5-9b",
        "openai/gpt-5-nano",
        "google/gemini-2.5-flash-lite",
        "deepseek/deepseek-v4-flash-0731",
    ],
    "questions": [
        "qwen/qwen3.5-flash-02-23",
        "openai/gpt-5-nano",
        "google/gemini-2.5-flash-lite",
    ],
}

MUSE_CANDIDATES = {
    role: [
        "deepseek/deepseek-v4-flash-0731",
        "deepseek/deepseek-v4-pro-0813",
        "meta/muse-spark-1.2",
        "anthropic/claude-sonnet-5",
    ]
    for role in ("generation", "code", "plan", "judge", "questions")
}

GPT56_CANDIDATES = {
    role: [
        "openai/gpt-5.6-luna",
        "openai/gpt-5.6-terra",
        "openai/gpt-5.6-sol",
    ]
    for role in ("generation", "code", "plan", "judge", "questions")
}

REASONING_EFFORTS = {"none", "low", "medium", "high", "xhigh", "max"}

MODEL_PROFILES = {
    "current": CANDIDATES,
    "efficiency": EFFICIENCY_CANDIDATES,
    "muse": MUSE_CANDIDATES,
    "gpt56": GPT56_CANDIDATES,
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
    dead, malformed_connections = [], 0
    for _source, connection in conns.items():
        if not isinstance(connection, dict):
            malformed_connections += 1
            continue
        for output in connection.get("main") or []:
            if not isinstance(output, list):
                malformed_connections += 1
                continue
            for link in output:
                if not isinstance(link, dict):
                    malformed_connections += 1
                elif link.get("node") not in names:
                    dead.append(link)
    if dead:
        s -= 15
        notes.append(f"{len(dead)} connexion(s) pendante(s)")
    if malformed_connections:
        s -= 30
        notes.append(f"{malformed_connections} connexion(s) malformée(s)")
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


def run(roles: list, out_path: str, models: set[str] | None = None,
        tasks_per_role: int = 0, live_prices: bool = True,
        timeout_s: int = 90, max_tokens: int = 12000,
        profile: str = "current",
        reasoning_efforts: list[str] | None = None) -> None:
    invalid_efforts = set(reasoning_efforts or []) - REASONING_EFFORTS
    if invalid_efforts:
        raise ValueError("niveaux de raisonnement inconnus : "
                         + ", ".join(sorted(invalid_efforts)))
    prices, price_source = load_live_prices() if live_prices else (dict(PRICES), "snapshot-2026-07-26")
    candidate_map = MODEL_PROFILES[profile]
    results = []
    for role in roles:
        candidates = candidate_map.get(role, [])
        if models is not None:
            candidates = [model for model in candidates if model in models]
        for model in candidates:
            efforts: list[str | None] = (
                list(reasoning_efforts or ["medium"])
                if model.startswith("openai/gpt-5.6-") else [None]
            )
            for effort in efforts:
                cells = []
                usage = {"pt": 0, "ct": 0, "rt": 0, "cost": 0.0}

                def _on_usage(_m, pt, ct):
                    usage["pt"] += pt or 0
                    usage["ct"] += ct or 0

                def _on_usage_details(details):
                    completion = details.get("completion_tokens_details") or {}
                    usage["rt"] += int(completion.get("reasoning_tokens", 0) or 0)
                    usage["cost"] += float(details.get("cost", 0) or 0)

                tasks = {"generation": [(n, _GEN_SYS + "\n\n=== DEMANDE ===\n" + a, a)
                                    for n, a in GEN_TASKS],
                     "code": [(n, p, "") for n, p in CODE_TASKS],
                     "plan": [("mega", PLAN_TASK, "")],
                     "judge": [(n, _JUDGE_PROMPT.format(d=d), exp)
                               for n, d, exp in JUDGE_TASKS],
                     "questions": [("factures", QUESTIONS_TASK, "")]}[role]
                if tasks_per_role:
                    tasks = tasks[:tasks_per_role]
                for name, prompt, extra in tasks:
                    t0 = time.time()
                    try:
                        raw, _ = gen_openrouter(
                            prompt, model, on_usage=_on_usage, timeout_s=timeout_s,
                            max_tokens=max_tokens, max_attempts=1,
                            reasoning_effort=effort,
                            on_usage_details=_on_usage_details,
                        )
                    except Exception as e:  # noqa: BLE001
                        cells.append({"task": name, "score": 0,
                                      "note": f"API: {str(e)[:60]}", "secs": 0})
                        continue
                    secs = round(time.time() - t0, 1)
                    if not raw.strip():
                        cells.append({"task": name, "score": 0,
                                      "note": "infrastructure: réponse vide ou timeout",
                                      "secs": secs, "unavailable": True})
                        continue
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
                pin, pout = prices.get(model, (1, 4))
                estimated_usd = (usage["pt"] * pin + usage["ct"] * pout) / 1e6
                usd = usage["cost"] or estimated_usd
                avg = round(sum(c["score"] for c in cells) / max(1, len(cells)))
                model_price_source = (
                    "meta-direct-contributor-2026-08-08"
                    if model == "muse-spark-1.2-contributor" else price_source
                )
                row = {"role": role, "model": model, "profile": profile, "avg": avg,
                       "reasoning_effort": effort,
                       "tokens": {"input": usage["pt"], "output": usage["ct"],
                                  "reasoning": usage["rt"]},
                       "usd": round(usd, 6), "price_source": model_price_source,
                       "cost_source": ("provider-usage" if usage["cost"] else
                                       "catalog-estimate"),
                       "secs": round(sum(c["secs"] for c in cells), 1), "cells": cells}
                results.append(row)
                _write_results(out_path, results)
                print(f"[{role:>10}] {model:<28} {str(effort):<6} score {avg:>3} | "
                      f"{row['secs']:>5}s | ${usd:.4f}", flush=True)
                for c in cells:
                    print(f"      - {c['task']:<10} {c['score']:>3}  {c['note']}",
                          flush=True)
    _write_results(out_path, results)
    print(f"\nrésultats -> {out_path}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--roles", default="generation,code,plan,judge,questions")
    ap.add_argument("--out", default=str(HERE / "model_bench_results.json"))
    ap.add_argument("--models", default="",
                    help="liste limitée de modèles séparés par des virgules")
    ap.add_argument("--profile", choices=sorted(MODEL_PROFILES), default="current",
                    help=("current=candidats historiques, efficiency=modèles low-cost, "
                          "muse=DeepSeek 0731 vs Muse OpenRouter vs Sonnet, "
                          "gpt56=Luna vs Terra vs Sol"))
    ap.add_argument("--reasoning-efforts", default="medium",
                    help="niveaux GPT-5.6 séparés par des virgules (ex: medium,high,max)")
    ap.add_argument("--tasks-per-role", type=int, default=0,
                    help="0=toutes les épreuves, sinon plafond par rôle")
    ap.add_argument("--offline-prices", action="store_true",
                    help="utilise le snapshot versionné au lieu du catalogue OpenRouter live")
    ap.add_argument("--timeout", type=int, default=90,
                    help="secondes maximum par appel fournisseur (défaut: 90)")
    ap.add_argument("--max-tokens", type=int, default=12000,
                    help="plafond de sortie par appel (défaut: 12000)")
    a = ap.parse_args()
    selected = {m.strip() for m in a.models.split(",") if m.strip()} or None
    efforts = [e.strip() for e in a.reasoning_efforts.split(",") if e.strip()]
    run([r.strip() for r in a.roles.split(",") if r.strip()], a.out,
        models=selected, tasks_per_role=max(0, a.tasks_per_role),
        live_prices=not a.offline_prices, timeout_s=max(1, a.timeout),
        max_tokens=max(1, a.max_tokens), profile=a.profile,
        reasoning_efforts=efforts)
