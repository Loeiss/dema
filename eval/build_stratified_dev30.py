"""Build the reproducible 10/10/10 adaptive-routing development benchmark."""
from __future__ import annotations

import json
import pathlib
from collections import Counter

from model_routing import assess_workflow_difficulty


HERE = pathlib.Path(__file__).parent
OUT = HERE / "stratified_dev30.jsonl"

MARKET_IDS = {
    "simple": ["p01", "p03", "p05", "p06", "p08", "p10", "p13", "p16", "b04", "b07"],
    "medium": ["p02", "p11", "p18", "p25", "p38", "p46", "p48", "p56", "b16", "b23"],
    "hard": ["p40", "p42", "p50", "p54", "p62", "p67", "p70"],
}
FAMILY_IDS = ["doc_dev_01_adaptive", "rev_dev_01_adaptive", "eco_dev_01_adaptive"]
LABEL = {"simple": "simple", "medium": "moyen", "hard": "complexe"}


def _rows(path: pathlib.Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def build() -> list[dict]:
    """Select diverse dev cases and prove their tier with the production classifier."""
    market = {row["id"]: row for row in _rows(HERE / "corpus_market.jsonl")}
    families = {row["id"]: row for row in _rows(HERE / "family_smoke_dev.jsonl")}
    holdout_prompts = {
        row["prompt"] for row in _rows(HERE / "family_benchmark.jsonl")
        if row.get("split") == "holdout"
    }
    selected: list[tuple[str, dict]] = []
    for tier, ids in MARKET_IDS.items():
        selected.extend((tier, market[row_id]) for row_id in ids)
    selected.extend(("hard", families[row_id]) for row_id in FAMILY_IDS)

    output = []
    for index, (expected_tier, original) in enumerate(selected, start=1):
        prompt = original["prompt"]
        assert prompt not in holdout_prompts, f"holdout leak: {original['id']}"
        assessed = assess_workflow_difficulty(
            prompt,
            checklist={"services_nommes": original.get("tools") or []},
        )
        assert assessed["tier"] == expected_tier, (
            original["id"], expected_tier, assessed["tier"], assessed["score"]
        )
        row = dict(original)
        row.update({
            "id": f"dev30_{expected_tier[0]}{index:02d}_{original['id']}",
            "source_id": original["id"],
            "split": "dev",
            "complexity": LABEL[expected_tier],
            "benchmark_tier": expected_tier,
            "classifier_score": assessed["score"],
            "classifier_reasons": assessed["reasons"],
        })
        row.setdefault("domain", original.get("family") or "general")
        output.append(row)

    counts = Counter(row["benchmark_tier"] for row in output)
    assert counts == {"simple": 10, "medium": 10, "hard": 10}
    assert len({row["prompt"] for row in output}) == 30
    return output


if __name__ == "__main__":
    rows = build()
    OUT.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    print(f"{OUT}: {len(rows)} cas écrits (10 simples, 10 moyens, 10 difficiles)")
