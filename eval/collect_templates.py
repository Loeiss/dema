#!/usr/bin/env python3
"""Harvest the n8n public template marketplace — raw fuel for the data refinery.

Public API (the one the n8n site itself uses):
  GET api.n8n.io/api/templates/search?page=N&rows=50&sort=totalViews:desc
  GET api.n8n.io/api/templates/workflows/{id}   -> full workflow JSON

Top templates by views first (views = demand signal). Read-only, 1 req/s.
Output: data/templates/{id}.json  (meta + workflow), plus an index.

The refinery step (later, persistent-server sandbox): verify each template ->
keep only RUNS-CLEAN ones as the recipe library (RAG few-shot + SFT corpus).
"""

from __future__ import annotations

import json
import pathlib
import sys
import time
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

BASE = "https://api.n8n.io/api/templates"
HDRS = {"Accept": "application/json",
        "User-Agent": "n8n-verified-research/0.1 (read-only)"}
_CTX = verified_tls_context()
OUT = pathlib.Path(__file__).parent.parent / "data" / "templates"

N_TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 500


def get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HDRS)
    with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    index = []
    page, fetched = 1, 0
    while fetched < N_TARGET:
        try:
            d = get(f"{BASE}/search?page={page}&rows=50&sort=views:desc")
        except Exception as e:  # noqa: BLE001
            print(f"page {page}: {e} — stop pagination", flush=True)
            break
        items = d.get("workflows") or []
        if not items:
            break
        for it in items:
            if fetched >= N_TARGET:
                break
            if it.get("price"):  # free templates only (paid = no JSON + not ours)
                continue
            tid = it.get("id")
            f = OUT / f"{tid}.json"
            if f.exists():
                fetched += 1
                continue
            try:
                full = get(f"{BASE}/workflows/{tid}")
                wf = (full.get("workflow") or {}).get("workflow") or full.get("workflow")
                rec = {
                    "id": tid,
                    "name": it.get("name"),
                    "description": (it.get("description") or "")[:2000],
                    "views": it.get("totalViews"),
                    "nodes_count": len((wf or {}).get("nodes", [])),
                    "workflow": wf,
                }
                if rec["workflow"] and rec["nodes_count"] >= 2:
                    f.write_text(json.dumps(rec, ensure_ascii=False))
                    index.append({k: rec[k] for k in
                                  ("id", "name", "views", "nodes_count")})
                    fetched += 1
            except Exception as e:  # noqa: BLE001
                print(f"  tpl {tid}: {e}", flush=True)
            time.sleep(1.0)
        print(f"page {page}: cumul {fetched}", flush=True)
        page += 1

    json.dump(index, open(OUT / "_index.json", "w"), ensure_ascii=False, indent=0)
    print(f"\nRÉCOLTE: {fetched} templates -> {OUT}", flush=True)


if __name__ == "__main__":
    main()
