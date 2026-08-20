"""Cost-aware learned routing in shadow-first mode.

The deterministic difficulty router remains the production fallback.  This module
learns which *route profile* performed best for comparable requests from repeated
benchmark runs, evaluates regret against an interpretable heuristic baseline, and
exposes a shadow recommendation.  It never silently replaces the current router:
active decisions are permitted only after explicit gates on sample size and
validation regret.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from statistics import median
from typing import Any

try:
    from .ml_core import SoftmaxModel, fit_softmax
    from .model_routing import assess_workflow_difficulty
except ImportError:  # pragma: no cover
    from ml_core import SoftmaxModel, fit_softmax
    from model_routing import assess_workflow_difficulty

SCHEMA_VERSION = 1
NUMERIC_FEATURES = (
    "heuristic_score", "services", "actions", "numbered_steps", "branches",
    "apps_count", "request_length",
)
BOOLEAN_FEATURES = (
    "joins", "stateful", "sequenced", "agentic", "safety", "documents",
    "long_request", "unseen_app",
)
CATEGORICAL_FEATURES = ("heuristic_tier", "documentation_quality", "domain")
PROFILE_FIELDS = (
    "strategy", "model", "context_budget", "max_repairs", "verifier_required",
    "parallelism", "retrieval_level",
)
TRUSTED_CLIENT_READY_SOURCES = frozenset({
    "hidden_holdout_contract_v1", "hidden_holdout", "unseen_app_holdout",
    "unseen_app_real_execution", "managed_production_acceptance",
    "independent_validator", "real_execution_contract",
})


class LearnedRoutingError(ValueError):
    pass


def route_label(row: Mapping[str, Any]) -> str:
    label = str(row.get("route_key") or row.get("strategy") or row.get("policy") or "").strip()
    if not label:
        raise LearnedRoutingError("route/strategy absente")
    return label[:160]


def _proved_client_ready(row: Mapping[str, Any]) -> bool | None:
    source = str(row.get("client_ready_label_source") or "").strip()
    value = row.get("client_ready_success")
    if source in TRUSTED_CLIENT_READY_SOURCES and isinstance(value, bool):
        return value
    return None


def _quality(row: Mapping[str, Any]) -> float:
    ready = _proved_client_ready(row)
    if ready is not None:
        return 1.0 if ready else 0.0
    # Engine completion is a weaker fallback signal.  It is useful for shadow
    # exploration but is never enough by itself to unlock active learned routing.
    engine = row.get("engine_success")
    if isinstance(engine, bool):
        return 0.68 if engine else 0.0
    terminal = str(row.get("terminal_outcome") or "")
    return 0.68 if terminal == "engine_success" else 0.0


def observed_utility(row: Mapping[str, Any]) -> float:
    """Risk-first utility: quality dominates, cost/latency break useful ties."""
    quality = _quality(row)
    try:
        cost = max(0.0, float(row.get("cost_eur") or row.get("observed_eur") or 0.0))
    except (TypeError, ValueError):
        cost = 0.0
    try:
        latency = max(0.0, float(row.get("latency_seconds") or row.get("secs") or 0.0))
    except (TypeError, ValueError):
        latency = 0.0
    try:
        repairs = max(0.0, float(row.get("repairs") or row.get("repair_count") or 0.0))
    except (TypeError, ValueError):
        repairs = 0.0
    escalated = 1.0 if row.get("escalated") else 0.0
    # 100 quality points make a proved success beat any plausible benchmark cost.
    return 100.0 * quality - 2.0 * cost - 0.002 * latency - 0.35 * repairs - 0.15 * escalated


def request_feature_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Extract only pre-execution structural signals from request/case metadata."""
    prompt = str(row.get("prompt") or row.get("request") or "")
    tools = row.get("tools") or row.get("apps") or row.get("required_apps") or []
    if isinstance(tools, str):
        tools = [tools]
    checklist = {"services_nommes": list(tools) if isinstance(tools, (list, tuple)) else []}
    assessment = assess_workflow_difficulty(prompt, checklist=checklist)
    features = assessment["features"]
    return {
        "heuristic_score": assessment["score"],
        "heuristic_tier": assessment["tier"],
        "services": int(features.get("services") or 0),
        "actions": int(features.get("actions") or 0),
        "numbered_steps": int(features.get("numbered_steps") or 0),
        "branches": int(features.get("branches") or 0),
        "joins": bool(features.get("joins")),
        "stateful": bool(features.get("stateful")),
        "sequenced": bool(features.get("sequenced")),
        "agentic": bool(features.get("agentic")),
        "safety": bool(features.get("safety")),
        "documents": bool(features.get("documents")),
        "long_request": bool(features.get("long_request")),
        "apps_count": len(tools) if isinstance(tools, (list, tuple)) else 0,
        "request_length": len(prompt),
        "unseen_app": row.get("unseen_app") is True,
        "documentation_quality": str(row.get("documentation_quality") or "unknown"),
        "domain": str(row.get("domain") or "unknown")[:80],
    }


@dataclass(frozen=True)
class RoutingFeatureEncoder:
    categories: dict[str, tuple[str, ...]]

    @classmethod
    def fit(cls, rows: Sequence[Mapping[str, Any]]) -> "RoutingFeatureEncoder":
        return cls({
            field: tuple(sorted({str(row.get(field) or "unknown") for row in rows})[:48])
            for field in CATEGORICAL_FEATURES
        })

    @property
    def feature_names(self) -> tuple[str, ...]:
        out = list(NUMERIC_FEATURES) + list(BOOLEAN_FEATURES)
        for field in CATEGORICAL_FEATURES:
            out.extend(f"{field}={value}" for value in self.categories.get(field, ()))
            out.append(f"{field}=__other__")
        return tuple(out)

    def encode(self, row: Mapping[str, Any]) -> list[float]:
        out = []
        for field in NUMERIC_FEATURES:
            try:
                value = float(row.get(field) or 0.0)
            except (TypeError, ValueError):
                value = 0.0
            out.append(value if math.isfinite(value) else 0.0)
        out.extend(1.0 if row.get(field) is True else 0.0 for field in BOOLEAN_FEATURES)
        for field in CATEGORICAL_FEATURES:
            value = str(row.get(field) or "unknown")
            known = self.categories.get(field, ())
            out.extend(1.0 if value == item else 0.0 for item in known)
            out.append(0.0 if value in known else 1.0)
        return out

    def as_dict(self) -> dict[str, Any]:
        return {"categories": {key: list(value) for key, value in self.categories.items()}}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "RoutingFeatureEncoder":
        raw = value.get("categories") or {}
        return cls({str(k): tuple(str(v) for v in vals) for k, vals in raw.items()})


def _case_id(row: Mapping[str, Any], index: int) -> str:
    return str(row.get("case_id") or row.get("id") or f"row-{index}")


def _order(row: Mapping[str, Any], index: int) -> tuple[str, int]:
    return (str(row.get("timestamp") or row.get("generated_at") or row.get("ts") or ""), index)


def _best_runs(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[tuple[int, Mapping[str, Any]]]] = defaultdict(list)
    for index, row in enumerate(rows):
        grouped[_case_id(row, index)].append((index, row))
    winners = []
    for case_id, bucket in grouped.items():
        # Multiple observations of the same route are averaged to avoid one lucky run.
        by_route: dict[str, list[tuple[int, Mapping[str, Any]]]] = defaultdict(list)
        for index, row in bucket:
            try:
                label = route_label(row)
            except LearnedRoutingError:
                continue
            by_route[label].append((index, row))
        if len(by_route) < 2:
            continue
        scores = {
            label: sum(observed_utility(row) for _, row in attempts) / len(attempts)
            for label, attempts in by_route.items()
        }
        client_ready_comparable = all(
            any(_proved_client_ready(row) is not None for _, row in attempts)
            for attempts in by_route.values()
        )
        best_label = max(scores, key=lambda label: (scores[label], label))
        representative_index, representative = max(
            by_route[best_label], key=lambda item: (_order(item[1], item[0]), observed_utility(item[1]))
        )
        features = request_feature_row(representative)
        winners.append({
            **features,
            "case_id": case_id,
            "best_route": best_label,
            "route_utilities": scores,
            "client_ready_comparable": client_ready_comparable,
            "_order": _order(representative, representative_index),
            "_representative": dict(representative),
        })
    return winners


def _split_winners(
    winners: Sequence[Mapping[str, Any]], validation_fraction: float = 0.25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    if not 0.1 <= validation_fraction <= 0.5 or len(winners) < 12:
        raise LearnedRoutingError("dataset routing insuffisant")
    ordered = sorted((dict(row) for row in winners), key=lambda row: row["_order"])
    cut = max(6, min(len(ordered) - 3, round(len(ordered) * (1 - validation_fraction))))
    train, validation = ordered[:cut], ordered[cut:]
    if len(set(row["best_route"] for row in train)) < 2:
        raise LearnedRoutingError("au moins deux routes gagnantes sont requises")
    return train, validation


def _heuristic_mapping(train: Sequence[Mapping[str, Any]]) -> tuple[dict[str, str], str]:
    global_route = Counter(row["best_route"] for row in train).most_common(1)[0][0]
    mapping = {}
    for tier in ("simple", "medium", "hard"):
        counts = Counter(row["best_route"] for row in train if row["heuristic_tier"] == tier)
        mapping[tier] = counts.most_common(1)[0][0] if counts else global_route
    return mapping, global_route


def _profile_for_route(route: str, winners: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    reps = [row["_representative"] for row in winners if row["best_route"] == route]
    profile: dict[str, Any] = {"route_key": route}
    for field in PROFILE_FIELDS:
        values = [row.get(field) for row in reps if row.get(field) is not None]
        if not values:
            continue
        if all(isinstance(value, (int, float)) and not isinstance(value, bool) for value in values):
            profile[field] = median(float(value) for value in values)
        else:
            profile[field] = Counter(str(value) for value in values).most_common(1)[0][0]
    return profile


def _regret(row: Mapping[str, Any], route: str) -> float:
    utilities = row["route_utilities"]
    best = max(float(value) for value in utilities.values())
    chosen = float(utilities.get(route, min(utilities.values()) - 25.0))
    return max(0.0, best - chosen)


@dataclass(frozen=True)
class LearnedRouter:
    encoder: RoutingFeatureEncoder
    model: SoftmaxModel
    heuristic_mapping: dict[str, str]
    fallback_route: str
    route_profiles: dict[str, dict[str, Any]]
    training_cases: int
    training_client_ready_comparable: int
    validation_metrics: dict[str, Any]
    minimum_active_cases: int = 100

    @property
    def trusted_for_active(self) -> bool:
        learned = self.validation_metrics.get("learned_mean_regret")
        heuristic = self.validation_metrics.get("heuristic_mean_regret")
        return bool(
            self.training_cases >= self.minimum_active_cases
            and self.training_client_ready_comparable >= max(80, int(self.minimum_active_cases * 0.8))
            and isinstance(learned, (int, float)) and isinstance(heuristic, (int, float))
            and learned <= heuristic
            and self.validation_metrics.get("validation_cases", 0) >= 20
            and self.validation_metrics.get("client_ready_comparable_cases", 0) >= 20
        )

    def heuristic_route(self, features: Mapping[str, Any]) -> str:
        return self.heuristic_mapping.get(str(features.get("heuristic_tier")), self.fallback_route)

    def recommend_features(self, features: Mapping[str, Any], *, mode: str = "shadow") -> dict[str, Any]:
        probabilities = self.model.predict_proba_vector(self.encoder.encode(features))
        shadow_route = max(probabilities, key=lambda key: (probabilities[key], key))
        heuristic = self.heuristic_route(features)
        active = shadow_route if mode == "active" and self.trusted_for_active else heuristic
        return {
            "mode": mode,
            "active_route": active,
            "heuristic_route": heuristic,
            "shadow_route": shadow_route,
            "shadow_confidence": round(probabilities[shadow_route], 6),
            "shadow_profile": self.route_profiles.get(shadow_route, {"route_key": shadow_route}),
            "trusted_for_active": self.trusted_for_active,
        }

    def recommend(self, request: Mapping[str, Any], *, mode: str = "shadow") -> dict[str, Any]:
        return self.recommend_features(request_feature_row(request), mode=mode)

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "learned_router_v1",
            "encoder": self.encoder.as_dict(),
            "model": self.model.as_dict(),
            "heuristic_mapping": self.heuristic_mapping,
            "fallback_route": self.fallback_route,
            "route_profiles": self.route_profiles,
            "training_cases": self.training_cases,
            "training_client_ready_comparable": self.training_client_ready_comparable,
            "validation_metrics": self.validation_metrics,
            "minimum_active_cases": self.minimum_active_cases,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "LearnedRouter":
        if value.get("kind") != "learned_router_v1":
            raise LearnedRoutingError("modèle routing incompatible")
        return cls(
            RoutingFeatureEncoder.from_dict(value.get("encoder") or {}),
            SoftmaxModel.from_dict(value.get("model") or {}),
            {str(k): str(v) for k, v in (value.get("heuristic_mapping") or {}).items()},
            str(value.get("fallback_route") or ""),
            {str(k): dict(v) for k, v in (value.get("route_profiles") or {}).items()},
            int(value.get("training_cases") or 0),
            int(value.get("training_client_ready_comparable") or 0),
            dict(value.get("validation_metrics") or {}),
            int(value.get("minimum_active_cases") or 100),
        )


def train_learned_router(
    rows: Sequence[Mapping[str, Any]], *, validation_fraction: float = 0.25,
) -> tuple[LearnedRouter, dict[str, Any]]:
    winners = _best_runs(rows)
    train, validation = _split_winners(winners, validation_fraction)
    encoder = RoutingFeatureEncoder.fit(train)
    model = fit_softmax(
        [encoder.encode(row) for row in train],
        [row["best_route"] for row in train],
        feature_names=encoder.feature_names,
    )
    mapping, fallback = _heuristic_mapping(train)
    route_profiles = {
        route: _profile_for_route(route, train)
        for route in model.classes
    }
    learned_routes = [model.predict_vector(encoder.encode(row)) for row in validation]
    heuristic_routes = [mapping.get(row["heuristic_tier"], fallback) for row in validation]
    learned_regret = [_regret(row, route) for row, route in zip(validation, learned_routes)]
    heuristic_regret = [_regret(row, route) for row, route in zip(validation, heuristic_routes)]
    metrics = {
        "validation_cases": len(validation),
        "learned_best_route_accuracy": round(sum(
            route == row["best_route"] for row, route in zip(validation, learned_routes)
        ) / len(validation), 6),
        "heuristic_best_route_accuracy": round(sum(
            route == row["best_route"] for row, route in zip(validation, heuristic_routes)
        ) / len(validation), 6),
        "learned_mean_regret": round(sum(learned_regret) / len(learned_regret), 6),
        "heuristic_mean_regret": round(sum(heuristic_regret) / len(heuristic_regret), 6),
        "client_ready_comparable_cases": sum(
            row.get("client_ready_comparable") is True for row in validation
        ),
    }
    training_comparable = sum(row.get("client_ready_comparable") is True for row in train)
    router = LearnedRouter(
        encoder, model, mapping, fallback, route_profiles, len(train), training_comparable, metrics,
    )
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "training_cases": len(train),
        "training_client_ready_comparable": training_comparable,
        "validation": metrics,
        "heuristic_mapping": mapping,
        "route_profiles": route_profiles,
        "trusted_for_active": router.trusted_for_active,
        "deployment_mode": "active_eligible" if router.trusted_for_active else "shadow",
    }
    return router, report


def enrich_with_cases(
    rows: Sequence[Mapping[str, Any]], cases: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Join campaign outcomes with frozen request metadata without changing outcomes."""
    index = {str(row.get("case_id") or row.get("id") or ""): dict(row) for row in cases}
    out = []
    for row in rows:
        case_id = str(row.get("case_id") or row.get("id") or "")
        meta = index.get(case_id, {})
        merged = dict(meta)
        merged.update(dict(row))
        if case_id:
            merged["case_id"] = case_id
        out.append(merged)
    return out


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
    raise LearnedRoutingError("format routing non supporté")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=pathlib.Path, action="append", required=True)
    parser.add_argument("--cases", type=pathlib.Path, action="append", default=[],
                        help="corpus figés pour joindre prompt/tools aux outcomes")
    parser.add_argument("--model", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    args = parser.parse_args()
    rows = [row for path in args.input for row in _load(path)]
    if args.cases:
        cases = [row for path in args.cases for row in _load(path)]
        rows = enrich_with_cases(rows, cases)
    router, report = train_learned_router(rows)
    args.model.parent.mkdir(parents=True, exist_ok=True)
    args.model.write_text(json.dumps(router.as_dict(), indent=2, sort_keys=True) + "\n")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
