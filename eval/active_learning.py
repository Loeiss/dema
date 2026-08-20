"""Budgeted active-learning selection for Fluxo reliability failures.

Frontier calls are valuable only when they target uncertainty or repeated failure
clusters and their outputs pass independent validation.  This module prioritizes
cases, removes semantic near-duplicates, enforces a hard *selection* budget, and
records validation provenance without treating a teacher's own confidence as a
label.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import random
import re
import unicodedata
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

SCHEMA_VERSION = 1
SEVERITY = {
    "SECURITY_BLOCK": 1.0,
    "EXECUTION": 0.9,
    "REPAIR_FAILED": 0.9,
    "PLANNING_ERROR": 0.82,
    "WRONG_ACTION": 0.82,
    "WRONG_PARAMETERS": 0.78,
    "SCHEMA": 0.72,
    "CODE_GENERATION": 0.72,
    "AUTH": 0.68,
    "API_BEHAVIOR": 0.62,
    "TIMEOUT": 0.58,
    "CAPABILITY_DISCOVERY": 0.55,
    "INSUFFICIENT_CONTEXT": 0.45,
    "USER_INPUT": 0.12,
    "UNKNOWN": 0.75,
}


class ActiveLearningError(ValueError):
    pass


def _tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", str(text or "").casefold())
    normalized = "".join(ch for ch in normalized if not unicodedata.combining(ch))
    return re.findall(r"[a-z0-9]{2,}", normalized)


def semantic_fingerprint(text: str) -> str:
    """Return a non-reversible 64-bit SimHash for semantic-ish deduplication."""
    tokens = _tokens(text)
    if not tokens:
        return "0" * 16
    features = tokens + [f"{a}_{b}" for a, b in zip(tokens, tokens[1:])]
    vector = [0] * 64
    for feature in features:
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        bits = int.from_bytes(digest, "big")
        for index in range(64):
            vector[index] += 1 if bits & (1 << index) else -1
    value = sum((1 << index) for index, score in enumerate(vector) if score >= 0)
    return f"{value:016x}"


def hamming_distance(left: str, right: str) -> int:
    try:
        return (int(left, 16) ^ int(right, 16)).bit_count()
    except ValueError as exc:
        raise ActiveLearningError("fingerprint invalide") from exc


def _cluster(row: Mapping[str, Any]) -> str:
    failure = str(row.get("failure_class") or "UNKNOWN")
    difficulty = str(row.get("difficulty") or "unknown")
    apps = row.get("apps") or row.get("tools") or []
    if isinstance(apps, str):
        apps = [apps]
    app_bucket = "multi" if isinstance(apps, (list, tuple)) and len(apps) >= 3 else \
        str((apps or ["none"])[0]).casefold().replace(" ", "_")
    return f"{failure}|{difficulty}|{app_bucket}"[:220]


def _uncertainty(row: Mapping[str, Any]) -> float:
    value = row.get("p_client_ready")
    try:
        p = float(value)
    except (TypeError, ValueError):
        # A true engine failure with no calibrated verifier is still useful, but
        # does not pretend to have maximal probabilistic uncertainty.
        return 0.65 if row.get("terminal_outcome") == "engine_failure" else 0.4
    p = min(1.0, max(0.0, p))
    return 1.0 - abs(p - 0.5) * 2.0


def _failure_cost(row: Mapping[str, Any]) -> float:
    failure = str(row.get("failure_class") or "UNKNOWN")
    severity = SEVERITY.get(failure, SEVERITY["UNKNOWN"])
    try:
        explicit = float(row.get("failure_cost_weight") or 0.0)
    except (TypeError, ValueError):
        explicit = 0.0
    return min(1.0, max(severity, explicit))


def _estimated_teacher_cost(row: Mapping[str, Any], default: float) -> float:
    try:
        value = float(row.get("estimated_teacher_cost_eur") or default)
    except (TypeError, ValueError):
        value = default
    if not 0 < value <= 100:
        raise ActiveLearningError("coût teacher estimé invalide")
    return value


@dataclass(frozen=True)
class Candidate:
    case_id: str
    cluster: str
    fingerprint: str
    score: float
    uncertainty: float
    frequency: float
    failure_cost: float
    novelty: float
    estimated_teacher_cost_eur: float
    source_ref: str

    @property
    def value_per_euro(self) -> float:
        return self.score / self.estimated_teacher_cost_eur

    def as_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "cluster": self.cluster,
            "semantic_fingerprint": self.fingerprint,
            "score": round(self.score, 6),
            "uncertainty": round(self.uncertainty, 6),
            "frequency": round(self.frequency, 6),
            "failure_cost": round(self.failure_cost, 6),
            "novelty": round(self.novelty, 6),
            "estimated_teacher_cost_eur": round(self.estimated_teacher_cost_eur, 6),
            "value_per_euro": round(self.value_per_euro, 6),
            "source_ref": self.source_ref,
        }


def build_candidates(
    rows: Sequence[Mapping[str, Any]],
    *,
    default_teacher_cost_eur: float = 0.5,
    previous_fingerprints: Iterable[str] = (),
) -> list[Candidate]:
    """Score failure/uncertain cases without persisting their raw request text."""
    if not rows:
        raise ActiveLearningError("aucun run à scorer")
    clusters = Counter(_cluster(row) for row in rows)
    max_frequency = max(clusters.values())
    previous = tuple(str(value) for value in previous_fingerprints)
    candidates = []
    for index, row in enumerate(rows):
        # Successful, high-confidence cases consume frontier budget only when the
        # verifier itself is uncertain. Straightforward successes are not examples.
        uncertainty = _uncertainty(row)
        if row.get("terminal_outcome") == "engine_success" and uncertainty < 0.45:
            continue
        case_id = str(row.get("case_id") or row.get("id") or f"row-{index}")
        request = str(row.get("prompt") or row.get("request") or case_id)
        fingerprint = semantic_fingerprint(request)
        if previous:
            nearest = min(hamming_distance(fingerprint, value) for value in previous)
            novelty = min(1.0, nearest / 20.0)
        else:
            novelty = 1.0
        cluster = _cluster(row)
        frequency = clusters[cluster] / max_frequency
        failure_cost = _failure_cost(row)
        # Frequency is valuable for product impact, while novelty prevents the queue
        # from spending every euro on minor paraphrases of the same incident.
        score = (
            0.34 * uncertainty
            + 0.27 * frequency
            + 0.24 * failure_cost
            + 0.15 * novelty
        )
        candidates.append(Candidate(
            case_id=case_id,
            cluster=cluster,
            fingerprint=fingerprint,
            score=score,
            uncertainty=uncertainty,
            frequency=frequency,
            failure_cost=failure_cost,
            novelty=novelty,
            estimated_teacher_cost_eur=_estimated_teacher_cost(row, default_teacher_cost_eur),
            source_ref=str(row.get("source_ref") or row.get("source") or case_id)[:240],
        ))
    return candidates


def dedupe_candidates(candidates: Sequence[Candidate], *, max_hamming: int = 5) -> list[Candidate]:
    if not 0 <= max_hamming <= 20:
        raise ActiveLearningError("seuil de déduplication invalide")
    ordered = sorted(candidates, key=lambda row: (-row.score, row.case_id))
    kept: list[Candidate] = []
    for candidate in ordered:
        if any(
            candidate.cluster == other.cluster
            and hamming_distance(candidate.fingerprint, other.fingerprint) <= max_hamming
            for other in kept
        ):
            continue
        kept.append(candidate)
    return kept


def select_budgeted(
    candidates: Sequence[Candidate],
    *,
    budget_eur: float,
    max_per_cluster: int = 3,
) -> dict[str, Any]:
    """Select a bounded frontier queue by value/euro with cluster diversity."""
    if budget_eur <= 0 or not 1 <= max_per_cluster <= 20:
        raise ActiveLearningError("budget ou cap cluster invalide")
    selected = []
    spend = 0.0
    cluster_counts: Counter[str] = Counter()
    ordered = sorted(
        candidates,
        key=lambda row: (-row.value_per_euro, -row.score, row.case_id),
    )
    for candidate in ordered:
        if cluster_counts[candidate.cluster] >= max_per_cluster:
            continue
        if spend + candidate.estimated_teacher_cost_eur > budget_eur + 1e-9:
            continue
        selected.append(candidate)
        spend += candidate.estimated_teacher_cost_eur
        cluster_counts[candidate.cluster] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "budget_eur": budget_eur,
        "estimated_spend_eur": round(spend, 6),
        "selected": [row.as_dict() for row in selected],
        "selected_cases": len(selected),
        "clusters": dict(sorted(cluster_counts.items())),
    }


def random_budget_baseline(
    candidates: Sequence[Candidate], *, budget_eur: float, seed: int = 1,
) -> dict[str, Any]:
    shuffled = list(candidates)
    random.Random(seed).shuffle(shuffled)
    selected = []
    spend = 0.0
    for candidate in shuffled:
        if spend + candidate.estimated_teacher_cost_eur <= budget_eur + 1e-9:
            selected.append(candidate)
            spend += candidate.estimated_teacher_cost_eur
    return {
        "selected_cases": len(selected),
        "estimated_spend_eur": round(spend, 6),
        "mean_priority_score": round(sum(row.score for row in selected) / len(selected), 6)
        if selected else 0.0,
        "unique_clusters": len({row.cluster for row in selected}),
    }


def teacher_acceptance(record: Mapping[str, Any]) -> dict[str, Any]:
    """Accept teacher material only when an independent validator proved it."""
    if record.get("independent_validation_passed") is not True:
        return {"accepted": False, "reason": "independent_validation_failed_or_absent"}
    validator = str(record.get("validator") or "")
    if not validator or validator in {"teacher", "self_report", "teacher_self_eval"}:
        return {"accepted": False, "reason": "validator_not_independent"}
    artifact_hash = str(record.get("artifact_sha256") or "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", artifact_hash):
        return {"accepted": False, "reason": "artifact_commitment_missing"}
    return {
        "accepted": True,
        "case_id": str(record.get("case_id") or ""),
        "artifact_sha256": artifact_hash,
        "validator": validator[:120],
        "validation_suite": str(record.get("validation_suite") or "")[:160],
        "teacher_model": str(record.get("teacher_model") or "")[:160],
        "cost_eur": float(record.get("cost_eur") or 0.0),
    }


def learning_gain_per_euro(before_rate: float, after_rate: float, spend_eur: float) -> float:
    if not 0 <= before_rate <= 1 or not 0 <= after_rate <= 1 or spend_eur <= 0:
        raise ActiveLearningError("métriques de gain invalides")
    return (after_rate - before_rate) / spend_eur


def campaign_plan(
    rows: Sequence[Mapping[str, Any]], *, budget_eur: float, default_teacher_cost_eur: float = 0.5,
    previous_fingerprints: Iterable[str] = (), seed: int = 1,
) -> dict[str, Any]:
    candidates = dedupe_candidates(build_candidates(
        rows, default_teacher_cost_eur=default_teacher_cost_eur,
        previous_fingerprints=previous_fingerprints,
    ))
    selected = select_budgeted(candidates, budget_eur=budget_eur)
    random_baseline = random_budget_baseline(candidates, budget_eur=budget_eur, seed=seed)
    selected_rows = selected["selected"]
    selected["generated_at"] = datetime.now(timezone.utc).isoformat()
    selected["candidate_cases_after_dedupe"] = len(candidates)
    selected["mean_priority_score"] = round(
        sum(float(row["score"]) for row in selected_rows) / len(selected_rows), 6
    ) if selected_rows else 0.0
    selected["random_baseline"] = random_baseline
    selected["teacher_acceptance_rule"] = "independent_validator_plus_artifact_sha256"
    return selected


def _load(path: pathlib.Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.casefold() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    payload = json.loads(text)
    for key in ("runs", "results"):
        if isinstance(payload, Mapping) and isinstance(payload.get(key), list):
            return [dict(row) for row in payload[key]]
    if isinstance(payload, list):
        return [dict(row) for row in payload]
    raise ActiveLearningError("format active-learning non supporté")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=pathlib.Path, action="append", required=True)
    parser.add_argument("--budget-eur", type=float, required=True)
    parser.add_argument("--default-teacher-cost-eur", type=float, default=0.5)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    args = parser.parse_args()
    rows = [row for path in args.input for row in _load(path)]
    plan = campaign_plan(
        rows,
        budget_eur=args.budget_eur,
        default_teacher_cost_eur=args.default_teacher_cost_eur,
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(plan, indent=2, sort_keys=True) + "\n")
    print(json.dumps({
        "selected_cases": plan["selected_cases"],
        "estimated_spend_eur": plan["estimated_spend_eur"],
        "clusters": len(plan["clusters"]),
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
