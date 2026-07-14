#!/usr/bin/env python3
"""MVP PIPELINE — the whole product in one command.

  demande floue → questions → plan → construction (RAG + variantes + experte)
  → vérification sandbox → boucle de réparation → mode réel → livrable + guide.

Usage:
    python3 mvp_pipeline.py "<demande floue>" --answers "<réponses client>" \
        [--expect-file /tmp/x] [--skip-real]
Chaque étape imprime son artefact. Budget-conscient: Flash partout, Sonnet
uniquement pour la variante experte et le mode réel.
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("OPENROUTER_API_KEY",
                      (HERE.parent / ".env").read_text()
                      .split("OPENROUTER_API_KEY=")[1].split()[0])
from harness import extract_json, gen_openrouter  # noqa: E402
from intake import CONNECT_PROMPT, PLAN_PROMPT, Q_PROMPT  # noqa: E402
from recipe_library import as_prompt, retrieve  # noqa: E402
from validator import validate, repair, _catalog  # noqa: E402

KNOWLEDGE = (HERE / "knowledge_pack.txt").read_text()
SYSTEM = ("Tu es un ingénieur n8n expert. Construis le workflow n8n COMPLET et "
          "IMPORTABLE. RÈGLES DURES: aucun réseau dans les Code nodes (node "
          "httpRequest uniquement); pas d'executeCommand; Code: return "
          "items.map(x=>({json:{...}})); fichiers sous /tmp.\n"
          "REMPLISSAGE DES CHAMPS (crucial): remplis CHAQUE champ destiné à "
          "l'utilisateur avec les valeurs CONCRÈTES tirées de la demande et des "
          "réponses — adresse email du destinataire, objet, message, titre, "
          "planning, etc. INTERDIT de laisser un champ requis vide ou une valeur "
          "d'exemple ('info@example.com', 'Hello World!', 'n8n-sheet'). Si une "
          "valeur exacte n'est pas fournie, déduis-la du contexte ou mets une "
          "valeur par défaut sensée. SEULE exception tolérée: choisir un document "
          "ou une feuille EXISTANTE dans le compte de l'utilisateur (ressource "
          "vivante qu'il sélectionnera dans n8n) — pour tout le reste, remplis.")

OUT = HERE / "outputs" / "mvp"


def step(title):
    print(f"\n{'='*58}\n{title}\n{'='*58}", flush=True)


def main() -> None:
    ask = sys.argv[1]
    answers = sys.argv[sys.argv.index("--answers") + 1] if "--answers" in sys.argv else ""
    expect = sys.argv[sys.argv.index("--expect-file") + 1] if "--expect-file" in sys.argv else None
    OUT.mkdir(parents=True, exist_ok=True)

    step("1/6 QUESTIONS D'ADMISSION")
    q, _ = gen_openrouter(Q_PROMPT.format(ask=ask), "deepseek/deepseek-v4-flash")
    print(q.strip()[:1200], flush=True)
    print(f"\n[réponses client]: {answers}", flush=True)

    step("2/6 PLAN (validation unique)")
    plan, _ = gen_openrouter(PLAN_PROMPT.format(ask=ask, answers=answers),
                             "deepseek/deepseek-v4-flash")
    print(plan.strip(), flush=True)

    step("3/6 CONSTRUCTION (2 variantes Flash + 1 experte Sonnet, RAG)")
    recipes = as_prompt(retrieve(ask + " " + answers, 3))
    hints = [("flash-simple", "deepseek/deepseek-v4-flash",
              "APPROCHE: le chemin le plus SIMPLE et direct."),
             ("flash-alt", "deepseek/deepseek-v4-flash",
              "APPROCHE ALTERNATIVE: autre découpage/nodes."),
             ("expert", "anthropic/claude-sonnet-4.5",
              "APPROCHE EXPERTE: la plus fiable, zéro configuration externe inutile.")]
    variants = []
    for name, model, hint in hints:
        prompt = (f"{SYSTEM}\n\n{KNOWLEDGE}\n\n=== EXEMPLES VÉRIFIÉS ===\n{recipes}"
                  f"\n\n{hint}\n\n=== PLAN VALIDÉ ===\n{plan}\n\n=== DEMANDE+RÉPONSES ==="
                  f"\n{ask}\n{answers}\n\nUNIQUEMENT le JSON du workflow.")
        raw, dt = gen_openrouter(prompt, model)
        wf = extract_json(raw)
        if wf and wf.get("nodes"):
            wf, _r = repair(wf, validate(wf, _catalog()))
            f = OUT / f"pm_{name}.json"
            f.write_text(json.dumps(wf))
            variants.append((name, f, len(wf["nodes"])))
            print(f"  {name}: {len(wf['nodes'])} nodes ({dt:.0f}s)", flush=True)

    step("4/6 VÉRIFICATION SANDBOX (mocks)")
    r = subprocess.run([sys.executable, "-u", str(HERE / "executor.py"), "mvp"],
                       capture_output=True, text=True, timeout=3600)
    print("\n".join(r.stdout.splitlines()[-8:]), flush=True)
    results = {x["id"]: x["verdict"]
               for x in json.load(open(OUT / "_exec_results.json"))}
    order = {"RUNS-CLEAN": 0, "EXTERNAL-BOUNDARY": 1}
    ranked = sorted(variants, key=lambda v: (order.get(
        results.get(f"pm_{v[0]}", "").split(" ")[0], 9), v[2]))
    winner = ranked[0]
    print(f"\n  GAGNANT sandbox: {winner[0]} "
          f"[{results.get(f'pm_{winner[0]}','?')}]", flush=True)

    step("5/6 MODE RÉEL (boucle autonome sur le gagnant)")
    if "--skip-real" in sys.argv:
        print("  (sauté)", flush=True)
    else:
        cmd = [sys.executable, "-u", str(HERE / "real_loop.py"), str(winner[1]),
               "--rounds", "4"]
        if expect:
            cmd += ["--expect-file", expect]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=5400)
        print("\n".join(r.stdout.splitlines()[-12:]), flush=True)

    step("6/6 GUIDE DE BRANCHEMENT")
    r = subprocess.run([sys.executable, str(HERE / "setup_guide.py"),
                        str(winner[1])], capture_output=True, text=True,
                       timeout=300)
    print(r.stdout[:1500], flush=True)
    print("\n✅ PIPELINE MVP TERMINÉ — livrable:", winner[1], flush=True)


if __name__ == "__main__":
    main()
