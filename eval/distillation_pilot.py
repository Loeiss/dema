"""Conservative distillation-pilot utilities for one narrow Fluxo skill.

The first supported pilot is *failure root-cause classification*.  The module does
not train a model and does not download one.  It prepares a metadata-only,
validated dataset, creates a leakage-safe temporal/class split, exports a LoRA/SFT
compatible JSONL contract, and scores externally produced student predictions.

This keeps model/license selection explicit and reviewable by Codex before any
training expense or production integration.  A student can only graduate from the
pilot if it matches quality gates on a held-out split *and* its model/license have
been reviewed separately.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import re
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

try:
    from .ml_core import macro_f1
    from .reliability_taxonomy import FAILURE_CLASSES, classify
except ImportError:  # pragma: no cover
    from ml_core import macro_f1
    from reliability_taxonomy import FAILURE_CLASSES, classify

SCHEMA_VERSION = 1
TASK = "failure_root_cause_v1"
CANONICAL_LABELS = tuple(label for label in FAILURE_CLASSES if label != "UNKNOWN")
_ALLOWED_PROVENANCE = {
    "human_review",
    "independent_validator",
    "reliability_taxonomy_v1",
    "deterministic_taxonomy_v1",
}
_SAFE_TEXT_FIELDS = (
    "raw_status", "status", "failure_category", "error_type", "error_category",
    "failure_stage", "difficulty", "benchmark_tier", "runtime_kind", "strategy",
    "routing_strategy", "model", "documentation_quality",
)
_SECRETISH = re.compile(
    r"(?:sk-[A-Za-z0-9_-]{12,}|bearer\s+[A-Za-z0-9._~-]{12,}|"
    r"[A-Za-z0-9+/]{32,}={0,2}|https?://[^\s]+[?&](?:token|key|secret)=)",
    re.IGNORECASE,
)


class DistillationError(ValueError):
    pass


def _timestamp(row: Mapping[str, Any], index: int) -> tuple[str, int]:
    return str(row.get("timestamp") or row.get("generated_at") or row.get("ts") or ""), index


def _safe_atom(value: Any, *, limit: int = 120) -> str:
    """Return a compact metadata atom; never accept likely secret-bearing strings."""
    text = str(value or "").strip()
    if not text:
        return "unknown"
    if _SECRETISH.search(text):
        return "[redacted]"
    text = re.sub(r"\s+", " ", text)
    # Metadata fields should be identifiers/categories, not arbitrary customer text.
    text = re.sub(r"[^A-Za-z0-9_.:/+ -]", "_", text)
    return text[:limit] or "unknown"


def _apps(row: Mapping[str, Any]) -> tuple[str, ...]:
    raw = row.get("apps") or row.get("tools") or row.get("required_apps") or ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(sorted({_safe_atom(value, limit=64).casefold() for value in raw if str(value or "").strip()}))[:12]


def _validated_label(row: Mapping[str, Any]) -> tuple[str, str] | None:
    label = str(row.get("failure_class") or "").strip().upper()
    if label not in CANONICAL_LABELS:
        return None
    if str(row.get("terminal_outcome") or "") != "engine_failure":
        return None

    provenance = str(row.get("label_provenance") or row.get("label_source") or "").strip()
    validator = str(row.get("label_validator") or row.get("validator") or "").strip().casefold()
    if row.get("label_validated") is True and validator not in {
        "teacher", "student", "self_report", "teacher_self_eval",
    }:
        return label, provenance or "independent_validator"
    if provenance in _ALLOWED_PROVENANCE:
        return label, provenance

    # Existing Reliability v1 rows can be independently re-derived from their
    # structured status/cause fields.  Never use a teacher's free-form explanation.
    inferred = classify(row)
    if inferred.terminal_outcome == "engine_failure" and inferred.failure_class == label:
        return label, "reliability_taxonomy_v1"
    return None


def safe_feature_record(row: Mapping[str, Any]) -> dict[str, Any]:
    """Extract only metadata available to a root-cause classifier.

    Prompts, answers, raw logs, provider responses, URLs and arbitrary error messages
    are deliberately excluded because they can contain customer data or secrets.
    """
    safe: dict[str, Any] = {}
    for field in _SAFE_TEXT_FIELDS:
        if row.get(field) is not None:
            safe[field] = _safe_atom(row.get(field))
    safe["apps"] = list(_apps(row))
    safe["apps_count"] = len(safe["apps"])
    for field in (
        "iterations", "repairs", "candidate_actions", "missing_capabilities",
        "plan_nodes", "sandbox_steps", "config_issues", "validation_failures",
    ):
        value = row.get(field)
        try:
            number = float(value) if value is not None else 0.0
        except (TypeError, ValueError):
            number = 0.0
        safe[field] = number if math.isfinite(number) else 0.0
    for field in (
        "plan_valid", "capability_resolved", "artifact_present", "sandbox_complete",
        "static_validation_passed", "safety_validation_passed", "runtime_certified",
        "unseen_app", "had_repair",
    ):
        safe[field] = row.get(field) is True
    return safe


def feature_text(features: Mapping[str, Any]) -> str:
    """Stable, compact text form suitable for a tiny classifier/SFT model."""
    parts = []
    for key in sorted(features):
        value = features[key]
        if isinstance(value, list):
            rendered = ",".join(str(item) for item in value)
        elif isinstance(value, bool):
            rendered = "1" if value else "0"
        else:
            rendered = str(value)
        parts.append(f"{key}={rendered}")
    return " | ".join(parts)


def build_validated_dataset(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    dataset = []
    for index, row in enumerate(rows):
        validated = _validated_label(row)
        if validated is None:
            continue
        label, provenance = validated
        case_id = str(row.get("case_id") or row.get("id") or f"row-{index}")
        features = safe_feature_record(row)
        dataset.append({
            "schema_version": SCHEMA_VERSION,
            "task": TASK,
            "case_id": case_id,
            "label": label,
            "label_provenance": provenance,
            "features": features,
            "input": feature_text(features),
            "_order": _timestamp(row, index),
        })
    if not dataset:
        raise DistillationError("aucun exemple validé pour la distillation")
    return dataset


def dataset_commitment(rows: Sequence[Mapping[str, Any]]) -> str:
    canonical = [
        {key: value for key, value in row.items() if key != "_order"}
        for row in sorted(rows, key=lambda item: (str(item.get("case_id")), str(item.get("label"))))
    ]
    body = json.dumps(canonical, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def temporal_class_split(
    rows: Sequence[Mapping[str, Any]], *, validation_fraction: float = 0.25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split case groups temporally *within each class* to avoid replay leakage."""
    if not 0.1 <= validation_fraction <= 0.5:
        raise DistillationError("validation_fraction invalide")
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        grouped[str(row["case_id"])].append(dict(row))
    # A case must never carry contradictory labels into a distillation dataset.
    groups_by_label: dict[str, list[tuple[tuple[str, int], str, list[dict[str, Any]]]]] = defaultdict(list)
    for case_id, members in grouped.items():
        labels = {str(member["label"]) for member in members}
        if len(labels) != 1:
            raise DistillationError(f"labels contradictoires pour case_id={case_id}")
        order = max(member.get("_order", ("", 0)) for member in members)
        groups_by_label[next(iter(labels))].append((order, case_id, members))

    train_ids: set[str] = set()
    validation_ids: set[str] = set()
    for label, groups in sorted(groups_by_label.items()):
        ordered = sorted(groups, key=lambda item: (item[0], item[1]))
        if len(ordered) == 1:
            train_ids.add(ordered[0][1])
            continue
        n_val = max(1, round(len(ordered) * validation_fraction))
        n_val = min(n_val, len(ordered) - 1)
        split = len(ordered) - n_val
        train_ids.update(case_id for _, case_id, _ in ordered[:split])
        validation_ids.update(case_id for _, case_id, _ in ordered[split:])

    train = [dict(row) for row in rows if str(row["case_id"]) in train_ids]
    validation = [dict(row) for row in rows if str(row["case_id"]) in validation_ids]
    if not validation:
        raise DistillationError("dataset insuffisant pour un holdout de distillation")
    if train_ids & validation_ids:
        raise AssertionError("fuite case_id train/validation")
    return train, validation


def sft_record(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "messages": [
            {
                "role": "system",
                "content": (
                    "Classifie la cause racine d'un échec Fluxo. Réponds uniquement "
                    "par une classe canonique autorisée."
                ),
            },
            {"role": "user", "content": str(row["input"])},
            {"role": "assistant", "content": str(row["label"])},
        ],
        "metadata": {
            "case_id": str(row["case_id"]),
            "task": TASK,
            "label_provenance": str(row["label_provenance"]),
        },
    }


def export_dataset(
    rows: Sequence[Mapping[str, Any]], *, train_path: pathlib.Path, validation_path: pathlib.Path,
    manifest_path: pathlib.Path, validation_fraction: float = 0.25,
    model_id: str = "UNSELECTED", license_reviewed: bool = False,
) -> dict[str, Any]:
    dataset = build_validated_dataset(rows)
    train, validation = temporal_class_split(dataset, validation_fraction=validation_fraction)
    for path, split_rows in ((train_path, train), (validation_path, validation)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(json.dumps(sft_record(row), ensure_ascii=False, sort_keys=True) + "\n" for row in split_rows),
            encoding="utf-8",
        )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "task": TASK,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "dataset_commitment": dataset_commitment(dataset),
        "examples": len(dataset),
        "train_examples": len(train),
        "validation_examples": len(validation),
        "train_cases": len({row["case_id"] for row in train}),
        "validation_cases": len({row["case_id"] for row in validation}),
        "labels": dict(sorted(Counter(row["label"] for row in dataset).items())),
        "privacy_contract": "metadata_only_no_prompts_answers_logs_or_provider_payloads",
        "model_id": model_id,
        "license_reviewed": bool(license_reviewed),
        "training_authorized": bool(model_id != "UNSELECTED" and license_reviewed),
        "train_path": str(train_path),
        "validation_path": str(validation_path),
    }
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return manifest


def _prediction_index(predictions: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    out = {}
    for row in predictions:
        case_id = str(row.get("case_id") or row.get("id") or "")
        label = str(row.get("predicted_label") or row.get("prediction") or "").upper()
        if not case_id or label not in CANONICAL_LABELS:
            continue
        if case_id in out:
            raise DistillationError(f"prédiction dupliquée: {case_id}")
        out[case_id] = row
    return out


def _quality_metrics(truth: Sequence[str], predicted: Sequence[str]) -> dict[str, Any]:
    if len(truth) != len(predicted) or not truth:
        raise DistillationError("prédictions incomplètes")
    accuracy = sum(a == b for a, b in zip(truth, predicted)) / len(truth)
    critical = {"SECURITY_BLOCK", "EXECUTION", "REPAIR_FAILED", "PLANNING_ERROR"}
    critical_rows = [(a, b) for a, b in zip(truth, predicted) if a in critical]
    critical_fn = sum(a != b for a, b in critical_rows)
    return {
        "cases": len(truth),
        "accuracy": round(accuracy, 6),
        "macro_f1": round(macro_f1(truth, predicted), 6),
        "critical_false_negative_rate": round(critical_fn / len(critical_rows), 6)
        if critical_rows else 0.0,
    }


def evaluate_student(
    validation_rows: Sequence[Mapping[str, Any]],
    predictions: Sequence[Mapping[str, Any]],
    *,
    baseline_predictions: Sequence[Mapping[str, Any]] | None = None,
    student_model_id: str = "UNSELECTED",
    license_reviewed: bool = False,
) -> dict[str, Any]:
    """Score externally generated student predictions against an independent holdout."""
    index = _prediction_index(predictions)
    truth, predicted = [], []
    latency, cost = [], []
    missing = []
    for row in validation_rows:
        case_id = str(row["case_id"])
        pred = index.get(case_id)
        if pred is None:
            missing.append(case_id)
            continue
        truth.append(str(row["label"]))
        predicted.append(str(pred.get("predicted_label") or pred.get("prediction")).upper())
        try:
            latency.append(float(pred.get("latency_ms") or 0.0))
            cost.append(float(pred.get("cost_eur") or 0.0))
        except (TypeError, ValueError):
            raise DistillationError("coût/latence étudiant invalide")
    if missing:
        raise DistillationError("prédictions étudiantes manquantes: " + ", ".join(sorted(missing)[:8]))
    student = _quality_metrics(truth, predicted)
    student.update({
        "mean_latency_ms": round(sum(latency) / len(latency), 6) if latency else None,
        "mean_cost_eur": round(sum(cost) / len(cost), 8) if cost else None,
    })

    baseline = None
    if baseline_predictions is not None:
        bidx = _prediction_index(baseline_predictions)
        bp = []
        for row in validation_rows:
            pred = bidx.get(str(row["case_id"]))
            if pred is None:
                raise DistillationError("baseline incomplète")
            bp.append(str(pred.get("predicted_label") or pred.get("prediction")).upper())
        baseline = _quality_metrics([str(row["label"]) for row in validation_rows], bp)

    quality_gate = student["macro_f1"] >= 0.90 and student["critical_false_negative_rate"] <= 0.05
    if baseline is not None:
        quality_gate = quality_gate and student["macro_f1"] >= baseline["macro_f1"] - 0.01
    rollout_eligible = bool(
        quality_gate
        and len(validation_rows) >= 40
        and student_model_id != "UNSELECTED"
        and license_reviewed
    )
    return {
        "schema_version": SCHEMA_VERSION,
        "task": TASK,
        "student_model_id": student_model_id,
        "license_reviewed": bool(license_reviewed),
        "student": student,
        "baseline": baseline,
        "quality_gate_passed": quality_gate,
        "rollout_eligible": rollout_eligible,
        "decision": "pilot_pass_review_required" if quality_gate and not rollout_eligible
        else "eligible_for_shadow" if rollout_eligible else "keep_baseline",
        "note": "This gate authorizes shadow evaluation only; never a global reliability claim.",
    }


def _load(path: pathlib.Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.casefold() == ".jsonl":
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    value = json.loads(text)
    if isinstance(value, list):
        return [dict(row) for row in value]
    for key in ("runs", "results"):
        if isinstance(value, Mapping) and isinstance(value.get(key), list):
            return [dict(row) for row in value[key]]
    raise DistillationError("format distillation non supporté")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=pathlib.Path, action="append", required=True)
    parser.add_argument("--train", type=pathlib.Path, required=True)
    parser.add_argument("--validation", type=pathlib.Path, required=True)
    parser.add_argument("--manifest", type=pathlib.Path, required=True)
    parser.add_argument("--model-id", default="UNSELECTED")
    parser.add_argument("--license-reviewed", action="store_true")
    args = parser.parse_args()
    rows = [row for path in args.input for row in _load(path)]
    manifest = export_dataset(
        rows,
        train_path=args.train,
        validation_path=args.validation,
        manifest_path=args.manifest,
        model_id=args.model_id,
        license_reviewed=args.license_reviewed,
    )
    print(json.dumps({
        "examples": manifest["examples"],
        "train_cases": manifest["train_cases"],
        "validation_cases": manifest["validation_cases"],
        "training_authorized": manifest["training_authorized"],
    }, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
