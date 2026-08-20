"""Calibrated client-ready verifier trained only on independently proved outcomes.

This is an evaluation/shadow component.  It never asks the generator to rate its
own answer and it does not become an authority merely because a model file exists.
Training uses metadata available before deployment (plan/runtime/validation and
repair signals) and a separately measured ``client_ready_success`` label.
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    from .hidden_holdout import is_client_ready
    from .ml_core import (
        BinaryLogisticModel, IsotonicCalibrator, brier_score,
        expected_calibration_error, fit_binary_logistic, fit_isotonic,
        reliability_curve,
    )
except ImportError:  # pragma: no cover
    from hidden_holdout import is_client_ready
    from ml_core import (
        BinaryLogisticModel, IsotonicCalibrator, brier_score,
        expected_calibration_error, fit_binary_logistic, fit_isotonic,
        reliability_curve,
    )

SCHEMA_VERSION = 1
NUMERIC_FEATURES = (
    "apps_count", "difficulty_score", "iterations", "repairs", "plan_nodes",
    "candidate_actions", "missing_capabilities", "sandbox_steps", "prod_high",
    "config_issues", "validation_failures", "unknowns",
)
BOOLEAN_FEATURES = (
    "plan_valid", "capability_resolved", "artifact_present", "sandbox_complete",
    "static_validation_passed", "safety_validation_passed", "unseen_app",
    "had_repair", "runtime_certified",
)
CATEGORICAL_FEATURES = (
    "difficulty", "strategy", "runtime_kind", "model", "documentation_quality",
)
OUTCOME_FIELDS = frozenset({
    "client_ready_success", "client_ready", "engine_success", "terminal_outcome",
    "failure_class", "failure_stage", "raw_status", "business_contract_passed",
    "successful_repetitions", "engine_error", "external_error",
})
CLIENT_READY_LABEL_SOURCES = frozenset({
    "hidden_holdout_contract_v1", "hidden_holdout", "unseen_app_holdout",
    "unseen_app_real_execution", "managed_production_acceptance",
    "independent_validator", "real_execution_contract",
})
_CLIENT_READY_EVIDENCE_FIELDS = frozenset({
    "artifact_present", "sandbox_complete", "execution_complete",
    "business_contract_passed", "safety_passed", "red_nodes", "unknowns",
    "client_resource_missing", "engine_error", "external_error",
    "severe_safety_defect", "repetitions", "successful_repetitions",
})


class VerifierError(ValueError):
    pass


@dataclass(frozen=True)
class FeatureEncoder:
    categories: dict[str, tuple[str, ...]]

    @classmethod
    def fit(cls, rows: Sequence[Mapping[str, Any]]) -> "FeatureEncoder":
        categories = {}
        for field in CATEGORICAL_FEATURES:
            values = sorted({str(row.get(field) or "unknown")[:120] for row in rows})
            # Bound one-hot growth. Rare/unseen values are mapped to ``__other__``.
            categories[field] = tuple(values[:48])
        return cls(categories)

    @property
    def feature_names(self) -> tuple[str, ...]:
        names = list(NUMERIC_FEATURES) + list(BOOLEAN_FEATURES)
        for field in CATEGORICAL_FEATURES:
            names.extend(f"{field}={value}" for value in self.categories.get(field, ()))
            names.append(f"{field}=__other__")
        return tuple(names)

    def encode(self, row: Mapping[str, Any]) -> list[float]:
        values: list[float] = []
        for field in NUMERIC_FEATURES:
            raw = row.get(field)
            try:
                value = float(raw) if raw is not None else 0.0
            except (TypeError, ValueError):
                value = 0.0
            if not math.isfinite(value):
                value = 0.0
            values.append(value)
        values.extend(1.0 if row.get(field) is True else 0.0 for field in BOOLEAN_FEATURES)
        for field in CATEGORICAL_FEATURES:
            raw = str(row.get(field) or "unknown")[:120]
            known = self.categories.get(field, ())
            values.extend(1.0 if raw == category else 0.0 for category in known)
            values.append(0.0 if raw in known else 1.0)
        return values

    def as_dict(self) -> dict[str, Any]:
        return {"categories": {key: list(value) for key, value in self.categories.items()}}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "FeatureEncoder":
        raw = value.get("categories") or {}
        if not isinstance(raw, Mapping):
            raise VerifierError("encodeur invalide")
        return cls({str(k): tuple(str(v) for v in values) for k, values in raw.items()})


def _label_with_source(row: Mapping[str, Any]) -> tuple[bool, str] | None:
    # Full hidden-holdout evidence is independently gradeable even if the caller did
    # not pre-populate ``client_ready_success``.
    if _CLIENT_READY_EVIDENCE_FIELDS.issubset(row):
        return bool(is_client_ready(dict(row))), "hidden_holdout_contract_v1"
    source = str(row.get("client_ready_label_source") or "").strip()
    if source not in CLIENT_READY_LABEL_SOURCES:
        return None
    value = row.get("client_ready_success")
    if not isinstance(value, bool):
        value = row.get("client_ready")
    return (value, source) if isinstance(value, bool) else None


def _label(row: Mapping[str, Any]) -> bool | None:
    labelled = _label_with_source(row)
    return labelled[0] if labelled else None


def _timestamp(row: Mapping[str, Any], index: int) -> tuple[str, int]:
    raw = str(row.get("timestamp") or row.get("generated_at") or row.get("ts") or "")
    return raw, index


def labelled_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep only independently labelled runs and strip obvious outcome leakage."""
    out = []
    for index, raw in enumerate(rows):
        labelled = _label_with_source(raw)
        if labelled is None:
            continue
        label, label_source = labelled
        safe = {key: value for key, value in raw.items() if key not in OUTCOME_FIELDS}
        safe["_label"] = label
        safe["_label_source"] = label_source
        safe["_order"] = _timestamp(raw, index)
        safe["case_id"] = str(raw.get("case_id") or raw.get("id") or f"row-{index}")
        out.append(safe)
    return out


def temporal_group_split(
    rows: Sequence[Mapping[str, Any]], *, validation_fraction: float = 0.25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split by case group and time so repeated replays cannot leak across the gate."""
    if not 0.1 <= validation_fraction <= 0.5:
        raise VerifierError("validation_fraction invalide")
    labelled = labelled_rows(rows)
    if len(labelled) < 12:
        raise VerifierError("au moins 12 runs client-ready labellisés sont requis")
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in labelled:
        grouped.setdefault(row["case_id"], []).append(row)
    groups = sorted(
        grouped.values(),
        key=lambda bucket: max(item["_order"] for item in bucket),
    )
    target = max(2, round(len(labelled) * validation_fraction))
    validation: list[dict[str, Any]] = []
    train_groups = list(groups)
    while train_groups and len(validation) < target:
        validation[:0] = train_groups.pop()
    train = [row for bucket in train_groups for row in bucket]
    if len(train) < 6 or len(validation) < 2:
        raise VerifierError("split temporel insuffisant")
    if len({row["_label"] for row in train}) < 2:
        raise VerifierError("le train doit contenir succès et échecs")
    return train, validation


def temporal_three_way_split(
    rows: Sequence[Mapping[str, Any]], *, calibration_fraction: float = 0.20,
    evaluation_fraction: float = 0.20,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Create disjoint train/calibration/evaluation case groups in temporal order."""
    if not 0.1 <= calibration_fraction <= 0.3 or not 0.1 <= evaluation_fraction <= 0.3:
        raise VerifierError("fractions calibration/evaluation invalides")
    labelled = labelled_rows(rows)
    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in labelled:
        grouped.setdefault(row["case_id"], []).append(row)
    groups = sorted(grouped.values(), key=lambda bucket: max(item["_order"] for item in bucket))
    if len(groups) < 15:
        raise VerifierError("au moins 15 cas client-ready indépendamment labellisés sont requis")
    n_eval = max(2, round(len(groups) * evaluation_fraction))
    n_cal = max(2, round(len(groups) * calibration_fraction))
    if len(groups) - n_eval - n_cal < 8:
        raise VerifierError("dataset insuffisant pour trois splits temporels")
    train_groups = groups[:len(groups) - n_eval - n_cal]
    calibration_groups = groups[len(groups) - n_eval - n_cal:len(groups) - n_eval]
    evaluation_groups = groups[len(groups) - n_eval:]
    train = [row for bucket in train_groups for row in bucket]
    calibration = [row for bucket in calibration_groups for row in bucket]
    evaluation = [row for bucket in evaluation_groups for row in bucket]
    ids = [
        {row["case_id"] for row in split}
        for split in (train, calibration, evaluation)
    ]
    if ids[0] & ids[1] or ids[0] & ids[2] or ids[1] & ids[2]:
        raise AssertionError("fuite case_id entre splits verifier")
    if len({row["_label"] for row in train}) < 2:
        raise VerifierError("le train doit contenir succès et échecs")
    return train, calibration, evaluation


@dataclass(frozen=True)
class VerifierPolicy:
    deploy_threshold: float = 0.985
    extra_test_threshold: float = 0.92
    repair_threshold: float = 0.65
    minimum_training_rows: int = 80
    maximum_validation_ece: float = 0.08

    def action(self, probability: float, *, model_trusted: bool) -> str:
        if not model_trusted:
            return "shadow_only"
        p = float(probability)
        if p >= self.deploy_threshold:
            return "deploy"
        if p >= self.extra_test_threshold:
            return "extra_test"
        if p >= self.repair_threshold:
            return "repair_replan"
        return "escalate"

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass(frozen=True)
class ClientReadyVerifier:
    encoder: FeatureEncoder
    classifier: BinaryLogisticModel
    calibrator: IsotonicCalibrator
    policy: VerifierPolicy
    training_rows: int
    validation_metrics: dict[str, Any]

    @property
    def trusted_for_decisions(self) -> bool:
        ece = self.validation_metrics.get("ece")
        positive_rate = self.validation_metrics.get("positive_rate")
        return bool(
            self.training_rows >= self.policy.minimum_training_rows
            and isinstance(ece, (int, float))
            and ece <= self.policy.maximum_validation_ece
            and int(self.validation_metrics.get("rows") or 0) >= 20
            and isinstance(positive_rate, (int, float)) and 0.0 < positive_rate < 1.0
            and int(self.validation_metrics.get("deploy_predictions") or 0) >= 5
            and int(self.validation_metrics.get("false_ready") or 0) == 0
        )

    def probability(self, row: Mapping[str, Any]) -> float:
        raw = self.classifier.predict_proba_vector(self.encoder.encode(row))
        return self.calibrator.predict(raw)

    def assess(self, row: Mapping[str, Any]) -> dict[str, Any]:
        probability = self.probability(row)
        return {
            "p_client_ready": round(probability, 6),
            "action": self.policy.action(probability, model_trusted=self.trusted_for_decisions),
            "trusted_for_decisions": self.trusted_for_decisions,
            "model_kind": "calibrated_logistic_v1",
        }

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": "client_ready_verifier_v1",
            "encoder": self.encoder.as_dict(),
            "classifier": self.classifier.as_dict(),
            "calibrator": self.calibrator.as_dict(),
            "policy": self.policy.as_dict(),
            "training_rows": self.training_rows,
            "validation_metrics": self.validation_metrics,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ClientReadyVerifier":
        if value.get("kind") != "client_ready_verifier_v1":
            raise VerifierError("modèle verifier incompatible")
        policy = VerifierPolicy(**{
            key: value.get("policy", {}).get(key, getattr(VerifierPolicy(), key))
            for key in VerifierPolicy().__dict__
        })
        return cls(
            FeatureEncoder.from_dict(value.get("encoder") or {}),
            BinaryLogisticModel.from_dict(value.get("classifier") or {}),
            IsotonicCalibrator.from_dict(value.get("calibrator") or {}),
            policy,
            int(value.get("training_rows") or 0),
            dict(value.get("validation_metrics") or {}),
        )


def _metrics(probabilities: Sequence[float], labels: Sequence[bool], *, deploy: float) -> dict[str, Any]:
    if not probabilities:
        raise VerifierError("validation vide")
    predicted_ready = [p >= deploy for p in probabilities]
    false_ready = sum(pred and not label for pred, label in zip(predicted_ready, labels))
    ready_predictions = sum(predicted_ready)
    return {
        "rows": len(labels),
        "positive_rate": round(sum(labels) / len(labels), 6),
        "brier": round(brier_score(probabilities, labels), 6),
        "ece": round(expected_calibration_error(probabilities, labels, bins=min(10, max(2, len(labels) // 3))), 6),
        "deploy_predictions": ready_predictions,
        "false_ready": false_ready,
        "false_ready_rate": round(false_ready / ready_predictions, 6) if ready_predictions else 0.0,
        "reliability_curve": [
            {key: round(value, 6) if isinstance(value, float) else value for key, value in row.items()}
            for row in reliability_curve(probabilities, labels, bins=min(10, max(2, len(labels) // 3)))
        ],
    }


def train_verifier(
    rows: Sequence[Mapping[str, Any]],
    *,
    policy: VerifierPolicy | None = None,
    validation_fraction: float = 0.25,
    calibration_fraction: float = 0.10,
) -> tuple[ClientReadyVerifier, dict[str, Any]]:
    """Fit, calibrate, and evaluate the verifier on a temporal case-group holdout."""
    policy = policy or VerifierPolicy()
    # Calibration and final evaluation are separate temporal slices.  Calibration
    # stays deliberately small so most independently-labelled data trains the base
    # model while the newest ``validation_fraction`` remains untouched for the gate.
    train, calibration, validation = temporal_three_way_split(
        rows, calibration_fraction=calibration_fraction,
        evaluation_fraction=validation_fraction,
    )
    encoder = FeatureEncoder.fit(train)
    train_x = [encoder.encode(row) for row in train]
    train_y = [bool(row["_label"]) for row in train]
    classifier = fit_binary_logistic(
        train_x, train_y, feature_names=encoder.feature_names,
    )
    calibration_x = [encoder.encode(row) for row in calibration]
    calibration_y = [bool(row["_label"]) for row in calibration]
    calibration_raw = [classifier.predict_proba_vector(row) for row in calibration_x]
    # Calibration and evaluation are deliberately separate. Fitting isotonic on the
    # same rows used for the reported Brier/ECE would make the gate optimistically biased.
    calibrator = (
        fit_isotonic(calibration_raw, calibration_y)
        if len(calibration) >= 12 and len(set(calibration_y)) == 2
        else IsotonicCalibrator.identity()
    )
    val_x = [encoder.encode(row) for row in validation]
    val_y = [bool(row["_label"]) for row in validation]
    calibrated = [calibrator.predict(classifier.predict_proba_vector(row)) for row in val_x]
    metrics = _metrics(calibrated, val_y, deploy=policy.deploy_threshold)
    verifier = ClientReadyVerifier(
        encoder, classifier, calibrator, policy, len(train), metrics,
    )
    report = {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "train_rows": len(train),
        "calibration_rows": len(calibration),
        "validation_rows": len(validation),
        "validation": metrics,
        "trusted_for_decisions": verifier.trusted_for_decisions,
        "deployment_mode": "eligible" if verifier.trusted_for_decisions else "shadow_only",
        "label_source": "independent_client_ready_outcome",
    }
    return verifier, report


def _load_rows(path: pathlib.Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.casefold() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    payload = json.loads(text)
    if isinstance(payload, Mapping) and isinstance(payload.get("runs"), list):
        return [dict(row) for row in payload["runs"]]
    if isinstance(payload, Mapping) and isinstance(payload.get("results"), list):
        return [dict(row) for row in payload["results"]]
    if isinstance(payload, list):
        return [dict(row) for row in payload]
    raise VerifierError("format de dataset verifier non supporté")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=pathlib.Path, action="append", required=True)
    parser.add_argument("--model", type=pathlib.Path, required=True)
    parser.add_argument("--report", type=pathlib.Path, required=True)
    parser.add_argument("--validation-fraction", type=float, default=0.25)
    parser.add_argument("--calibration-fraction", type=float, default=0.10)
    args = parser.parse_args()
    rows = [row for path in args.input for row in _load_rows(path)]
    verifier, report = train_verifier(
        rows, validation_fraction=args.validation_fraction,
        calibration_fraction=args.calibration_fraction,
    )
    args.model.parent.mkdir(parents=True, exist_ok=True)
    args.model.write_text(json.dumps(verifier.as_dict(), indent=2, sort_keys=True) + "\n")
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
    print(json.dumps(report, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
