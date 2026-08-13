"""Fail-closed scoring for a private, frozen Fluxo holdout.

The corpus and its per-case results are operational secrets and must remain
outside Git.  This module intentionally emits aggregates only: prompts, client
values and provider outputs never enter the report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import pathlib
import stat
import tempfile
import unicodedata
from collections import Counter, defaultdict
from typing import Any, Iterable

ALLOWED_DIFFICULTIES = frozenset({"simple", "medium", "hard"})
ALLOWED_PROVENANCE = frozenset({"internal_private", "external_blind"})
RESULT_REQUIRED = frozenset(
    {
        "case_id",
        "build_id",
        "artifact_present",
        "sandbox_complete",
        "execution_complete",
        "business_contract_passed",
        "safety_passed",
        "red_nodes",
        "unknowns",
        "client_resource_missing",
        "engine_error",
        "external_error",
        "severe_safety_defect",
        "cost_usd",
        "duration_seconds",
        "repetitions",
        "successful_repetitions",
    }
)


def wilson_lower_bound(successes: int, total: int, z: float = 1.96) -> float:
    """Return the conservative lower bound for a binomial success rate."""
    if total <= 0:
        return 0.0
    p = successes / total
    z2 = z * z
    centre = p + z2 / (2 * total)
    spread = z * math.sqrt((p * (1 - p) + z2 / (4 * total)) / total)
    return max(0.0, (centre - spread) / (1 + z2 / total))


def minimum_perfect_sample(target: float, z: float = 1.96) -> int:
    """Return the smallest all-success sample whose Wilson lower bound meets target."""
    if not 0.5 <= target < 1:
        raise ValueError("target doit être compris entre 0.5 et 1")
    total = 1
    while wilson_lower_bound(total, total, z) < target:
        total += 1
    return total


def corpus_commitment(cases: Iterable[dict[str, Any]]) -> str:
    """Commit to the sealed corpus without exposing prompts or client values."""
    canonical = json.dumps(
        list(cases), ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(canonical).hexdigest()}"


def normalized_prompt_fingerprint(prompt: str) -> str:
    """Fingerprint normalized text to catch exact dev/holdout reuse."""
    normalized = unicodedata.normalize("NFKC", str(prompt)).casefold()
    normalized = " ".join(normalized.split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def assert_no_development_prompt_reuse(
    cases: Iterable[dict[str, Any]], development_prompts: Iterable[str],
) -> None:
    """Fail closed when a sealed case is an exact normalized development prompt."""
    known = {
        normalized_prompt_fingerprint(prompt)
        for prompt in development_prompts if str(prompt).strip()
    }
    if any(normalized_prompt_fingerprint(case["prompt"]) in known for case in cases):
        raise ValueError("réutilisation exacte d'une demande de développement")


def load_development_prompts(paths: Iterable[pathlib.Path]) -> list[str]:
    """Load prompt/request fields from known development JSONL corpora."""
    prompts: list[str] = []
    for path in paths:
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"{path}: corpus de développement invalide")
        for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"{path}:{line_no}: objet JSON attendu")
            prompt = value.get("prompt", value.get("request"))
            if isinstance(prompt, str) and prompt.strip():
                prompts.append(prompt)
    return prompts


def _require_private_regular_file(path: pathlib.Path) -> None:
    """Reject symlinks and files readable by group or other users."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise ValueError(f"{path}: fichier régulier privé requis")
    if info.st_mode & 0o077:
        raise ValueError(f"{path}: permissions trop larges; utilisez chmod 600")


def _jsonl(path: pathlib.Path) -> list[dict[str, Any]]:
    _require_private_regular_file(path)
    rows: list[dict[str, Any]] = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        value = json.loads(line)
        if not isinstance(value, dict):
            raise ValueError(f"{path}:{line_no}: objet JSON attendu")
        rows.append(value)
    if not rows:
        raise ValueError(f"{path}: corpus vide")
    return rows


def load_cases(path: pathlib.Path) -> list[dict[str, Any]]:
    """Load and validate a sealed private holdout corpus."""
    rows = _jsonl(path)
    ids: set[str] = set()
    prompts: set[str] = set()
    for index, row in enumerate(rows, 1):
        required = {
            "case_id",
            "family",
            "difficulty",
            "prompt",
            "split",
            "provenance",
            "gold_contract",
        }
        missing = required - row.keys()
        if missing:
            raise ValueError(f"cas {index}: champs manquants: {sorted(missing)}")
        case_id = row["case_id"]
        prompt = row["prompt"]
        if not isinstance(case_id, str) or not case_id.strip() or case_id in ids:
            raise ValueError(f"cas {index}: case_id invalide ou dupliqué")
        if not isinstance(prompt, str) or not prompt.strip() or prompt in prompts:
            raise ValueError(f"cas {index}: prompt invalide ou dupliqué")
        if row["split"] != "hidden_holdout":
            raise ValueError(f"cas {index}: split hidden_holdout requis")
        if row["difficulty"] not in ALLOWED_DIFFICULTIES:
            raise ValueError(f"cas {index}: difficulté invalide")
        if row["provenance"] not in ALLOWED_PROVENANCE:
            raise ValueError(f"cas {index}: provenance invalide")
        if not isinstance(row["gold_contract"], dict) or not row["gold_contract"]:
            raise ValueError(f"cas {index}: contrat métier gold requis")
        ids.add(case_id)
        prompts.add(prompt)
    return rows


def load_results(path: pathlib.Path, case_ids: set[str]) -> list[dict[str, Any]]:
    """Load exactly one complete result for each sealed case."""
    rows = _jsonl(path)
    seen: set[str] = set()
    for index, row in enumerate(rows, 1):
        missing = RESULT_REQUIRED - row.keys()
        if missing:
            raise ValueError(f"résultat {index}: champs manquants: {sorted(missing)}")
        case_id = row["case_id"]
        if case_id not in case_ids or case_id in seen:
            raise ValueError(f"résultat {index}: case_id absent ou dupliqué")
        if not isinstance(row["build_id"], str) or not row["build_id"]:
            raise ValueError(f"résultat {index}: build_id réel requis")
        for field in RESULT_REQUIRED - {
            "case_id", "build_id", "red_nodes", "unknowns", "cost_usd",
            "duration_seconds", "repetitions", "successful_repetitions",
        }:
            if not isinstance(row[field], bool):
                raise ValueError(f"résultat {index}: {field} doit être booléen")
        if not isinstance(row["red_nodes"], int) or row["red_nodes"] < 0:
            raise ValueError(f"résultat {index}: red_nodes invalide")
        if not isinstance(row["unknowns"], int) or row["unknowns"] < 0:
            raise ValueError(f"résultat {index}: unknowns invalide")
        if not isinstance(row["repetitions"], int) or row["repetitions"] < 3:
            raise ValueError(f"résultat {index}: trois répétitions minimum requises")
        if (
            not isinstance(row["successful_repetitions"], int)
            or not 0 <= row["successful_repetitions"] <= row["repetitions"]
        ):
            raise ValueError(f"résultat {index}: successful_repetitions invalide")
        for field in ("cost_usd", "duration_seconds"):
            if not isinstance(row[field], (int, float)) or row[field] < 0:
                raise ValueError(f"résultat {index}: {field} invalide")
        seen.add(case_id)
    missing_cases = case_ids - seen
    if missing_cases:
        raise ValueError(f"résultats incomplets: {len(missing_cases)} cas absents")
    return rows


def is_client_ready(row: dict[str, Any]) -> bool:
    """Return true only for fully proved, safe, end-to-end executions."""
    return bool(
        row["artifact_present"]
        and row["sandbox_complete"]
        and row["execution_complete"]
        and row["business_contract_passed"]
        and row["safety_passed"]
        and row["red_nodes"] == 0
        and row["unknowns"] == 0
        and not row["client_resource_missing"]
        and not row["engine_error"]
        and not row["external_error"]
        and not row["severe_safety_defect"]
        and row["repetitions"] >= 3
        and row["successful_repetitions"] == row["repetitions"]
    )


def _bucket(cases: Iterable[dict[str, Any]], results: dict[str, dict[str, Any]]) -> dict[str, Any]:
    subset = list(cases)
    total = len(subset)
    ready = sum(is_client_ready(results[row["case_id"]]) for row in subset)
    return {
        "cases": total,
        "client_ready": ready,
        "rate": round(ready / total, 4) if total else 0.0,
        "wilson_lower_95": round(wilson_lower_bound(ready, total), 4),
    }


def score(
    cases: list[dict[str, Any]],
    results: list[dict[str, Any]],
    *,
    target: float = 0.97,
    sealed_commitment: str | None = None,
) -> dict[str, Any]:
    """Produce a prompt-free aggregate and a conservative marketing gate."""
    if not 0.5 <= target < 1:
        raise ValueError("target doit être compris entre 0.5 et 1")
    by_id = {row["case_id"]: row for row in results}
    overall = _bucket(cases, by_id)
    provenance = Counter(row["provenance"] for row in cases)
    severe = sum(bool(row["severe_safety_defect"]) for row in results)
    failures = Counter()
    for row in results:
        if is_client_ready(row):
            continue
        for key in (
            "client_resource_missing", "engine_error", "external_error", "severe_safety_defect"
        ):
            if row[key]:
                failures[key] += 1
        if row["unknowns"]:
            failures["unknown"] += 1
        if row["red_nodes"]:
            failures["red_node"] += 1
        if not row["execution_complete"]:
            failures["execution_incomplete"] += 1

    groups: dict[str, dict[str, list[dict[str, Any]]]] = {
        "by_family": defaultdict(list),
        "by_difficulty": defaultdict(list),
    }
    for case in cases:
        groups["by_family"][case["family"]].append(case)
        groups["by_difficulty"][case["difficulty"]].append(case)

    external_blind = provenance == Counter({"external_blind": len(cases)})
    minimum_cases = minimum_perfect_sample(target)
    commitment = corpus_commitment(cases)
    seal_verified = bool(sealed_commitment and sealed_commitment == commitment)
    marketing_eligible = bool(
        external_blind
        and seal_verified
        and len(cases) >= minimum_cases
        and severe == 0
        and overall["rate"] >= target
        and overall["wilson_lower_95"] >= target
    )
    return {
        "schema_version": 1,
        "target": target,
        "overall": overall,
        "by_family": {
            key: _bucket(value, by_id)
            for key, value in sorted(groups["by_family"].items())
        },
        "by_difficulty": {
            key: _bucket(value, by_id)
            for key, value in sorted(groups["by_difficulty"].items())
        },
        "failure_classes": dict(sorted(failures.items())),
        "total_cost_usd": round(sum(float(row["cost_usd"]) for row in results), 4),
        "total_duration_seconds": round(
            sum(float(row["duration_seconds"]) for row in results), 3
        ),
        "provenance_counts": dict(sorted(provenance.items())),
        "corpus_commitment": commitment,
        "seal_verified": seal_verified,
        "external_blind": external_blind,
        "minimum_cases_for_marketing_gate": minimum_cases,
        "marketing_eligible": marketing_eligible,
        "claim": f"{target:.0%}" if marketing_eligible else "not_proven",
    }


def write_private_report(path: pathlib.Path, report: dict[str, Any]) -> None:
    """Atomically persist an aggregate report with mode 0600."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, raw_tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    tmp = pathlib.Path(raw_tmp)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        path.chmod(0o600)
    finally:
        if tmp.exists():
            tmp.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=pathlib.Path, required=True)
    parser.add_argument("--results", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--target", type=float, default=0.97)
    parser.add_argument(
        "--sealed-commitment",
        help="Empreinte sha256 enregistrée avant toute exécution du holdout",
    )
    parser.add_argument(
        "--development-corpus", action="append", type=pathlib.Path, default=[],
        help="JSONL dev à exclure du holdout (répétable)",
    )
    args = parser.parse_args()
    cases = load_cases(args.cases)
    assert_no_development_prompt_reuse(
        cases, load_development_prompts(args.development_corpus),
    )
    results = load_results(args.results, {row["case_id"] for row in cases})
    report = score(
        cases, results, target=args.target,
        sealed_commitment=args.sealed_commitment,
    )
    write_private_report(args.report, report)
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 0 if report["marketing_eligible"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
