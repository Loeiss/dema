#!/usr/bin/env python3
"""Collect REAL automation asks from the n8n community forum (public Discourse API).

Primary source: category 36 "help-me-build-my-workflow" — literal build requests.
Secondary: category 12 "questions" filtered on how-to phrasing.

Read-only, polite (1 req/s, a few pages). Output: eval/prompts_raw.json
(one record per topic: title, excerpt, url, category, views/replies as demand signals).
"""

from __future__ import annotations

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

HOWTO = re.compile(
    r"\b(how (to|do|can)|help.*(build|creat|automat)|is it possible|"
    r"automate|workflow (for|to|that)|need (a|help)|want to (send|sync|create|automate))\b",
    re.I,
)
NOISE = re.compile(
    r"\b(error|bug|crash|not working|fail(s|ed|ing)?|issue|problem with|"
    r"self.?host|install|docker|update|upgrade|license|pricing|billing)\b",
    re.I,
)


def get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HDRS)
    with urllib.request.urlopen(req, timeout=30, context=_CTX) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def harvest(cat_slug: str, cat_id: int, pages: int, want_howto: bool) -> list[dict]:
    out = []
    for page in range(pages):
        try:
            d = get(f"{BASE}/c/{cat_slug}/{cat_id}.json?page={page}")
        except Exception as e:  # noqa: BLE001 - network best-effort
            print(f"  page {page}: {e}")
            break
        topics = d.get("topic_list", {}).get("topics", [])
        if not topics:
            break
        for t in topics:
            title = t.get("title", "")
            if want_howto and not HOWTO.search(title):
                continue
            if NOISE.search(title):
                continue  # support/debug noise, not an automation ask
            out.append({
                "title": title,
                "url": f"{BASE}/t/{t.get('slug')}/{t.get('id')}",
                "category": cat_slug,
                "views": t.get("views", 0),
                "replies": t.get("posts_count", 0),
                "created": (t.get("created_at") or "")[:10],
            })
        time.sleep(1.0)
        print(f"  {cat_slug} page {page}: cum {len(out)}")
    return out


def main() -> None:
    rows: list[dict] = []
    print("help-me-build-my-workflow (pure build asks):")
    rows += harvest("help-me-build-my-workflow", 36, pages=6, want_howto=False)
    print("questions (how-to filtered):")
    rows += harvest("questions", 12, pages=6, want_howto=True)

    # dedupe by title
    seen, uniq = set(), []
    for r in rows:
        k = r["title"].lower().strip()
        if k not in seen:
            seen.add(k)
            uniq.append(r)
    uniq.sort(key=lambda r: -r["views"])

    with open("prompts_raw.json", "w") as f:
        json.dump(uniq, f, indent=1, ensure_ascii=False)
    print(f"\nsaved {len(uniq)} unique asks -> prompts_raw.json")
    print("\ntop 15 by views:")
    for r in uniq[:15]:
        print(f"  [{r['views']:>6} vues] {r['title'][:90]}")


if __name__ == "__main__":
    main()
