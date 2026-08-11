#!/usr/bin/env python3
"""AUTONOMOUS REAL-MODE LOOP v2 — hill-climbing with rollback.

v2 fixes the 3 failures of the v1 exam:
  A. EARLY-ERROR VISIBILITY: when no node trace exists, fall back to the DB
     verdict message + our own config-issues pre-flight — never repair blind.
  B. CHECKPOINT + ROLLBACK: every round is SCORED (status rank + trace depth +
     terminals reached + expected file). A repair that regresses is discarded:
     we revert to the best workflow before the next attempt.
  C. TARGETED REPAIRS NEAR SUCCESS: when the best round is close to the goal,
     the repairer is ORDERED to touch only the named blocking node(s).

Usage: python3 real_loop.py <workflow.json> [--rounds 8] [--expect-file /tmp/x]
"""

from __future__ import annotations

import json
import os
import pathlib
import subprocess
import sys
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("OPENROUTER_API_KEY",
                      (HERE.parent / ".env").read_text()
                      .split("OPENROUTER_API_KEY=")[1].split()[0])
from executor import db_verdict  # noqa: E402
from fix_loop import llm_repair, normalize_connections  # noqa: E402
from telemetry import config_issues, execution_report  # noqa: E402
from validator import validate, repair, _catalog  # noqa: E402

_CTX = verified_tls_context()
RUNID = "REALRUN0OBSERV01"  # real_run.py's fixed workflow id


def probe(url: str) -> str:
    try:
        req = urllib.request.Request(url.split("{{")[0].rstrip("?&"),
                                     headers={"User-Agent": "n8n-verified-probe"})
        return urllib.request.urlopen(req, timeout=20, context=_CTX)\
            .read()[:800].decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return f"(probe: {e})"


def terminals_of(wf: dict) -> list[str]:
    sub = ("lmchat", "memory", "embeddings", "outputparser", "tool",
           "retriever", "textsplitter", "documentloader", "trigger")
    sources = {s for s, o in (wf.get("connections") or {}).items()
               if (o or {}).get("main")}
    terms = [n["name"] for n in wf["nodes"]
             if n["name"] not in sources
             and not any(k in n["type"].lower() for k in sub)]
    if not terms:  # N-fix: never return empty (success would be impossible)
        terms = [n["name"] for n in wf["nodes"] if n["name"] not in sources]
    return terms


def assess(wf: dict, expect: str | None) -> dict:
    """Score the last real run. Higher = closer to the goal."""
    rep = execution_report(RUNID)
    status = rep.get("status")
    nodes = rep.get("nodes") or {}
    err = rep.get("error") or {}
    terms = terminals_of(wf)
    terms_ran = [t for t in terms if t in nodes]
    file_ok = bool(expect) and pathlib.Path(expect).exists()
    # capability I: SEMANTIC assertions — the file must satisfy the CLIENT's
    # goal, not merely exist (forbidden fallback strings = failure)
    forbid = os.environ.get("RL_FORBID", "")
    forbid = (forbid + "|" if forbid else "") + r"undefined|>null<|NaN"
    require = os.environ.get("RL_REQUIRE", "")  # regexes qui DOIVENT matcher
    if file_ok and (forbid or require):
        content = pathlib.Path(expect).read_text(errors="replace")
        import re as _re
        bad = [f for f in forbid.split("|") if f and _re.search(f, content)]
        missing = [r for r in require.split("§") if r and not _re.search(r, content)]
        # scoring sémantique granulaire: un progrès partiel doit se VOIR
        globals()['_sem_adj'] = -12 * len(bad) + 20 * (
            len([r for r in require.split("§") if r]) - len(missing))
        if bad or missing:
            file_ok = False
            err = {"message": (f"SORTIE VIDE DE SENS: le fichier existe mais "
                               + (f"contient les marqueurs d'échec {bad}. " if bad else "")
                               + (f"Il MANQUE le contenu attendu (regex non "
                                  f"satisfaites: {missing}). " if missing else "")
                               + "Le mapping des données en amont est faux — utilise "
                                 "les VRAIS noms de champs des sondages fournis. "
                               + f"Extrait du fichier: {content[:300]}"),
                   "node": None}
    score = len(nodes) * 5 + len(terms_ran) * 30 + globals().pop('_sem_adj', 0)
    if status == "success":
        score += 40
        if terms_ran and (file_ok or not expect):
            score += 200  # verified success
    # early-error fallback context (capability A)
    msg = (err.get("message") or "")
    if not nodes:
        st, nd, m2 = db_verdict(RUNID)
        msg = msg or m2
        iss = config_issues(wf)
        if iss:
            msg += " | pré-vol: " + " ; ".join(iss[:5])
    # capability D (exam-v2 lesson): DEAD-FLOW diagnosis synthesis — on a
    # "success" with unreached terminals, NAME the node where items die and
    # show its parameters + what actually entered it
    if status == "success" and terms and not terms_ran and nodes:
        dead = None
        last_alive = None
        for name, e in nodes.items():
            if (e.get("items_out") or 0) == 0 and e.get("status") == "ok":
                dead = name
                break
            last_alive = (name, e.get("output_sample"))
        if dead:
            node_def = next((n for n in wf["nodes"] if n["name"] == dead), {})
            msg = (f"FLUX MORT: le node « {dead} » sort 0 items (aucune erreur, "
                   f"il FILTRE tout). Ses paramètres: "
                   f"{json.dumps(node_def.get('parameters', {}), ensure_ascii=False)[:600]}. "
                   + (f"Ce qui entre (sortie de « {last_alive[0]} »): "
                      f"{json.dumps(last_alive[1], ensure_ascii=False)[:400]}"
                      if last_alive else ""))
            err = {"message": msg, "node": dead}
    return {"status": status, "score": score, "nodes": nodes, "error": err or {},
            "msg": msg[:400], "terms": terms, "terms_ran": terms_ran,
            "file_ok": file_ok, "success": status == "success" and bool(terms_ran)
            and (file_ok or not expect)}


def main() -> None:
    src = pathlib.Path(sys.argv[1])
    rounds = int(sys.argv[sys.argv.index("--rounds") + 1]) if "--rounds" in sys.argv else 8
    expect = sys.argv[sys.argv.index("--expect-file") + 1] if "--expect-file" in sys.argv else None
    ask = (pathlib.Path(sys.argv[sys.argv.index("--ask") + 1]).read_text()
           if "--ask" in sys.argv else None)
    work = src.with_name(src.stem + "_rl.json")
    wf = json.load(open(src))
    best_wf, best_score, best_ass = None, -1, None
    attempts: list[str] = []  # capability E: memory of failed repair attempts
    stagnation, regenerated = 0, False
    probes_seen: list[str] = []

    for rnd in range(1, rounds + 1):
        print(f"\n===== ROUND {rnd} =====", flush=True)
        wf, applied = repair(wf, validate(wf, _catalog()))
        if applied:
            print(f"  déterministe: {len(applied)}", flush=True)
        json.dump(wf, open(work, "w"))
        subprocess.run([sys.executable, str(HERE / "real_run.py"), str(work)],
                       capture_output=True, text=True, timeout=900)
        ass = assess(wf, expect)
        print(f"  statut: {ass['status']} | score: {ass['score']} | "
              f"trace: {len(ass['nodes'])} nodes | terminaux: "
              f"{len(ass['terms_ran'])}/{len(ass['terms'])} | "
              f"err: {ass['msg'][:90]}", flush=True)

        if ass["success"]:
            json.dump(wf, open(src.with_name(src.stem + "_VERIFIED.json"), "w"))
            print(f"  ✅ SUCCÈS VÉRIFIÉ (round {rnd}) — sauvé *_VERIFIED.json",
                  flush=True)
            return

        # capability B: rollback on regression
        if ass["score"] >= best_score:  # >= : mouvements latéraux autorisés
            best_wf, best_score, best_ass = json.loads(json.dumps(wf)), ass["score"], ass
            stagnation = 0 if ass["score"] > best_score else stagnation + 1
        elif best_wf is not None:
            print(f"  ↩ régression (score {ass['score']} < {best_score}) — rollback",
                  flush=True)
            wf, ass = json.loads(json.dumps(best_wf)), best_ass
            stagnation += 1

        # capability H: plateau -> REGENERATE from scratch with all lessons
        # (patching a structurally-bad base is harder than a clean expert rebuild)
        if stagnation >= 2 and ask and not regenerated:
            regenerated, stagnation = True, 0
            # H-fix: a regeneration starts a NEW LINEAGE — it must not be
            # instantly killed by comparison against the old plateau
            best_wf, best_score, best_ass = None, -1, None
            print("  ♻️ PLATEAU — régénération experte (nouvelle lignée, "
                  "score remis à zéro)", flush=True)
            lessons = ("\nLEÇONS DES SONDAGES RÉELS:\n" + "\n".join(probes_seen[-3:])
                       if probes_seen else "")
            fails = ("\nPATTERNS INTERDITS (déjà échoués):\n- "
                     + "\n- ".join(attempts[-5:]) if attempts else "")
            gen_prompt = (
                "Tu es un ingénieur n8n expert. Construis le workflow n8n COMPLET "
                "et IMPORTABLE. RÈGLES: aucun réseau dans les Code nodes (node "
                "httpRequest uniquement); pas d'executeCommand; Code nodes: "
                "return items.map(x=>({json:{...}})) — jamais de primitives; "
                "fichiers sous /tmp; l'API geo par lat/lon ne renvoie QUE la "
                "commune du point — utiliser l'EPCI; OFGL: champ exer est une "
                "DATE (where: year(exer)=2022 etc.), champs agregat/montant/ptot."
                f"{lessons}{fails}\n\n=== SPEC ===\n{ask}\n\nUNIQUEMENT le JSON.")
            from harness import extract_json, gen_openrouter
            raw, _ = gen_openrouter(gen_prompt, "anthropic/claude-sonnet-4.5")
            fresh = extract_json(raw)
            if fresh and fresh.get("nodes"):
                normalize_connections(fresh)
                fresh, _ = repair(fresh, validate(fresh, _catalog()))
                wf = fresh
                attempts.append(f"round {rnd}: RÉGÉNÉRATION complète")
                continue  # run it next round without an extra repair

        # capability C: targeted directive near success
        near = best_score >= 40 + 30  # ran + at least close
        missing_terms = [t for t in ass["terms"] if t not in ass["terms_ran"]]
        fail_node = (ass["error"] or {}).get("node")
        target = fail_node or (missing_terms[0] if missing_terms else None)
        directive = ""
        if near and target:
            directive = (f"\nDIRECTIVE STRICTE: le workflow est PRESQUE bon. "
                         f"NE réécris PAS l'ensemble. Modifie UNIQUEMENT ce qui "
                         f"bloque « {target} » (et sa connexion immédiate si "
                         f"nécessaire). Tous les autres nodes doivent rester "
                         f"STRICTEMENT identiques.")

        # capability J: on semantic/unattributed failures, probe ALL external
        # sources (RSS included) + inject the KNOWN output shapes of source nodes
        KNOWN_OUTPUTS = {
            "rssfeedread": "title, link, content, contentSnippet, isoDate, "
                           "pubDate, creator (PAS de champ 'titre'/'description')",
            "httprequest": "la réponse HTTP (json éclaté en items si tableau; "
                           "texte sous $json.data si responseFormat=text)",
        }
        probe_ctx = ""
        semantic_fail = fail_node is None and ("VIDE DE SENS" in ass["msg"]
                                               or "FLUX MORT" in ass["msg"])
        targets = []
        for n in wf["nodes"]:
            t_ = n["type"].lower()
            url = str((n.get("parameters") or {}).get("url", ""))
            if n["name"] == fail_node and "httprequest" in t_ and url.startswith("http"):
                targets.append((n["name"], url))
            elif semantic_fail and url.startswith("http") \
                    and any(k in t_ for k in ("httprequest", "rssfeedread")):
                targets.append((n["name"], url))
        for name, url in targets[:3]:
            p_ = probe(url)
            probes_seen.append(f"{url[:90]} -> {p_[:200]}")
            probe_ctx += f"\nSONDAGE RÉEL de « {name} » ({url[:90]}):\n{p_[:500]}\n"
        shapes = {k: v for k, v in KNOWN_OUTPUTS.items()
                  if any(k in n["type"].lower() for n in wf["nodes"])}
        if shapes and (semantic_fail or fail_node):
            probe_ctx += "\nSORTIES RÉELLES DES NODES SOURCES (n8n):\n" + "\n".join(
                f"  - {k}: {v}" for k, v in shapes.items()) + "\n"
        # sur échec sémantique: montrer les SORTIES RÉELLES des nodes amont du
        # terminal — le réparateur doit concilier LES DEUX shapes dans son code
        if semantic_fail and ass["terms"]:
            term = ass["terms"][0]
            ups = [s for s, o in (wf.get("connections") or {}).items()
                   for br in ((o or {}).get("main") or []) for t_ in (br or [])
                   if (t_.get("node") if isinstance(t_, dict) else t_) == term]
            # remonter 2 niveaux (le générateur HTML est souvent juste avant)
            ups += [s for s, o in (wf.get("connections") or {}).items()
                    for br in ((o or {}).get("main") or []) for t_ in (br or [])
                    if (t_.get("node") if isinstance(t_, dict) else t_) in ups]
            seen_up = []
            for u in dict.fromkeys(ups):
                e = ass["nodes"].get(u) or {}
                if e.get("output_sample") is not None:
                    seen_up.append(f"  - sortie réelle de « {u} »: "
                                   + json.dumps(e["output_sample"],
                                                ensure_ascii=False)[:350])
            if seen_up:
                probe_ctx += ("\nDONNÉES RÉELLES EN AMONT DU TERMINAL (ton code "
                              "doit consommer EXACTEMENT ces champs):\n"
                              + "\n".join(seen_up[:4]) + "\n")

        trace = "\n".join(
            f"  - {name}: {e['status']}, {e.get('items_out','?')} items"
            + (f" | {e['error'][:80]}" if e.get("error") else "")
            for name, e in list(ass["nodes"].items())[:14]) or "  (aucune trace)"
        # capability M: show the FAILING CODE itself — the repairer must READ
        # the broken line, not guess it (rut: same error repeated 6x blind)
        code_ctx = ""
        failed_names = [n_ for n_, e in ass["nodes"].items()
                        if e.get("status") == "FAILED"]
        if fail_node:
            failed_names.insert(0, fail_node)
        for fn in dict.fromkeys(failed_names):
            nd = next((n for n in wf["nodes"] if n["name"] == fn), None)
            if nd and nd["type"].endswith(".code"):
                code_ctx = (f"\nCODE ACTUEL DU NODE FAUTIF « {fn} » (corrige CE "
                            f"code précisément):\n```\n"
                            f"{(nd['parameters'].get('jsCode') or '')[:1200]}\n```\n")
                break
        mem = ""
        if attempts:
            mem = ("\nTENTATIVES PRÉCÉDENTES ÉCHOUÉES (ne les répète JAMAIS):\n- "
                   + "\n- ".join(attempts[-4:]))
        context = (f"EXÉCUTION RÉELLE round {rnd} — statut {ass['status']}\n"
                   f"ERREUR: {ass['msg']}\nNODE FAUTIF: {fail_node}\n"
                   f"TERMINAUX NON ATTEINTS: {missing_terms[:4]}\n"
                   f"TRACE:\n{trace}\n{code_ctx}{probe_ctx}{directive}{mem}\n"
                   "RÈGLES: pas de réseau dans les Code nodes (ni fetch ni $http ni "
                   "axios — utiliser un node httpRequest); pas d'executeCommand; "
                   "fichiers sous /tmp uniquement; format des params lié à la "
                   "typeVersion. Corrige la CAUSE RACINE uniquement.")
        model = ("anthropic/claude-sonnet-4.5" if rnd >= 2
                 else "deepseek/deepseek-v4-flash")
        fixed = llm_repair(wf, context, model)
        if fixed and fixed.get("nodes"):
            normalize_connections(fixed)
            # capability F: STATIC GATE — reject fatal repairs BEFORE burning a
            # real run (a V12 network-in-code would waste a whole round)
            fatal = [i for i in validate(fixed, _catalog())
                     if i["code"] in ("V12-network-in-code",) and i["severity"] == "error"]
            if fatal:
                note = (f"round {rnd}: réparation REJETÉE au portail statique — "
                        f"{fatal[0]['detail']} (node {fatal[0].get('node')})")
                attempts.append(note)
                print(f"  🚫 {note}", flush=True)
            else:
                attempts.append(f"round {rnd}: réparation appliquée — à vérifier")
                wf = fixed
        # enrich attempt memory with the OUTCOME observed next round
        if len(attempts) >= 2 and ass["msg"]:
            attempts[-2] = attempts[-2].split(" → résultat:")[0] \
                + f" → résultat: {ass['msg'][:90]}"

    print(f"\n⛔ non résolu en {rounds} rounds (meilleur score: {best_score})",
          flush=True)


if __name__ == "__main__":
    main()
