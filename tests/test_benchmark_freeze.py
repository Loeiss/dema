from __future__ import annotations

import json
import pathlib
import subprocess

import pytest

from eval.benchmark_freeze import build_familiarity_manifest, build_freeze


def _write_jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def test_familiarity_is_frozen_from_dev_apps_without_prompts(tmp_path) -> None:
    dev = tmp_path / "dev.jsonl"
    _write_jsonl(dev, [
        {"id": "d1", "prompt": "private one", "tools": ["Slack", "Gmail"]},
        {"id": "d2", "prompt": "private two", "tools": ["slack", "Notion"]},
    ])
    manifest = build_familiarity_manifest(dev)
    assert manifest["known_apps"] == ["gmail", "notion", "slack"]
    assert manifest["known_apps_count"] == 3
    assert "private" not in json.dumps(manifest)


def test_freeze_rejects_familiarity_from_another_dev_corpus(tmp_path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "-C", str(root), "config", "user.name", "Test"], check=True)
    (root / "seed").write_text("x")
    subprocess.run(["git", "-C", str(root), "add", "seed"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "-qm", "seed"], check=True)
    dev = root / "dev.jsonl"
    holdout = root / "holdout.jsonl"
    _write_jsonl(dev, [{"id": "d", "prompt": "dev", "tools": ["Slack"]}])
    _write_jsonl(holdout, [{"id": "h", "prompt": "hold", "tools": ["Notion"]}])
    familiarity = root / "familiarity.json"
    payload = build_familiarity_manifest(dev)
    payload["development_corpus_sha256"] = "sha256:wrong"
    familiarity.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="corpus dev"):
        build_freeze(
            root=root, dev_corpus=dev, holdout_corpus=holdout,
            familiarity_manifest=familiarity, models=["model-a"], policy="current",
            budget_eur=5.0,
        )
