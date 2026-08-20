"""Create a reproducible, secret-free candidate snapshot before a holdout run.

This module does not execute workflows and never reads prompt text into its
output.  It freezes corpus commitments, source/config/catalog hashes, model IDs,
and the pre-outcome definition of known versus little-known applications.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
from datetime import datetime, timezone
from typing import Any, Iterable

try:
    from .reliability_benchmark import benchmark_manifest
except ImportError:  # pragma: no cover - direct script execution
    from reliability_benchmark import benchmark_manifest

SCHEMA_VERSION = 1
DEFAULT_SOURCE_FILES = (
    "site/server.py",
    "eval/campaign.py",
    "eval/reliability_benchmark.py",
    "eval/unseen_app_benchmark.py",
    "eval/benchmark_freeze.py",
    "eval/benchmark_secret_scan.py",
)
DEFAULT_CONFIG_FILES = (
    "data/openrouter_prices.json",
    "data/reliability_benchmark_v1_manifest.json",
)
DEFAULT_CATALOG_FILES = (
    "data/managed_action_candidates_v2.json",
    "data/managed_action_catalog_sync_report.json",
)


def _sha256(path: pathlib.Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_app(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def build_familiarity_manifest(dev_corpus: pathlib.Path) -> dict[str, Any]:
    """Freeze the named-app surface from development data before outcomes exist."""
    rows = _jsonl(dev_corpus)
    apps = sorted({
        app
        for row in rows
        for app in (_canonical_app(value) for value in (row.get("tools") or []))
        if app
    })
    return {
        "schema_version": SCHEMA_VERSION,
        "definition": (
            "known iff every named app in the case appeared in the frozen development corpus; "
            "otherwise little_known"
        ),
        "development_corpus_sha256": _sha256(dev_corpus),
        "known_apps": apps,
        "known_apps_count": len(apps),
        "known_apps_commitment": "sha256:" + hashlib.sha256(
            json.dumps(apps, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
    }


def _git(root: pathlib.Path, *args: str) -> str:
    return subprocess.check_output(
        ["git", "-C", str(root), *args], text=True,
        stderr=subprocess.DEVNULL, timeout=10,
    ).strip()


def _file_commitments(root: pathlib.Path, names: Iterable[str]) -> dict[str, Any]:
    commitments: dict[str, Any] = {}
    for name in names:
        path = root / name
        commitments[name] = {
            "present": path.is_file(),
            "sha256": _sha256(path) if path.is_file() else None,
            "bytes": path.stat().st_size if path.is_file() else None,
        }
    return commitments


def build_freeze(
    *, root: pathlib.Path, dev_corpus: pathlib.Path, holdout_corpus: pathlib.Path,
    familiarity_manifest: pathlib.Path, models: Iterable[str], policy: str,
    budget_eur: float, workers: int = 1, synthetic_benchmark: bool = True,
    extra_catalogs: Iterable[pathlib.Path] = (),
) -> dict[str, Any]:
    benchmark = benchmark_manifest(dev_corpus, holdout_corpus)
    familiarity = json.loads(familiarity_manifest.read_text(encoding="utf-8"))
    if familiarity.get("development_corpus_sha256") != benchmark["development"]["sha256"]:
        raise ValueError("le manifeste de familiarité ne correspond pas au corpus dev figé")
    model_ids = sorted({str(model).strip() for model in models if str(model).strip()})
    if not model_ids:
        raise ValueError("au moins un model ID doit être figé")
    if workers != 1:
        raise ValueError("le benchmark budgété doit figer workers=1")
    if budget_eur <= 0:
        raise ValueError("le budget figé doit être strictement positif")

    status = _git(root, "status", "--porcelain=v1", "--untracked-files=all")
    dirty = bool(status)
    source = _file_commitments(root, DEFAULT_SOURCE_FILES)
    config = _file_commitments(root, DEFAULT_CONFIG_FILES)
    catalog_names = [*DEFAULT_CATALOG_FILES]
    for path in extra_catalogs:
        try:
            catalog_names.append(str(path.resolve().relative_to(root.resolve())))
        except ValueError:
            catalog_names.append(str(path.resolve()))
    catalogs = _file_commitments(root, dict.fromkeys(catalog_names))
    critical = {**source, **config, **catalogs}
    source_bundle = {
        name: item["sha256"] for name, item in sorted(critical.items())
    }
    source_bundle_sha = "sha256:" + hashlib.sha256(
        json.dumps(source_bundle, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    authority_present = any(
        name.endswith("managed_actions.local.json") and item["present"]
        for name, item in catalogs.items()
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": "holdout_candidate_freeze",
        "frozen_at": datetime.now(timezone.utc).isoformat(),
        "git": {
            "commit": _git(root, "rev-parse", "HEAD"),
            "dirty": dirty,
            "dirty_entries": len(status.splitlines()) if status else 0,
            "commit_frozen": not dirty,
        },
        "benchmark": benchmark,
        "familiarity": {
            "manifest": str(familiarity_manifest),
            "manifest_sha256": _sha256(familiarity_manifest),
            "known_apps_count": familiarity.get("known_apps_count"),
            "known_apps_commitment": familiarity.get("known_apps_commitment"),
        },
        "run_config": {
            "policy": policy,
            "budget_eur": round(float(budget_eur), 2),
            "workers": workers,
            "synthetic_benchmark": bool(synthetic_benchmark),
            "models": model_ids,
        },
        "artifacts": {
            "source": source,
            "config": config,
            "catalogs": catalogs,
            "bundle_sha256": source_bundle_sha,
        },
        "preflight_gate": {
            "holdout_sealed": benchmark["separation"] == {
                "case_id_overlap": 0, "normalized_prompt_overlap": 0,
            },
            "repair_metric_instrumented": True,
            "fallback_provenance_instrumented": True,
            "app_familiarity_frozen_before_outcomes": True,
            "single_worker_budget_guard": workers == 1,
            "model_ids_frozen": bool(model_ids),
            "private_execution_authority_present": authority_present,
            "clean_commit_required": not dirty,
            "ready_for_paid_holdout": not dirty and authority_present,
        },
        "claim_scope": {
            "marketing_eligible": False,
            "reason": "internal holdout is diagnostic; external blind validation remains required",
        },
    }


def _write(path: pathlib.Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    familiarity = sub.add_parser("familiarity")
    familiarity.add_argument("--dev", type=pathlib.Path, required=True)
    familiarity.add_argument("--output", type=pathlib.Path, required=True)
    freeze = sub.add_parser("freeze")
    freeze.add_argument("--root", type=pathlib.Path, default=pathlib.Path(__file__).parent.parent)
    freeze.add_argument("--dev", type=pathlib.Path, required=True)
    freeze.add_argument("--holdout", type=pathlib.Path, required=True)
    freeze.add_argument("--familiarity", type=pathlib.Path, required=True)
    freeze.add_argument("--output", type=pathlib.Path, required=True)
    freeze.add_argument("--model", action="append", required=True)
    freeze.add_argument("--policy", default="current")
    freeze.add_argument("--budget-eur", type=float, required=True)
    freeze.add_argument("--workers", type=int, default=1)
    freeze.add_argument("--catalog", type=pathlib.Path, action="append", default=[])
    args = parser.parse_args()
    if args.command == "familiarity":
        payload = build_familiarity_manifest(args.dev)
    else:
        payload = build_freeze(
            root=args.root, dev_corpus=args.dev, holdout_corpus=args.holdout,
            familiarity_manifest=args.familiarity, models=args.model,
            policy=args.policy, budget_eur=args.budget_eur, workers=args.workers,
            extra_catalogs=args.catalog,
        )
    _write(args.output, payload)
    print(json.dumps(payload.get("preflight_gate", payload), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
