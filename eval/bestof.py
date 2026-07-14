#!/usr/bin/env python3
"""Best-of-N — generate several DIFFERENT paths to the same goal, run them ALL,
keep the objectively best one. The sandbox is the judge (his idea).

Scoring (in order): 1) RUNS-CLEAN beats everything; 2) fewer nodes (simpler =
less fragile); 3) faster wall-clock execution. Boundary beats fault beats hang.

Usage:
    python3 bestof.py <ids...> --n 3     # e.g. python3 bestof.py p013 p015 --n 3
Reads asks from prompts.json, generates N variants each (Flash + knowledge +
RAG, distinct approach hints), stages to outputs/bestof/, executes, scores.
"""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
from harness import extract_json, gen_openrouter  # noqa: E402
from recipe_library import retrieve, as_prompt  # noqa: E402

KNOWLEDGE = (HERE / "knowledge_pack.txt").read_text()
SYSTEM = ("Tu es un ingénieur n8n expert. Construis le workflow n8n COMPLET et "
          "IMPORTABLE qui répond à la demande. Réponds avec UNIQUEMENT le JSON.")

APPROACH_HINTS = [
    "APPROCHE 1: le chemin le plus SIMPLE et direct possible — le minimum de "
    "nodes, les nodes intégrés dédiés (pas de Code node sauf nécessité absolue).",
    "APPROCHE 2: un chemin ALTERNATIF — si un node dédié existe utilise plutôt "
    "httpRequest + l'API du service, ou inversement; structure différente de "
    "l'évidence (autre découpage des étapes).",
    "APPROCHE 3: le chemin le plus ROBUSTE — gestion d'erreur (branches IF sur "
    "les cas vides/invalides), validation des entrées, mais sans complexité inutile.",
]
EXPERT_HINT = ("APPROCHE EXPERTE: repense le problème depuis zéro en ingénieur "
               "senior n8n. Choisis le découpage le plus fiable, évite tout node "
               "exotique, privilégie ce qui s'exécute sans configuration externe.")
EXPERT_MODEL = "anthropic/claude-sonnet-4.5"


def main() -> None:
    argv = sys.argv[1:]
    n = 3
    if "--n" in argv:
        i = argv.index("--n")
        n = int(argv[i + 1])
        argv = argv[:i] + argv[i + 2:]
    args = [a for a in argv if not a.startswith("--")]
    prompts = {p["id"]: p for p in json.load(open(HERE / "prompts.json"))}
    outdir = HERE / "outputs" / "bestof"
    outdir.mkdir(parents=True, exist_ok=True)

    expert = "--expert" in sys.argv
    ask_file = None
    if "--ask" in sys.argv:  # external ask: bestof.py <id> --ask <file>
        ask_file = sys.argv[sys.argv.index("--ask") + 1]
    for pid in args:
        ask = (pathlib.Path(ask_file).read_text() if ask_file
               else prompts[pid]["prompt"])
        recipes = as_prompt(retrieve(ask, 3))
        variants = [(v, APPROACH_HINTS[(v - 1) % len(APPROACH_HINTS)],
                     "deepseek/deepseek-v4-flash") for v in range(1, n + 1)]
        if expert:
            variants.append((n + 1, EXPERT_HINT, EXPERT_MODEL))
        for v, hint, model in variants:
            f = outdir / f"{pid}v{v}.json"
            if f.exists():
                continue
            prompt = (f"{SYSTEM}\n\n{KNOWLEDGE}\n\n=== EXEMPLES VÉRIFIÉS ===\n"
                      f"{recipes}\n\n{hint}\n\n=== DEMANDE ===\n{ask}\n\n"
                      f"UNIQUEMENT le JSON du workflow.")
            raw, dt = gen_openrouter(prompt, model)
            wf = extract_json(raw)
            if wf and wf.get("nodes"):
                f.write_text(json.dumps(wf))
                print(f"  {pid} v{v} [{model.split('/')[-1]}]: généré "
                      f"({dt:.0f}s, {len(wf['nodes'])} nodes)", flush=True)
            else:
                print(f"  {pid} v{v}: génération inexploitable", flush=True)

    # execute all variants
    print("\n=== exécution sandbox de toutes les variantes ===", flush=True)
    r = subprocess.run([sys.executable, "-u", str(HERE / "executor.py"), "bestof"],
                       capture_output=True, text=True, timeout=3600)
    print("\n".join(r.stdout.splitlines()[-6:]), flush=True)

    # score: pick winner per pid
    results = {x["id"]: x for x in
               json.load(open(outdir / "_exec_results.json"))}
    order = {"RUNS-CLEAN": 0, "EXTERNAL-BOUNDARY": 1, "GENERATION-FAULT": 2,
             "IMPORT-REJECTED": 3, "HANG": 4, "MCP-SKIP": 5}
    print("\n=== VERDICT BEST-OF ===", flush=True)
    for pid in args:
        variants = []
        for v in range(1, n + 2 if expert else n + 1):
            vid = f"{pid}v{v}"
            if vid not in results:
                continue
            wf = json.load(open(outdir / f"{vid}.json"))
            verdict = results[vid]["verdict"].split(" ")[0]
            variants.append((order.get(verdict, 9), len(wf.get("nodes", [])), vid,
                             verdict))
        if not variants:
            print(f"  {pid}: aucune variante exploitable", flush=True)
            continue
        variants.sort()
        best = variants[0]
        print(f"  {pid}: GAGNANT {best[2]} [{best[3]}, {best[1]} nodes] | "
              + " ".join(f"{v[2]}={v[3]}" for v in variants), flush=True)


if __name__ == "__main__":
    main()
