"""CERTIFICATION DES TEMPLATES DU MARCHÉ — le vocabulaire vient du marché, pas de nos
builds (l'idée de Loeis, 17/07 : « on a 9 000 templates, pourquoi payer des builds ? »).

Pipeline par template, coût LLM ZÉRO :
  1. filtre d'éligibilité : tous les types de nœuds connus du catalogue, services
     couverts par les comptes dorés (ou substituables, ou sans compte) ;
  2. réparations déterministes (la même chaîne que la livraison : idempotence,
     syntaxe JS, formes réelles, résilience...) + substitution de services vers les
     comptes dorés (OpenAI -> Gemini...) ;
  3. verrous statiques (prod_lint haut, hors classe credential — le banc tranche) ;
  4. EXÉCUTION RÉELLE au banc (comptes dorés, données semées) ;
  5. vert strict (zéro erreur, zéro compte manquant) -> PROMOTION en squelette
     (dédup par signature structurelle) -> le mineur de fragments fait le reste.

Un template du marché n'entre JAMAIS sans exécution prouvée : c'est la leçon des
7 recettes « gold » empoisonnées. La barre est la même que pour nos builds — seul
le coût change (banc seul, pas de génération).

Usage : python3 certify_templates.py --limit 40 [--min-views 500] [--dry]
État repris dans data/certify_state.json (idempotent, relançable chaque nuit).
"""
from __future__ import annotations

import argparse
import json
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).parent
sys.path.insert(0, str(HERE))

from idem_fix import (fix_agent_prompt_type,  # noqa: E402
                      fix_gmail_get, fix_ia_retry, fix_idem_batch_carry,
                      fix_idempotent_storage, fix_input_item_mode,
                      fix_malformed_idem_search, fix_merge_recombine,
                      fix_notion_database_page, fix_read_masquerade,
                      fix_return_shape, fix_service_substitution,
                      fix_sheets_append_schema, fix_structural_dedup,
                      fix_source_resilience, fix_webhook_response_mode)
from js_lint import fix_js_apostrophes  # noqa: E402

TPL_DIR = HERE.parent / "data" / "templates"
STATE = HERE.parent / "data" / "certify_state.json"
GOLDEN = json.load(open(HERE / "golden_creds.json"))
SCHEMAS = json.load(open(HERE / "schemas.json"))

# services qui tournent au banc : credential doré, OU aucun compte requis
_GOLDEN_TYPES = set(GOLDEN.get("credentials") or {})
# telegramApi RÉACTIVÉ le 18/07 : token rafraîchi par l'utilisateur + chat doré
# capté (5208904816) + envoi réel prouvé au banc. L'ancien discard du token mort
# re-rejetait silencieusement les 1 083 templates Telegram (trouvé le 19/07).
_KEYLESS = {"code", "set", "if", "switch", "merge", "filter", "noop", "html",
            "splitout", "aggregate", "summarize", "limit", "wait", "datetime",
            "itemlists", "markdown", "xml", "extractfromfile", "converttofile",
            "httprequest", "rssfeedread", "webhook", "respondtowebhook",
            "scheduletrigger", "crontrigger", "manualtrigger", "interval",
            "splitinbatches", "renamekeys", "crypto", "stickynote"}


def _reheal(wf: dict) -> int:
    """La même chaîne déterministe que la livraison (sans le serveur)."""
    n = 0
    gj = GOLDEN.get("credentials") or {}
    idx = {t: {"id": v.get("id"), "name": v.get("name")} for t, v in gj.items()}
    for fx in (fix_structural_dedup,
               lambda w: fix_service_substitution(w, idx),
               fix_js_apostrophes, fix_notion_database_page, fix_gmail_get,
               fix_webhook_response_mode, fix_agent_prompt_type, fix_ia_retry,
               fix_source_resilience, fix_malformed_idem_search,
               fix_idem_batch_carry, fix_read_masquerade,
               fix_input_item_mode, fix_return_shape, fix_idempotent_storage,
               fix_merge_recombine, fix_sheets_append_schema):
        try:
            n += fx(wf) or 0
        except Exception:  # noqa: BLE001
            pass
    return n


def _has_cycle(wf: dict) -> bool:
    """Cycle dans le graphe main (boucle d'agent/retry) : au banc = exécution
    infinie qui affame n8n (vu en réel). Refusé à la certification."""
    conns = wf.get("connections") or {}
    adj = {}
    for s, cc in conns.items():
        for outs in (cc.get("main") or []):
            for l in (outs or []):
                if l:
                    adj.setdefault(s, []).append(l["node"])
    WHITE, GRAY, BLACK = 0, 1, 2
    color = {}
    def dfs(u):
        color[u] = GRAY
        for v in adj.get(u, []):
            c = color.get(v, WHITE)
            if c == GRAY:
                return True
            if c == WHITE and dfs(v):
                return True
        color[u] = BLACK
        return False
    return any(color.get(u, WHITE) == WHITE and dfs(u) for u in adj)


def eligible(wf: dict) -> str | None:
    """None si le template peut tourner au banc, sinon la raison de l'exclusion."""
    nodes = wf.get("nodes") or []
    if any(not isinstance(n, dict) for n in nodes) or \
            any(not isinstance(c, dict) for c in (wf.get("connections") or {}).values()):
        return "JSON malformé (export ancien)"   # vu #600 : crash 'str'.get
    # .wait n'est PLUS refusé : le banc le neutralise en passe-plat depuis le 18/07
    # (le squelette stocké garde le VRAI nœud Wait — live_verify copie à l'entrée).
    if any((n.get("type") or "").endswith(".executeWorkflow") for n in nodes):
        return "sous-workflow : le banc ne peut pas fournir le workflow appelé"
    if not 3 <= len(nodes) <= 60:
        return f"taille {len(nodes)}"
    # graphes CYCLIQUES (boucles d'agent) : ACCEPTÉS depuis le 19/07 — le banc
    # porte un executionTimeout=120s (prouvé sur boucle infinie volontaire : le banc
    # survit et rend la main). Le couperet juge ce qui a tourné.
    for n in nodes:
        t = n.get("type") or ""
        if t not in SCHEMAS and not t.startswith("n8n-nodes-base.stickyNote"):
            return f"type inconnu {t.split('.')[-1][:24]}"
        s = t.lower().split(".")[-1]
        if s in _KEYLESS or s.endswith("trigger") or s.endswith("tool"):
            continue
        ctypes = (SCHEMAS.get(t) or {}).get("credentials") or []
        if not ctypes:
            continue
        if not any(c in _GOLDEN_TYPES for c in ctypes):
            # substituable ? (famille LLM-chat gérée par la substitution)
            if "lmchat" in s or s in ("openai", "googlegemini"):
                continue
            return f"service sans compte doré : {s[:24]}"
    return None


def certify(limit: int, min_views: int, dry: bool) -> None:
    import importlib
    lv_mod = importlib.import_module("live_verify")
    sk_mod = importlib.import_module("skeleton_lib")
    state = {"done": [], "certified": []}
    if STATE.exists():
        state = json.loads(STATE.read_text())
    done = set(state["done"])
    # classement : vues décroissantes (la popularité pondère la couverture du marché)
    metas = []
    _dirs = [TPL_DIR, TPL_DIR.parent / "templates_github"]
    _files = [f for d in _dirs if d.exists() for f in sorted(d.glob("*.json"))]
    for f in _files:
        if f.stem in done:
            continue
        try:
            d = json.load(open(f))
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(d, dict):   # exports legacy en forme de liste : ignorés
            continue
        if (d.get("views") or 0) >= min_views:
            metas.append((d.get("views") or 0, f.stem, d))
    metas.sort(reverse=True, key=lambda x: x[0])
    print(f"{len(metas)} candidats (vues >= {min_views}), on en tente {limit}")
    n_ok = n_ko = n_inel = 0
    # PARALLÉLISME : l'examen est dominé par l'attente du banc (n8n encaisse 6-8
    # exécutions simultanées, prouvé en campagne). Les VERDICTS et écritures
    # (état, squelettes) restent dans le fil principal — même qualité, ~6x plus vite.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _bench_one(args):
        tid, d, wf = args
        try:
            return tid, d, wf, lv_mod.live_verify(wf, timeout_s=90), None
        except Exception as e:  # noqa: BLE001
            return tid, d, wf, None, str(e)[:80]

    pool = ThreadPoolExecutor(max_workers=6)
    pending, meta_iter = [], iter(metas)

    def _prep_next():
        for views, tid, d in meta_iter:
            wf = d.get("workflow") or {}
            if isinstance(wf, dict) and isinstance(wf.get("workflow"), dict):
                wf = wf["workflow"]
            if not isinstance(wf, dict):
                state["done"].append(tid)
                continue
            reason = eligible(wf)
            state["done"].append(tid)
            if reason:
                continue
            wf = json.loads(json.dumps(wf))
            wf["nodes"] = [n for n in wf["nodes"]
                           if not (n.get("type") or "").endswith(".stickyNote")]
            _reheal(wf)
            return (tid, d, wf)
        return None

    for _ in range(6):
        nxt = _prep_next()
        if nxt:
            pending.append(pool.submit(_bench_one, nxt))
    while pending and n_ok + n_ko < limit:
        done_f = next(as_completed(pending))
        pending.remove(done_f)
        tid, d, wf, lv, err = done_f.result()
        views = d.get("views") or 0
        if err or lv is None:
            print(f"  [banc] {tid}: {err}", flush=True)
        else:
            nds = lv.get("nodes") or []
            errs = [x for x in nds if x["status"] == "error"]
            needs = [x for x in nds if x["status"] == "needs_account"]
            ran_ok = [x for x in nds if x["status"] in ("ok", "empty")]
            if (lv.get("ran") and not errs and not needs
                    and len(ran_ok) >= max(3, len(wf["nodes"]) // 2)):
                ask = f"{d.get('name', '')} — {str(d.get('description', ''))[:160]}"
                added = sk_mod.store_skeleton_auto(
                    ask, wf, max_lib=400, trusted_curated=True
                )
                n_ok += 1
                state["certified"].append(tid)
                print(f"  CERTIFIÉ {tid} « {d.get('name', '')[:40]} » {views}v "
                      + ("squelette ajouté" if added else "doublon"), flush=True)
            else:
                n_ko += 1
        STATE.write_text(json.dumps(state))
        nxt = _prep_next()
        if nxt:
            pending.append(pool.submit(_bench_one, nxt))
    pool.shutdown(wait=False)
    print(f"\n===== {n_ok} certifié(s), {n_ko} rejeté(s) =====")
    return
    for views, tid, d in metas:
        if n_ok + n_ko >= limit:
            break
        wf = d.get("workflow") or {}
        if isinstance(wf, dict) and isinstance(wf.get("workflow"), dict):
            wf = wf["workflow"]               # certains exports sont imbriqués
        if not isinstance(wf, dict):          # workflow en chaîne : export malformé
            state["done"].append(tid)
            n_inel += 1
            continue
        reason = eligible(wf)
        state["done"].append(tid)
        if reason:
            n_inel += 1
            continue
        wf = json.loads(json.dumps(wf))
        # stickyNotes : décoratifs, jamais exécutés — retirés
        wf["nodes"] = [n for n in wf["nodes"]
                       if not (n.get("type") or "").endswith(".stickyNote")]
        nfix = _reheal(wf)
        if dry:
            print(f"  [dry] {tid} « {d.get('name', '')[:44]} » {views}v "
                  f"{len(wf['nodes'])}n, {nfix} réparation(s)", flush=True)
            continue
        try:
            lv = lv_mod.live_verify(wf, timeout_s=120)
            _bench_fails = 0
        except Exception as e:  # noqa: BLE001
            print(f"  [banc indisponible] {tid} : {str(e)[:60]}", flush=True)
            state["done"].remove(tid)
            _bench_fails = globals().get("_BF", 0) + 1
            globals()["_BF"] = _bench_fails
            if _bench_fails >= 3:   # 3 échecs de banc D'AFFILÉE : on s'arrête vraiment
                break
            time.sleep(30)
            continue
        globals()["_BF"] = 0
        nds = lv.get("nodes") or []
        errs = [x for x in nds if x["status"] == "error"]
        needs = [x for x in nds if x["status"] == "needs_account"]
        ran_ok = [x for x in nds if x["status"] in ("ok", "empty")]
        verdict = "CERTIFIÉ" if (lv.get("ran") and not errs and not needs
                                 and len(ran_ok) >= max(3, len(wf["nodes"]) // 2)) \
            else "rejeté"
        if verdict == "CERTIFIÉ":
            ask = f"{d.get('name', '')} — {str(d.get('description', ''))[:160]}"
            added = sk_mod.store_skeleton_auto(
                ask, wf, max_lib=400, trusted_curated=True
            )
            n_ok += 1
            state["certified"].append(tid)
            print(f"  CERTIFIÉ {tid} « {d.get('name', '')[:44]} » {views}v "
                  f"{len(wf['nodes'])}n, {nfix} rép., squelette "
                  + ("ajouté" if added else "doublon structurel"), flush=True)
        else:
            n_ko += 1
            why = (errs[0]["node"] + ": " + errs[0]["msg"][:46]) if errs else \
                  (f"{len(needs)} compte(s) manquant(s)" if needs else "trop peu exécuté")
            print(f"  rejeté  {tid} « {d.get('name', '')[:40]} » — {why}", flush=True)
        STATE.write_text(json.dumps(state))
        time.sleep(2)   # ménage le banc
    print(f"\n===== {n_ok} certifié(s), {n_ko} rejeté(s), {n_inel} inéligible(s) =====")


if __name__ == "__main__":
    # UNE SEULE instance à la fois : deux certificateurs écraseraient mutuellement
    # certify_state.json (dernier écrivain gagne -> heures de travail perdues)
    import subprocess
    _others = subprocess.run(["pgrep", "-f", "certify_templates"],
                             capture_output=True, text=True).stdout.split()
    import os as _os
    if [p for p in _others if p != str(_os.getpid())]:
        print("une certification tourne déjà — on la laisse finir")
        raise SystemExit(0)
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--min-views", type=int, default=500)
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    certify(a.limit, a.min_views, a.dry)
