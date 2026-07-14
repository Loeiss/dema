#!/usr/bin/env python3
"""THE PRODUCT LOOP — generate → verify → repair → re-verify, fully local.

Takes a generator dir with _exec_results.json, repairs every failed workflow:
  1. DETERMINISTIC repairs first (free): validator auto-repair + connection
     normalization (missing type/index — a top weak-model fault).
  2. LLM repair via OpenRouter (default: DeepSeek V4-Flash, ~0.2c/fix): the
     model gets the broken workflow + the EXACT sandbox error + the rules.
  3. Output goes to <gen>_fix/ — then re-run executor on it, iterate.

Usage:
    export OPENROUTER_API_KEY=...
    python3 fix_loop.py deepseek_deepseek-v4-flash [model]
"""

from __future__ import annotations

import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
from harness import extract_json, gen_openrouter  # noqa: E402
from telemetry import build_context  # noqa: E402
from validator import validate, repair, _catalog  # noqa: E402

RULES = (HERE / "knowledge_pack.txt").read_text()[:6000]  # rules + type lists head


def normalize_connections(wf: dict) -> list[str]:
    """Fill missing type/index in connection entries (top weak-model fault)."""
    fixed = []
    for src, outs in (wf.get("connections") or {}).items():
        for ctype, branches in (outs or {}).items():
            for branch in (branches or []):
                for t in (branch or []):
                    if isinstance(t, dict):
                        if "type" not in t:
                            t["type"] = ctype if ctype != "main" else "main"
                            fixed.append(f"{src}: +type")
                        if "index" not in t:
                            t["index"] = 0
                            fixed.append(f"{src}: +index")
    return fixed


def llm_repair(wf: dict, context: str, model: str) -> dict | None:
    prompt = f"""Tu es un ingénieur n8n expert en débogage. Ce workflow a ÉCHOUÉ en sandbox.

=== TÉLÉMÉTRIE COMPLÈTE DE L'ÉCHEC ===
(note: les nodes "Mock: X"/"EVAL Start" sont des artefacts du sandbox de test —
ils remplacent les triggers; ne les recrée JAMAIS dans ta correction)
{context}

{RULES}

WORKFLOW CASSÉ:
{json.dumps(wf, separators=(',', ':'))[:20000]}

Diagnostique la cause racine à partir de la télémétrie, corrige-la (+ toute violation
évidente des règles et tous les problèmes de config listés).
Réponds avec UNIQUEMENT le JSON complet du workflow corrigé (name, nodes, connections, settings)."""
    raw, dt = gen_openrouter(prompt, model)
    print(f"    LLM repair: {dt:.1f}s", flush=True)
    return extract_json(raw)


def main() -> None:
    gen = sys.argv[1]
    model = sys.argv[2] if len(sys.argv) > 2 else "deepseek/deepseek-v4-flash"
    indir = HERE / "outputs" / gen
    suffix = sys.argv[3] if len(sys.argv) > 3 else "fix"
    outdir = HERE / "outputs" / f"{gen}_{suffix}"
    outdir.mkdir(parents=True, exist_ok=True)
    catalog = _catalog()

    results = json.load(open(indir / "_exec_results.json"))
    fails = [r for r in results
             if r["verdict"] in ("GENERATION-FAULT", "IMPORT-REJECTED", "HANG")]
    print(f"{len(fails)} workflows à réparer ({gen}) avec {model}\n", flush=True)

    for r in fails:
        pid = r["id"]
        src = indir / f"{pid}.json"
        if not src.exists():  # import-rejected may still have parsed json
            print(f"--- {pid}: pas de json source, skip", flush=True)
            continue
        print(f"--- {pid} ({r['verdict']})", flush=True)
        wf = json.load(open(src))

        # 1) deterministic repairs (free)
        det = normalize_connections(wf)
        issues = validate(wf, catalog)
        wf, applied = repair(wf, issues)
        if det or applied:
            print(f"    auto-repairs: {len(det)+len(applied)}", flush=True)

        # 2) LLM repair with FULL telemetry (per-node trace + config pre-flight)
        wfid = (f"EX2{pid}" + "X" * 16)[:16]  # the executor's deterministic id
        context = build_context(pid, wfid, wf)
        if "aucune télémétrie" in context:
            context = (f"ERREUR: {(r.get('detail') or r['verdict'])[:400]}"
                       + (f"\nNODE: {r['node']}" if r.get("node") else ""))
        fixed = llm_repair(wf, context, model)
        if fixed and isinstance(fixed.get("nodes"), list) and fixed["nodes"]:
            # purge any sandbox-artifact nodes the LLM may have copied from errors
            fixed["nodes"] = [n for n in fixed["nodes"]
                              if not str(n.get("name", "")).startswith(("Mock: ", "EVAL Start"))]
            for ghost in [k for k in (fixed.get("connections") or {})
                          if k.startswith(("Mock: ", "EVAL Start"))]:
                del fixed["connections"][ghost]
            # re-apply deterministic guards on the LLM output too
            normalize_connections(fixed)
            fixed, _ = repair(fixed, validate(fixed, catalog))
            (outdir / f"{pid}.json").write_text(json.dumps(fixed, indent=1))
            print("    -> réparé, sauvé", flush=True)
        else:
            # keep the deterministically-repaired original as fallback
            (outdir / f"{pid}.json").write_text(json.dumps(wf, indent=1))
            print("    -> LLM repair inexploitable, fallback auto-réparé", flush=True)

    print(f"\nfini -> {outdir}  (lancer: executor.py {gen}_fix)", flush=True)


if __name__ == "__main__":
    main()
