#!/usr/bin/env python3
"""Curate prompts_raw.json into the final eval set (prompts.json).

Fetches the first-post body of the top asks so each eval prompt is the user's
REAL request (title + body), not just a headline. Read-only, 1 req/s.
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.request

try:
    from .tls_context import verified_tls_context
except ImportError:  # direct script execution
    from tls_context import verified_tls_context

BASE = "https://community.n8n.io"
HDRS = {"Accept": "application/json", "User-Agent": "n8n-eval-research/0.1 (read-only)"}
_CTX = verified_tls_context()

META = re.compile(r"(welcome to|new category|chathub option|noticed that)", re.I)
N_TARGET = 55


def get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HDRS)
    with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def strip_html(s: str) -> str:
    s = re.sub(r"<img[^>]*>", "[image]", s)
    s = re.sub(r"<[^>]+>", " ", s)
    s = html.unescape(s)
    return re.sub(r"\s+", " ", s).strip()


def main() -> None:
    raw = json.load(open("prompts_raw.json"))
    picked = [r for r in raw if not META.search(r["title"])][: N_TARGET + 10]

    out = []
    for i, r in enumerate(picked):
        if len(out) >= N_TARGET:
            break
        tid = r["url"].rstrip("/").split("/")[-1]
        try:
            d = get(f"{BASE}/t/{tid}.json")
            first = d["post_stream"]["posts"][0]
            body = strip_html(first.get("cooked", ""))[:900]
        except Exception as e:  # noqa: BLE001
            print(f"  skip {tid}: {e}")
            continue
        if len(body) < 60:
            continue  # too thin to be a usable ask
        out.append({
            "id": f"p{len(out)+1:03d}",
            "title": r["title"],
            "prompt": f"{r['title']}\n\n{body}",
            "source_url": r["url"],
            "views": r["views"],
            "category": r["category"],
        })
        time.sleep(1.0)
        if (i + 1) % 10 == 0:
            print(f"  {i+1} fetched, {len(out)} kept")

    json.dump(out, open("prompts.json", "w"), indent=1, ensure_ascii=False)
    print(f"\nEVAL SET: {len(out)} prompts -> prompts.json")
    for p in out[:10]:
        print(f"  {p['id']} [{p['views']:>5}v] {p['title'][:80]}")


if __name__ == "__main__":
    main()
