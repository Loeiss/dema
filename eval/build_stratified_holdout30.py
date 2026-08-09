"""Build a frozen 10/10/10 holdout corpus disjoint from ``stratified_dev30``.

The selection is intentionally explicit.  A changing difficulty heuristic must
not silently reshuffle a holdout after the engine has seen it.
"""
from __future__ import annotations

import json
import pathlib
import sys
from collections import Counter

HERE = pathlib.Path(__file__).parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from model_routing import assess_workflow_difficulty


OUT = HERE / "stratified_holdout30.jsonl"

MARKET_IDS = {
    "simple": ["p04", "p07", "p09", "p14", "p15", "p19", "p22", "p24", "p26", "b02"],
    "medium": ["p12", "p17", "p29", "p30", "p34", "p39", "p41", "p47", "p49", "b01"],
    "hard": ["p51", "p53", "p55", "p68", "p69", "p71", "p72", "p73", "p77", "b32"],
}
LABEL = {"simple": "simple", "medium": "moyen", "hard": "complexe"}


def _rows(path: pathlib.Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def build() -> list[dict]:
    """Select the frozen holdout and prove it cannot overlap the dev corpus."""
    market = {row["id"]: row for row in _rows(HERE / "corpus_market.jsonl")}
    dev = _rows(HERE / "stratified_dev30.jsonl")
    dev_source_ids = {str(row.get("source_id") or "") for row in dev}
    dev_prompts = {str(row["prompt"]) for row in dev}
    selected: list[tuple[str, dict]] = []
    for tier, ids in MARKET_IDS.items():
        for source_id in ids:
            if source_id in dev_source_ids:
                raise AssertionError(f"holdout source leak: {source_id}")
            selected.append((tier, market[source_id]))

    output: list[dict] = []
    for index, (tier, original) in enumerate(selected, start=1):
        prompt = str(original["prompt"])
        if prompt in dev_prompts:
            raise AssertionError(f"holdout prompt leak: {original['id']}")
        assessed = assess_workflow_difficulty(
            prompt, checklist={"services_nommes": original.get("tools") or []},
        )
        assert assessed["tier"] == tier, (
            original["id"], tier, assessed["tier"], assessed["score"],
        )
        row = dict(original)
        row.update({
            "id": f"holdout30_{tier[0]}{index:02d}_{original['id']}",
            "source_id": original["id"],
            "split": "holdout",
            "complexity": LABEL[tier],
            "benchmark_tier": tier,
            "classifier_score": assessed["score"],
            "classifier_reasons": assessed["reasons"],
        })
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
    print(f"{OUT}: {len(rows)} holdouts écrits (10 simples, 10 moyens, 10 difficiles)")
