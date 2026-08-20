"""Build a private, deterministic holdout without exposing its cases.

The public manifest proves the corpus size, split and integrity.  Prompts,
source identifiers and selected applications remain in the mode-0600 local
file and must never be committed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import secrets
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

try:
    from .model_routing import assess_workflow_difficulty
except ImportError:  # Exécution directe: python eval/build_sealed_holdout.py
    from model_routing import assess_workflow_difficulty


HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
DEFAULT_PRIVATE_OUTPUT = ROOT / "data/reliability_internal_holdout_v2.local.jsonl"
DEFAULT_PUBLIC_MANIFEST = ROOT / "data/reliability_internal_holdout_v2_manifest.json"
DEFAULT_SEED = "internal-holdout-v2-20260820"
TIERS = ("simple", "medium", "hard")
LABELS = {"simple": "simple", "medium": "moyen", "hard": "complexe"}


class SealedHoldoutError(RuntimeError):
    """Raised when a sealed holdout cannot be built safely."""


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _canonical_json(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")


def normalize_prompt(value: object) -> str:
    """Normalize prompt text solely for contamination detection."""
    return re.sub(r"\s+", " ", str(value or "")).strip().casefold()


def read_jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict):
            raise SealedHoldoutError(f"ligne JSONL invalide: {path.name}:{number}")
        rows.append(row)
    return rows


def _file_digest(path: pathlib.Path) -> str:
    return f"sha256:{_sha256(path.read_bytes())}"


def _rank(seed: str, tier: str, source_id: str, fingerprint: str) -> str:
    return _sha256(f"{seed}\0{tier}\0{source_id}\0{fingerprint}".encode("utf-8"))


def _private_case_id(seed: str, tier: str, source_id: str, fingerprint: str, index: int) -> str:
    opaque = _sha256(f"case\0{seed}\0{source_id}\0{fingerprint}".encode("utf-8"))[:12]
    return f"sealed_v2_{tier[0]}{index:02d}_{opaque}"


def build_rows(
    market: Iterable[Mapping[str, Any]],
    excluded_corpora: Iterable[Iterable[Mapping[str, Any]]],
    *,
    seed: str,
    per_tier: int = 10,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Select a balanced holdout disjoint by source ID and normalized prompt."""
    excluded_ids: set[str] = set()
    excluded_prompts: set[str] = set()
    for corpus in excluded_corpora:
        for row in corpus:
            source_id = str(row.get("source_id") or row.get("id") or "").strip()
            prompt = normalize_prompt(row.get("prompt"))
            if source_id:
                excluded_ids.add(source_id)
            if prompt:
                excluded_prompts.add(prompt)

    eligible: dict[str, list[tuple[str, str, dict[str, Any], dict[str, Any]]]] = {
        tier: [] for tier in TIERS
    }
    seen_prompts: set[str] = set()
    for original in market:
        row = dict(original)
        source_id = str(row.get("id") or "").strip()
        prompt = normalize_prompt(row.get("prompt"))
        if not source_id or not prompt:
            raise SealedHoldoutError("le corpus marché contient un cas sans id ou prompt")
        if source_id in excluded_ids or prompt in excluded_prompts:
            continue
        if prompt in seen_prompts:
            continue
        seen_prompts.add(prompt)
        assessment = assess_workflow_difficulty(
            str(row["prompt"]), checklist={"services_nommes": row.get("tools") or []},
        )
        tier = assessment["tier"]
        fingerprint = _sha256(prompt.encode("utf-8"))
        eligible[tier].append((
            _rank(seed, tier, source_id, fingerprint), fingerprint, row, assessment,
        ))

    available = {tier: len(eligible[tier]) for tier in TIERS}
    shortages = {tier: count for tier, count in available.items() if count < per_tier}
    if shortages:
        raise SealedHoldoutError(f"candidats insuffisants par difficulté: {shortages}")

    output: list[dict[str, Any]] = []
    for tier in TIERS:
        chosen = sorted(eligible[tier], key=lambda item: item[0])[:per_tier]
        for index, (_, fingerprint, original, assessment) in enumerate(chosen, start=1):
            source_id = str(original["id"])
            row = dict(original)
            row.update({
                "id": _private_case_id(seed, tier, source_id, fingerprint, index),
                "source_id": source_id,
                "split": "sealed_holdout_v2",
                "complexity": LABELS[tier],
                "benchmark_tier": tier,
                "classifier_score": assessment["score"],
                "classifier_reasons": assessment["reasons"],
                "prompt_fingerprint": f"sha256:{fingerprint}",
            })
            output.append(row)

    prompts = [normalize_prompt(row.get("prompt")) for row in output]
    if len(output) != per_tier * len(TIERS) or len(set(prompts)) != len(prompts):
        raise SealedHoldoutError("sélection finale invalide ou dupliquée")
    if set(prompts) & excluded_prompts:
        raise SealedHoldoutError("contamination par prompt détectée")
    if {str(row["source_id"]) for row in output} & excluded_ids:
        raise SealedHoldoutError("contamination par source détectée")
    return output, available


def private_payload(rows: Iterable[Mapping[str, Any]]) -> bytes:
    return b"".join(_canonical_json(dict(row)) + b"\n" for row in rows)


def public_manifest(
    rows: list[dict[str, Any]],
    private_bytes: bytes,
    *,
    seed: str,
    market_path: pathlib.Path,
    excluded_paths: list[pathlib.Path],
    available: Mapping[str, int],
) -> dict[str, Any]:
    counts = Counter(str(row["benchmark_tier"]) for row in rows)
    commitments = sorted(str(row["prompt_fingerprint"]) for row in rows)
    return {
        "schema_version": 1,
        "name": "reliability_internal_holdout_v2",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "case_count": len(rows),
        "difficulty_counts": {tier: counts[tier] for tier in TIERS},
        "eligible_counts_after_exclusion": {tier: int(available[tier]) for tier in TIERS},
        "seed_commitment": f"sha256:{_sha256(seed.encode('utf-8'))}",
        "selection_commitment": f"sha256:{_sha256(_canonical_json(commitments))}",
        "private_corpus_sha256": f"sha256:{_sha256(private_bytes)}",
        "source_corpus_sha256": _file_digest(market_path),
        "excluded_corpus_sha256": [_file_digest(path) for path in excluded_paths],
        "overlap": {"source_ids": 0, "normalized_prompts": 0},
        "contents_public": False,
    }


def _write_new(path: pathlib.Path, payload: bytes, mode: int) -> None:
    if path.exists() or path.is_symlink():
        raise SealedHoldoutError(f"refus d'écraser un artefact existant: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    descriptor = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(mode)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


def build_and_write(
    *,
    market_path: pathlib.Path,
    excluded_paths: list[pathlib.Path],
    private_output: pathlib.Path,
    public_output: pathlib.Path,
    seed: str,
    per_tier: int = 10,
) -> dict[str, Any]:
    rows, available = build_rows(
        read_jsonl(market_path),
        [read_jsonl(path) for path in excluded_paths],
        seed=seed,
        per_tier=per_tier,
    )
    private_bytes = private_payload(rows)
    manifest = public_manifest(
        rows, private_bytes, seed=seed, market_path=market_path,
        excluded_paths=excluded_paths, available=available,
    )
    _write_new(private_output, private_bytes, 0o600)
    try:
        _write_new(
            public_output,
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True).encode("utf-8") + b"\n",
            0o644,
        )
    except Exception:
        private_output.unlink(missing_ok=True)
        raise
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", type=pathlib.Path, default=HERE / "corpus_market.jsonl")
    parser.add_argument(
        "--exclude", type=pathlib.Path, action="append",
        default=[HERE / "stratified_dev30.jsonl", HERE / "stratified_holdout30.jsonl"],
    )
    parser.add_argument("--private-output", type=pathlib.Path, default=DEFAULT_PRIVATE_OUTPUT)
    parser.add_argument("--public-output", type=pathlib.Path, default=DEFAULT_PUBLIC_MANIFEST)
    parser.add_argument("--seed", default=DEFAULT_SEED)
    parser.add_argument("--per-tier", type=int, default=10)
    args = parser.parse_args()
    manifest = build_and_write(
        market_path=args.market,
        excluded_paths=args.exclude,
        private_output=args.private_output,
        public_output=args.public_output,
        seed=args.seed,
        per_tier=args.per_tier,
    )
    print(json.dumps({
        "case_count": manifest["case_count"],
        "difficulty_counts": manifest["difficulty_counts"],
        "selection_commitment": manifest["selection_commitment"],
        "private_corpus_sha256": manifest["private_corpus_sha256"],
        "overlap": manifest["overlap"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
