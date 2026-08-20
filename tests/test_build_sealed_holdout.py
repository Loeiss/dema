from __future__ import annotations

import json
import pathlib

import pytest

from eval.build_sealed_holdout import (
    SealedHoldoutError,
    build_and_write,
    build_rows,
    normalize_prompt,
)


def _market() -> list[dict]:
    rows = []
    for tier, prompt, tools in (
        ("simple", "Envoie une notification Slack", ["Slack"]),
        ("medium", "Analyse avec GPT puis envoie dans Slack", ["OpenAI", "Slack"]),
        (
            "hard",
            "Avec GPT, synchronise sans doublon cinq services, avec validation humaine",
            ["OpenAI", "Slack", "HubSpot", "Airtable", "Salesforce"],
        ),
    ):
        for index in range(3):
            rows.append({
                "id": f"{tier}-{index}",
                "prompt": f"{prompt} cas {index}",
                "tools": tools,
                "domain": "test",
            })
    return rows


def _write_jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_build_rows_is_deterministic_balanced_and_excludes_normalized_prompts() -> None:
    market = _market()
    excluded = [{"id": "old", "source_id": "simple-0", "prompt": "  autre prompt  "}]
    first, available = build_rows(market, [excluded], seed="sealed-test", per_tier=2)
    second, _ = build_rows(market, [excluded], seed="sealed-test", per_tier=2)

    assert first == second
    assert available == {"simple": 2, "medium": 3, "hard": 3}
    assert {row["benchmark_tier"] for row in first} == {"simple", "medium", "hard"}
    assert len(first) == 6
    assert all("simple-0" not in row["id"] for row in first)
    assert normalize_prompt(" A\n B ") == "a b"


def test_private_output_is_mode_0600_manifest_is_safe_and_overwrite_is_refused(tmp_path) -> None:
    market = tmp_path / "market.jsonl"
    excluded = tmp_path / "excluded.jsonl"
    private = tmp_path / "holdout.local.jsonl"
    public = tmp_path / "manifest.json"
    _write_jsonl(market, _market())
    _write_jsonl(excluded, [])

    manifest = build_and_write(
        market_path=market,
        excluded_paths=[excluded],
        private_output=private,
        public_output=public,
        seed="sealed-test",
        per_tier=2,
    )

    assert private.stat().st_mode & 0o777 == 0o600
    assert manifest["difficulty_counts"] == {"simple": 2, "medium": 2, "hard": 2}
    public_text = public.read_text(encoding="utf-8")
    public_data = json.loads(public_text)
    assert "cases" not in public_data
    assert "selected" not in public_data
    assert "Envoie une notification Slack" not in public_text
    assert "simple-0" not in public_text
    with pytest.raises(SealedHoldoutError, match="refus d'écraser"):
        build_and_write(
            market_path=market,
            excluded_paths=[excluded],
            private_output=private,
            public_output=tmp_path / "other.json",
            seed="sealed-test",
            per_tier=2,
        )
