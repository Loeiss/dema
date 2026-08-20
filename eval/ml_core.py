"""Small dependency-free ML primitives used by reliability experiments.

The production engine must not depend on a heavyweight ML stack merely to score
an evaluation row.  These routines intentionally favour auditability and JSON
serialization over raw training speed: standardized logistic regression,
multiclass softmax regression, isotonic calibration, and calibration metrics.
"""
from __future__ import annotations

import bisect
import math
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

_EPS = 1e-12


def _sigmoid(value: float) -> float:
    if value >= 0:
        z = math.exp(-value)
        return 1.0 / (1.0 + z)
    z = math.exp(value)
    return z / (1.0 + z)


def _softmax(values: Sequence[float]) -> list[float]:
    maximum = max(values)
    exps = [math.exp(value - maximum) for value in values]
    total = sum(exps)
    return [value / total for value in exps]


@dataclass(frozen=True)
class Standardizer:
    means: tuple[float, ...]
    scales: tuple[float, ...]

    @classmethod
    def fit(cls, rows: Sequence[Sequence[float]]) -> "Standardizer":
        if not rows:
            raise ValueError("aucune ligne à standardiser")
        width = len(rows[0])
        if width == 0 or any(len(row) != width for row in rows):
            raise ValueError("matrice de features invalide")
        matrix = [[float(value) for value in row] for row in rows]
        if any(not math.isfinite(value) for row in matrix for value in row):
            raise ValueError("features non finies")
        n = len(matrix)
        means = [sum(row[j] for row in matrix) / n for j in range(width)]
        scales = []
        for j in range(width):
            variance = sum((row[j] - means[j]) ** 2 for row in matrix) / n
            scale = math.sqrt(variance)
            scales.append(scale if scale > 1e-9 else 1.0)
        return cls(tuple(means), tuple(scales))

    def transform(self, row: Sequence[float]) -> list[float]:
        if len(row) != len(self.means):
            raise ValueError("largeur de features incompatible")
        values = [float(value) for value in row]
        if any(not math.isfinite(value) for value in values):
            raise ValueError("features non finies")
        return [
            (value - self.means[i]) / self.scales[i]
            for i, value in enumerate(values)
        ]

    def as_dict(self) -> dict[str, Any]:
        return {"means": list(self.means), "scales": list(self.scales)}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Standardizer":
        means = tuple(float(v) for v in value.get("means") or [])
        scales = tuple(float(v) for v in value.get("scales") or [])
        if (not means or len(means) != len(scales)
                or any(not math.isfinite(v) for v in means)
                or any(not math.isfinite(v) or v <= 0 for v in scales)):
            raise ValueError("standardizer invalide")
        return cls(means, scales)


@dataclass(frozen=True)
class BinaryLogisticModel:
    feature_names: tuple[str, ...]
    weights: tuple[float, ...]
    intercept: float
    standardizer: Standardizer

    def predict_proba_vector(self, row: Sequence[float]) -> float:
        x = self.standardizer.transform(row)
        score = self.intercept + sum(w * value for w, value in zip(self.weights, x))
        return _sigmoid(score)

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "binary_logistic_v1",
            "feature_names": list(self.feature_names),
            "weights": list(self.weights),
            "intercept": self.intercept,
            "standardizer": self.standardizer.as_dict(),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "BinaryLogisticModel":
        if value.get("kind") != "binary_logistic_v1":
            raise ValueError("modèle logistique incompatible")
        names = tuple(str(v) for v in value.get("feature_names") or [])
        weights = tuple(float(v) for v in value.get("weights") or [])
        if not names or len(names) != len(weights):
            raise ValueError("poids logistiques invalides")
        intercept = float(value.get("intercept") or 0.0)
        standardizer = Standardizer.from_dict(value.get("standardizer") or {})
        if len(standardizer.means) != len(names) or not math.isfinite(intercept) \
                or any(not math.isfinite(weight) for weight in weights):
            raise ValueError("modèle logistique invalide")
        return cls(names, weights, intercept, standardizer)


def fit_binary_logistic(
    rows: Sequence[Sequence[float]],
    labels: Sequence[bool | int],
    *,
    feature_names: Sequence[str] | None = None,
    epochs: int = 900,
    learning_rate: float = 0.08,
    l2: float = 0.02,
) -> BinaryLogisticModel:
    if len(rows) != len(labels) or len(rows) < 4:
        raise ValueError("dataset logistique insuffisant")
    if len(set(bool(v) for v in labels)) != 2:
        raise ValueError("les deux classes sont requises")
    width = len(rows[0])
    if width == 0 or any(len(row) != width for row in rows):
        raise ValueError("matrice de features invalide")
    if not 20 <= epochs <= 20_000 or not 0 < learning_rate <= 1 or l2 < 0:
        raise ValueError("hyperparamètres logistiques invalides")
    standardizer = Standardizer.fit(rows)
    xrows = [standardizer.transform(row) for row in rows]
    y = [1.0 if bool(value) else 0.0 for value in labels]
    weights = [0.0] * width
    # Prior intercept avoids long warm-up on imbalanced reliability datasets.
    prior = min(1 - 1e-6, max(1e-6, sum(y) / len(y)))
    intercept = math.log(prior / (1 - prior))
    n = float(len(rows))
    for epoch in range(epochs):
        grad_w = [0.0] * width
        grad_b = 0.0
        for x, target in zip(xrows, y):
            predicted = _sigmoid(intercept + sum(w * v for w, v in zip(weights, x)))
            error = predicted - target
            grad_b += error
            for j, value in enumerate(x):
                grad_w[j] += error * value
        # A gentle inverse-sqrt schedule converges more reliably than a fixed step
        # on tiny experiment datasets while remaining deterministic.
        step = learning_rate / math.sqrt(1.0 + epoch / 120.0)
        intercept -= step * grad_b / n
        for j in range(width):
            weights[j] -= step * ((grad_w[j] / n) + l2 * weights[j])
    names = tuple(feature_names or [f"x{j}" for j in range(width)])
    if len(names) != width:
        raise ValueError("feature_names incompatible")
    return BinaryLogisticModel(names, tuple(weights), intercept, standardizer)


@dataclass(frozen=True)
class SoftmaxModel:
    classes: tuple[str, ...]
    feature_names: tuple[str, ...]
    weights: tuple[tuple[float, ...], ...]
    intercepts: tuple[float, ...]
    standardizer: Standardizer

    def predict_proba_vector(self, row: Sequence[float]) -> dict[str, float]:
        x = self.standardizer.transform(row)
        scores = [
            self.intercepts[k] + sum(w * value for w, value in zip(self.weights[k], x))
            for k in range(len(self.classes))
        ]
        probs = _softmax(scores)
        return {label: probs[i] for i, label in enumerate(self.classes)}

    def predict_vector(self, row: Sequence[float]) -> str:
        probs = self.predict_proba_vector(row)
        return max(probs, key=lambda key: (probs[key], key))

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "softmax_v1",
            "classes": list(self.classes),
            "feature_names": list(self.feature_names),
            "weights": [list(row) for row in self.weights],
            "intercepts": list(self.intercepts),
            "standardizer": self.standardizer.as_dict(),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "SoftmaxModel":
        if value.get("kind") != "softmax_v1":
            raise ValueError("modèle softmax incompatible")
        classes = tuple(str(v) for v in value.get("classes") or [])
        names = tuple(str(v) for v in value.get("feature_names") or [])
        weights = tuple(tuple(float(v) for v in row) for row in value.get("weights") or [])
        intercepts = tuple(float(v) for v in value.get("intercepts") or [])
        if len(classes) < 2 or len(weights) != len(classes) or len(intercepts) != len(classes):
            raise ValueError("modèle softmax invalide")
        if not names or any(len(row) != len(names) for row in weights):
            raise ValueError("features softmax invalides")
        standardizer = Standardizer.from_dict(value.get("standardizer") or {})
        if (len(standardizer.means) != len(names)
                or any(not math.isfinite(v) for row in weights for v in row)
                or any(not math.isfinite(v) for v in intercepts)):
            raise ValueError("modèle softmax invalide")
        return cls(classes, names, weights, intercepts, standardizer)


def fit_softmax(
    rows: Sequence[Sequence[float]],
    labels: Sequence[str],
    *,
    feature_names: Sequence[str] | None = None,
    epochs: int = 1000,
    learning_rate: float = 0.08,
    l2: float = 0.02,
) -> SoftmaxModel:
    if len(rows) != len(labels) or len(rows) < 6:
        raise ValueError("dataset softmax insuffisant")
    classes = tuple(sorted(set(str(label) for label in labels)))
    if len(classes) < 2:
        raise ValueError("au moins deux stratégies sont requises")
    width = len(rows[0])
    if width == 0 or any(len(row) != width for row in rows):
        raise ValueError("matrice de features invalide")
    standardizer = Standardizer.fit(rows)
    xrows = [standardizer.transform(row) for row in rows]
    index = {label: i for i, label in enumerate(classes)}
    y = [index[str(label)] for label in labels]
    weights = [[0.0] * width for _ in classes]
    counts = [max(1, y.count(k)) for k in range(len(classes))]
    total = sum(counts)
    intercepts = [math.log(count / total) for count in counts]
    n = float(len(rows))
    for epoch in range(epochs):
        grad_w = [[0.0] * width for _ in classes]
        grad_b = [0.0] * len(classes)
        for x, target in zip(xrows, y):
            scores = [
                intercepts[k] + sum(w * value for w, value in zip(weights[k], x))
                for k in range(len(classes))
            ]
            probs = _softmax(scores)
            for k in range(len(classes)):
                error = probs[k] - (1.0 if k == target else 0.0)
                grad_b[k] += error
                for j, value in enumerate(x):
                    grad_w[k][j] += error * value
        step = learning_rate / math.sqrt(1.0 + epoch / 140.0)
        for k in range(len(classes)):
            intercepts[k] -= step * grad_b[k] / n
            for j in range(width):
                weights[k][j] -= step * ((grad_w[k][j] / n) + l2 * weights[k][j])
    names = tuple(feature_names or [f"x{j}" for j in range(width)])
    if len(names) != width:
        raise ValueError("feature_names incompatible")
    return SoftmaxModel(
        classes, names, tuple(tuple(row) for row in weights), tuple(intercepts), standardizer,
    )


@dataclass(frozen=True)
class IsotonicCalibrator:
    upper_bounds: tuple[float, ...]
    values: tuple[float, ...]

    def predict(self, probability: float) -> float:
        p = min(1.0, max(0.0, float(probability)))
        if not self.upper_bounds:
            return p
        index = bisect.bisect_left(self.upper_bounds, p)
        index = min(index, len(self.values) - 1)
        return min(1.0, max(0.0, self.values[index]))

    def as_dict(self) -> dict[str, Any]:
        return {
            "kind": "isotonic_v1",
            "upper_bounds": list(self.upper_bounds),
            "values": list(self.values),
        }

    @classmethod
    def identity(cls) -> "IsotonicCalibrator":
        return cls((), ())

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "IsotonicCalibrator":
        if value.get("kind") in (None, "identity"):
            return cls.identity()
        if value.get("kind") != "isotonic_v1":
            raise ValueError("calibrateur incompatible")
        bounds = tuple(float(v) for v in value.get("upper_bounds") or [])
        vals = tuple(float(v) for v in value.get("values") or [])
        if (len(bounds) != len(vals)
                or any(not math.isfinite(v) or not 0 <= v <= 1 for v in bounds + vals)
                or any(a > b for a, b in zip(bounds, bounds[1:]))
                or any(a > b + _EPS for a, b in zip(vals, vals[1:]))):
            raise ValueError("calibrateur isotonic invalide")
        return cls(bounds, vals)


def fit_isotonic(probabilities: Sequence[float], labels: Sequence[bool | int]) -> IsotonicCalibrator:
    """Fit a monotone probability calibrator with pooled adjacent violators."""
    if len(probabilities) != len(labels) or len(probabilities) < 4:
        return IsotonicCalibrator.identity()
    pairs = sorted((min(1.0, max(0.0, float(p))), 1.0 if bool(y) else 0.0)
                   for p, y in zip(probabilities, labels))
    if any(not math.isfinite(probability) for probability, _ in pairs):
        raise ValueError("probabilités non finies")
    # Equal raw probabilities must receive one calibrated value. Aggregate them
    # before PAV; otherwise duplicate upper bounds can make bisect choose an
    # arbitrary sub-block for the same probability.
    grouped: list[dict[str, float]] = []
    for probability, target in pairs:
        if grouped and abs(grouped[-1]["hi"] - probability) <= _EPS:
            grouped[-1]["sum"] += target
            grouped[-1]["weight"] += 1.0
        else:
            grouped.append({"lo": probability, "hi": probability, "sum": target, "weight": 1.0})
    blocks: list[dict[str, float]] = []
    for block in grouped:
        blocks.append(dict(block))
        while len(blocks) >= 2:
            left, right = blocks[-2], blocks[-1]
            left_mean = left["sum"] / left["weight"]
            right_mean = right["sum"] / right["weight"]
            if left_mean <= right_mean + _EPS:
                break
            blocks[-2:] = [{
                "lo": left["lo"], "hi": right["hi"],
                "sum": left["sum"] + right["sum"],
                "weight": left["weight"] + right["weight"],
            }]
    return IsotonicCalibrator(
        tuple(block["hi"] for block in blocks),
        tuple(block["sum"] / block["weight"] for block in blocks),
    )


def brier_score(probabilities: Sequence[float], labels: Sequence[bool | int]) -> float:
    if len(probabilities) != len(labels) or not probabilities:
        raise ValueError("probabilités/labels invalides")
    return sum((float(p) - (1.0 if bool(y) else 0.0)) ** 2
               for p, y in zip(probabilities, labels)) / len(probabilities)


def reliability_curve(
    probabilities: Sequence[float], labels: Sequence[bool | int], *, bins: int = 10,
) -> list[dict[str, float | int]]:
    if len(probabilities) != len(labels) or not probabilities or not 2 <= bins <= 50:
        raise ValueError("courbe de calibration invalide")
    buckets: list[list[tuple[float, float]]] = [[] for _ in range(bins)]
    for probability, label in zip(probabilities, labels):
        p = min(1.0, max(0.0, float(probability)))
        index = min(bins - 1, int(p * bins))
        buckets[index].append((p, 1.0 if bool(label) else 0.0))
    rows = []
    for index, bucket in enumerate(buckets):
        if not bucket:
            continue
        rows.append({
            "bin": index,
            "count": len(bucket),
            "mean_probability": sum(p for p, _ in bucket) / len(bucket),
            "success_rate": sum(y for _, y in bucket) / len(bucket),
        })
    return rows


def expected_calibration_error(
    probabilities: Sequence[float], labels: Sequence[bool | int], *, bins: int = 10,
) -> float:
    curve = reliability_curve(probabilities, labels, bins=bins)
    total = sum(int(row["count"]) for row in curve)
    return sum(
        int(row["count"]) / total
        * abs(float(row["mean_probability"]) - float(row["success_rate"]))
        for row in curve
    )


def macro_f1(actual: Sequence[str], predicted: Sequence[str]) -> float:
    if len(actual) != len(predicted) or not actual:
        raise ValueError("labels invalides")
    labels = sorted(set(actual) | set(predicted))
    f1s = []
    for label in labels:
        tp = sum(a == label and p == label for a, p in zip(actual, predicted))
        fp = sum(a != label and p == label for a, p in zip(actual, predicted))
        fn = sum(a == label and p != label for a, p in zip(actual, predicted))
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * precision * recall / (precision + recall) if precision + recall else 0.0)
    return sum(f1s) / len(f1s)
