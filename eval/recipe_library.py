#!/usr/bin/env python3
"""Verified recipe library + retrieval — stage-2 lever (RAG few-shot).

Builds an index of VERIFIED templates (RUNS-CLEAN gold + EXTERNAL-BOUNDARY
sound-graph) and retrieves the most similar ones for a user ask via a light
BM25-ish keyword scorer (free, local, no embeddings needed for v0).

The retrieved recipes are injected into the generation prompt as few-shot
examples — trimmed to skeleton (nodes: name/type/key params, connections) so
2-3 recipes cost ~2-3k tokens, not 20k.

Usage:
    python3 recipe_library.py build          # (re)build the index
    python3 recipe_library.py query "text"   # test retrieval
As a library: `recipes = retrieve(ask, k=3)` -> list of prompt-ready strings.
"""

from __future__ import annotations

import json
import math
import pathlib
import re
import sys
from collections import Counter

HERE = pathlib.Path(__file__).parent
LIB = HERE.parent / "data" / "recipe_library.json"
TPL_DIR = HERE.parent / "data" / "templates"

STOP = set("the a an of to for and or with in on at from into your my is are was "
           "be this that it as by when then if else use using new get set les des "
           "de la le un une et ou pour avec dans sur du au aux ce cette".split())


def _tokens(text: str) -> list[str]:
    return [t for t in re.findall(r"[a-zA-Z][a-zA-Z0-9_]+", (text or "").lower())
            if t not in STOP and len(t) > 2]


def _skeleton(wf: dict, max_nodes=20) -> dict:
    """Trim a workflow to its teachable skeleton."""
    nodes = []
    for n in (wf.get("nodes") or [])[:max_nodes]:
        e = {"name": n.get("name"), "type": n.get("type"),
             "typeVersion": n.get("typeVersion")}
        params = n.get("parameters") or {}
        keep = {k: v for k, v in params.items()
                if isinstance(v, (str, int, bool)) and len(str(v)) < 120}
        if keep:
            e["params"] = dict(list(keep.items())[:6])
        nodes.append(e)
    return {"nodes": nodes, "connections": wf.get("connections")}


def build() -> None:
    verdicts_file = HERE / "outputs" / "templates_top50" / "_exec_results.json"
    verdicts = {r["id"]: r["verdict"] for r in json.load(open(verdicts_file))}

    entries = []
    for f in sorted(TPL_DIR.glob("[0-9]*.json")):
        try:
            rec = json.load(open(f))
        except Exception:  # noqa: BLE001
            continue
        wf = rec.get("workflow") or {}
        if not wf.get("nodes"):
            continue
        tid = f.stem
        v = verdicts.get(f"p{tid}")
        grade = ("gold" if v == "RUNS-CLEAN" else
                 "sound" if (v or "").startswith("EXTERNAL-BOUNDARY") else "raw")
        node_types = [n.get("type", "").split(".")[-1] for n in wf.get("nodes", [])]
        e = {
            "id": tid, "grade": grade, "name": rec.get("name"),
            "views": rec.get("views"),
            "node_types": node_types[:25],
            "text": " ".join([rec.get("name") or "",
                              (rec.get("description") or "")[:600]] + node_types),
        }
        if grade in ("gold", "sound"):  # verified: embed skeleton directly
            e["skeleton"] = _skeleton(wf)
        entries.append(e)
    json.dump(entries, open(LIB, "w"), ensure_ascii=False)
    g = sum(1 for e in entries if e["grade"] == "gold")
    s = sum(1 for e in entries if e["grade"] == "sound")
    print(f"bibliothèque: {len(entries)} recettes ({g} gold, {s} sound, "
          f"{len(entries)-g-s} raw)")


LEARNED = HERE / "recipes_learned.jsonl"
QUARANTINE = HERE / "recipes_quarantine.jsonl"


def skeleton_defects(sk: dict) -> list[str]:
    """Défauts ENSEIGNABLES d'un squelette RAG — les motifs toxiques qui survivent au trim
    et que le modèle IMITE s'il les voit en exemple « vérifié » (mesuré : 7/125 recettes
    apprises portaient 'Lire X' = create spreadsheet, exactement le bug recopié par tous
    les builds CRM #4-#8 ; le RAG enseignait le bug). Déterministe, squelette seul.

    Garde anti-faux-positif : les checks de refs/connexions pendantes sont sautés si le
    squelette a pu être TRONQUÉ (>= 20 nœuds) — une réf vers un nœud élagué n'est pas un
    poison. Les checks par-nœud (nom-vs-op, merge) ne dépendent pas de la troncature."""
    out: list[str] = []
    nodes = (sk or {}).get("nodes") or []
    conns = (sk or {}).get("connections") or {}
    names = [n.get("name") for n in nodes]
    valid = set(names)
    trunc = len(nodes) >= 20

    def _incoming(name):
        c = 0
        for _src, cc in conns.items():
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l and l.get("node") == name:
                        c += 1
        return c

    for n in nodes:
        t = (n.get("type") or "").lower()
        nm = n.get("name") or ""
        p = n.get("params") or {}
        res = str(p.get("resource") or "")
        op = str(p.get("operation") or "")
        if t.endswith(".googledrive") and re.search(
                r"\b(trouver|trouve|chercher|cherche|recherch|find|search|lire)\b", nm, re.I):
            if res == "folder" or op in ("createFromText", "upload"):
                out.append(f"'{nm}' : création ({res or op}) déguisée en recherche")
        if (t.endswith(".googlesheets") and res == "spreadsheet"
                and re.search(r"\b(lire|lecture|read|lis)\b", nm, re.I)):
            out.append(f"'{nm}' : create spreadsheet déguisé en lecture")
        if (t.endswith(".merge") and str(p.get("mode")) == "chooseBranch"
                and _incoming(nm) >= 2):
            out.append(f"'{nm}' : merge chooseBranch à {_incoming(nm)} entrées (jette des branches)")
        if not trunc:
            for v in p.values():
                if isinstance(v, str):
                    for r in re.findall(r"\$\(['\"]([^'\"]+)['\"]\)", v):
                        if r not in valid:
                            out.append(f"'{nm}' : réf $('{r}') vers un nœud inexistant")
    for nm in {x for x in names if x and names.count(x) > 1}:
        out.append(f"'{nm}' : nom de nœud dupliqué")
    if not trunc:
        for src, cc in conns.items():
            if src not in valid:
                out.append(f"connexion depuis nœud inexistant '{src}'")
                continue
            for o in (cc.get("main") or []):
                for l in (o or []):
                    if l and l.get("node") not in valid:
                        out.append(f"'{src}' : connexion vers nœud inexistant "
                                   f"'{l.get('node')}'")
    return out


def learn(ask: str, wf: dict, *, trusted_curated: bool = False) -> bool:
    """Promote an explicitly curated non-customer example into the shared RAG.

    This function fails closed by default. Product/customer builds must never put
    prompts or workflows into this global store; callers have to cross an explicit
    curated-evaluation trust boundary. Deduplicated by title.

    GATE D'ENTRÉE : un workflow avec un défaut prêt-pour-prod HAUT n'entre JAMAIS dans
    le RAG (même si la livraison est passée, ex: barrière live indisponible/gate_off).
    Un RAG empoisonné enseigne ses bugs à tous les builds suivants — mesuré en réel."""
    if not trusted_curated:
        return False
    import time as _t
    try:
        from prod_lint import lint as _pl
        if any(d.get("sev") == "haut" for d in _pl(wf)):
            return False
    except Exception:  # noqa: BLE001
        pass
    name = (ask or "").strip()[:120]
    try:
        if LEARNED.exists() and any(json.loads(l).get("name") == name
                                    for l in LEARNED.read_text().splitlines() if l):
            return False
    except Exception:  # noqa: BLE001
        pass
    node_types = [n.get("type", "").split(".")[-1] for n in wf.get("nodes") or []]
    e = {"id": f"learned-{int(_t.time())}", "grade": "gold", "name": name,
         "views": 0, "node_types": node_types[:25],
         "text": " ".join([(ask or "")[:600]] + node_types),
         "skeleton": _skeleton(wf, max_nodes=30)}
    with open(LEARNED, "a") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")
    return True


def _load_learned(cap: int = 300) -> list[dict]:
    try:
        lines = LEARNED.read_text().splitlines()[-cap:]
        return [json.loads(l) for l in lines if l.strip()]
    except Exception:  # noqa: BLE001
        return []


def retrieve(ask: str, k: int = 3) -> list[dict]:
    entries = json.load(open(LIB)) + _load_learned()
    docs = [_tokens(e["text"]) for e in entries]
    df = Counter(t for d in docs for t in set(d))
    n_docs = len(docs)
    q = _tokens(ask)
    scored = []
    for e, d in zip(entries, docs):
        tf = Counter(d)
        score = sum(tf[t] / (tf[t] + 1.2) * math.log1p(n_docs / (1 + df[t]))
                    for t in q if t in tf)
        score *= {"gold": 1.35, "sound": 1.15, "raw": 1.0}[e["grade"]]
        scored.append((score, e))
    scored.sort(key=lambda x: -x[0])
    # GATE DE RÉCUPÉRATION : une entrée dont le squelette porte un motif toxique n'est
    # JAMAIS injectée en exemple (le modèle imite ce qu'on lui montre — mesuré : les
    # builds CRM recopiaient le 'Lire = create' d'une recette empoisonnée). On descend
    # la liste triée jusqu'à k squelettes PROPRES. Couvre aussi les 9k lazy et le futur.
    picked = []
    for s, e in scored:
        if s <= 0 or len(picked) >= k:
            break
        if "skeleton" not in e:      # lazy-load (seulement les candidats considérés)
            try:
                wf = json.load(open(TPL_DIR / f"{e['id']}.json"))["workflow"]
                e["skeleton"] = _skeleton(wf)
            except Exception:  # noqa: BLE001
                e["skeleton"] = {}
        try:
            if skeleton_defects(e.get("skeleton")):
                continue
        except Exception:  # noqa: BLE001
            pass
        picked.append(e)
    return picked


def as_prompt(recipes: list[dict]) -> str:
    parts = []
    for r in recipes:
        parts.append(f"### RECETTE VÉRIFIÉE ({'testée ✅' if r['grade']=='gold' else 'graphe validé'}): {r['name']}\n"
                     + json.dumps(r["skeleton"], ensure_ascii=False,
                                  separators=(",", ":"))[:4000])
    return "\n\n".join(parts)


if __name__ == "__main__":
    if sys.argv[1] == "build":
        build()
    else:
        for r in retrieve(" ".join(sys.argv[2:]) or sys.argv[1], 3):
            print(f"[{r['grade']}] {r['name']} ({r['views']}v) "
                  f"nodes={r['node_types'][:8]}")
