"""EXPANSION DU CORPUS DE MESURE — 110 -> ~400 demandes réalistes.

La bibliothèque décuple par certification : le corpus de mesure doit suivre, sinon
la campagne mesure le moteur de demain avec le thermomètre d'hier. Source : les
INTENTIONS réelles du marché (nom + description des 9 156 templates), échantillonnées
pour la DIVERSITÉ (par signature de services, pas seulement par popularité), puis
reformulées en demandes client réalistes en français (Flash, ~centimes).

Garde-fous : dédup contre le corpus existant (recouvrement de mots-clés), emails de
test -> test@example.invalid (convention du banc), ids m###, source traçable.
Usage : python3 expand_corpus.py --n 300 [--dry]
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))

from harness import gen_openrouter  # noqa: E402
from skeleton_lib import _tokens  # noqa: E402

TPL_DIR = HERE.parent / "data" / "templates"
CORPUS = HERE / "corpus_market.jsonl"
FLASH = "deepseek/deepseek-v4-flash"

_PROMPT = (
    "Tu transformes une intention de template n8n en DEMANDE CLIENT réaliste, en "
    "français, comme si un artisan/PME l'écrivait à un prestataire d'automatisation. "
    "1 à 3 phrases, concret, avec les détails opérationnels plausibles (noms de "
    "feuilles, horaires, champs). Toute adresse email de test = test@example.invalid. "
    "Ne mentionne JAMAIS n8n ni « template ». Réponds UNIQUEMENT la demande.\n\n"
    "=== INTENTION (marché) ===\n{intent}\n\n=== DEMANDE CLIENT ===")


def _sig(nodes: list) -> tuple:
    """Signature de services (pour échantillonner la diversité)."""
    return tuple(sorted({(n.get("type") or "").split(".")[-1].lower()
                         for n in nodes if n.get("type")} - {"stickynote"}))


def main(n_target: int, dry: bool) -> None:
    existing = [json.loads(l) for l in CORPUS.read_text().splitlines() if l.strip()]
    existing_toks = [_tokens(e["prompt"]) for e in existing]
    existing_ids = {e["id"] for e in existing}
    # 1) candidats groupés par signature de services (diversité d'abord)
    buckets: dict = {}
    for f in TPL_DIR.glob("*.json"):
        try:
            d = json.load(open(f))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(d, dict) or (d.get("views") or 0) < 100:
            continue
        wf = d.get("workflow") or {}
        if isinstance(wf.get("workflow"), dict):
            wf = wf["workflow"]
        nodes = wf.get("nodes") or []
        if not 3 <= len(nodes) <= 50:
            continue
        buckets.setdefault(_sig(nodes), []).append(
            (d.get("views") or 0, f.stem, d.get("name") or "",
             str(d.get("description") or "")[:300]))
    # une entrée par signature (la plus vue), puis on tourne sur les signatures
    random.seed(42)
    per_sig = [sorted(v, reverse=True)[0] for v in buckets.values()]
    per_sig.sort(reverse=True)
    print(f"{len(buckets)} signatures de services distinctes, "
          f"cible {n_target} nouvelles demandes")
    out, n_llm = [], 0
    next_num = 1
    for views, tid, name, desc in per_sig:
        if len(out) >= n_target:
            break
        intent = f"{name}\n{desc}".strip()
        if len(_tokens(intent)) < 3:
            continue
        # dédup thématique contre l'existant (>= 5 mots-clés partagés = doublon)
        it = _tokens(intent)
        if any(len(it & t) >= 5 for t in existing_toks):
            continue
        if dry:
            out.append({"id": f"m{next_num:03d}", "prompt": f"[dry] {name[:70]}"})
            next_num += 1
            continue
        try:
            raw = gen_openrouter(_PROMPT.format(intent=intent[:600]), FLASH,
                                 max_tokens=220)
            n_llm += 1
        except Exception as e:  # noqa: BLE001
            print("LLM indisponible:", str(e)[:80])
            break
        ask = (raw or "").strip().strip('"')
        if not 40 <= len(ask) <= 600 or "n8n" in ask.lower():
            continue
        while f"m{next_num:03d}" in existing_ids:
            next_num += 1
        row = {"id": f"m{next_num:03d}", "domain": "marché",
               "complexity": "?", "tools": [],
               "prompt": ask,
               "source": f"marketplace n8n #{tid} ({views} vues) — {name[:60]}"}
        out.append(row)
        existing_toks.append(_tokens(ask))
        next_num += 1
        if len(out) % 25 == 0:
            print(f"  {len(out)} générées...", flush=True)
        time.sleep(0.4)
    if dry:
        print(f"[dry] {len(out)} candidates")
        return
    with open(CORPUS, "a") as f:
        for row in out:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"===== {len(out)} demandes ajoutées (corpus : "
          f"{len(existing)} -> {len(existing) + len(out)}), {n_llm} appels Flash =====")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=300)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    main(a.n, a.dry)
