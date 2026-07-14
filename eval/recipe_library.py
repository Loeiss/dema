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


def learn(ask: str, wf: dict) -> None:
    """AUTO-APPRENTISSAGE : un build livré TOUT VERT devient une recette vérifiée,
    injectée dans le RAG des builds suivants. Le système s'améliore à chaque build
    réussi, sans intervention. Dédupliqué par intitulé."""
    import time as _t
    name = (ask or "").strip()[:120]
    try:
        if LEARNED.exists() and any(json.loads(l).get("name") == name
                                    for l in LEARNED.read_text().splitlines() if l):
            return
    except Exception:  # noqa: BLE001
        pass
    node_types = [n.get("type", "").split(".")[-1] for n in wf.get("nodes") or []]
    e = {"id": f"learned-{int(_t.time())}", "grade": "gold", "name": name,
         "views": 0, "node_types": node_types[:25],
         "text": " ".join([(ask or "")[:600]] + node_types),
         "skeleton": _skeleton(wf, max_nodes=30)}
    with open(LEARNED, "a") as f:
        f.write(json.dumps(e, ensure_ascii=False) + "\n")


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
    picked = [e for s, e in scored[:k] if s > 0]
    # lazy-load skeletons for raw picks (only the k winners, not the 9k corpus)
    for e in picked:
        if "skeleton" not in e:
            try:
                wf = json.load(open(TPL_DIR / f"{e['id']}.json"))["workflow"]
                e["skeleton"] = _skeleton(wf)
            except Exception:  # noqa: BLE001
                e["skeleton"] = {}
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
