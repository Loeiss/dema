#!/usr/bin/env python3
"""REFORMULATION — when the diagnosis says "c'est la demande, pas le code",
produce the clarifying question a NOVICE can answer. Clear, precise, zero jargon.

Quality contract (checkable — "on peut nous tester sur ça"):
  C1  names the SPECIFIC blocking point in everyday words (no node names, no JSON)
  C2  offers 2-3 CONCRETE answer options (the user picks, never invents)
  C3  each option says its consequence ("faisable direct" / "demande un compte X")
  C4  ≤ 120 words, one single question
The module also SCORES its own output against C1-C4 (self-eval, LLM-judged).

Usage:
    python3 reformulate.py <pid>            # question pour un dossier en échec
    python3 reformulate.py <pid> --judge    # + auto-évaluation C1-C4
"""

from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
from harness import gen_openrouter  # noqa: E402

MODEL = "deepseek/deepseek-v4-flash"


def _latest_fault(pid: str) -> dict | None:
    hits = []
    for d in sorted((HERE / "outputs").glob("*/_exec_results.json")):
        try:
            for r in json.load(open(d)):
                if r["id"] == pid and r["verdict"].startswith(
                        ("GENERATION-FAULT", "HANG", "IMPORT")):
                    hits.append((d.stat().st_mtime, r))
        except Exception:  # noqa: BLE001
            pass
    return max(hits)[1] if hits else None


def question(pid: str) -> str:
    ask = {p["id"]: p for p in json.load(open(HERE / "prompts.json"))}[pid]["prompt"]
    fault = _latest_fault(pid) or {}
    prompt = f"""Tu écris au client d'un service qui construit des automatisations.
Son automatisation n'a pas pu être finalisée. Tu dois lui poser UNE question de
clarification qui débloque le dossier.

RÈGLES ABSOLUES:
- Langage 100% quotidien: AUCUN terme technique (pas de "node", "workflow", "API",
  "webhook", "JSON", "paramètre"). Parle de "ton automatisation", "ton compte X",
  "l'étape qui envoie/lit/trie...".
- Nomme le point PRÉCIS qui bloque, en une phrase simple.
- Propose 2 ou 3 choix CONCRETS (a/b/c) — le client choisit, il n'invente rien.
- Pour chaque choix: sa conséquence en 5-10 mots ("prêt en 2 min", "demande un
  compte X gratuit", "cette étape restera manuelle").
- 120 mots MAX, UNE seule question, ton chaleureux et direct.

DEMANDE INITIALE DU CLIENT:
{ask[:600]}

DIAGNOSTIC TECHNIQUE INTERNE (à traduire en langage humain, JAMAIS à citer):
{(fault.get('detail') or fault.get('verdict') or 'étape non finalisable')[:300]}

Réponds avec UNIQUEMENT le message au client."""
    out, _ = gen_openrouter(prompt, MODEL)
    return out.strip()


JUDGE = """Évalue ce message de clarification envoyé à un client novice.
Critères (réponds true/false pour chacun):
C1: nomme le point précis qui bloque, en mots de tous les jours (aucun jargon technique)
C2: propose 2-3 options concrètes étiquetées (a/b/c) que le client n'a qu'à choisir
C3: chaque option indique sa conséquence pratique
C4: 120 mots max et une seule question

MESSAGE:
{msg}

Réponds UNIQUEMENT en JSON: {{"C1":bool,"C2":bool,"C3":bool,"C4":bool,"verdict":"PASS"|"FAIL","défaut_principal":"..."}}"""


def judge(msg: str) -> dict:
    out, _ = gen_openrouter(JUDGE.format(msg=msg), MODEL)
    from harness import extract_json
    return extract_json(out) or {"verdict": "UNPARSEABLE"}


if __name__ == "__main__":
    pid = sys.argv[1]
    msg = question(pid)
    print(f"=== QUESTION AU CLIENT ({pid}) ===\n{msg}\n")
    if "--judge" in sys.argv:
        print("=== AUTO-ÉVAL C1-C4 ===")
        print(json.dumps(judge(msg), ensure_ascii=False, indent=1))
