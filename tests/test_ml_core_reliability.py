from __future__ import annotations

import json
import math

import pytest

from eval.ml_core import (
    BinaryLogisticModel, IsotonicCalibrator, SoftmaxModel, Standardizer,
    fit_binary_logistic, fit_isotonic, fit_softmax,
)


def test_standardizer_rejects_non_finite_and_roundtrips() -> None:
    with pytest.raises(ValueError, match="non finies"):
        Standardizer.fit([[1.0], [math.inf]])
    scaler = Standardizer.fit([[1.0, 4.0], [3.0, 4.0]])
    restored = Standardizer.from_dict(json.loads(json.dumps(scaler.as_dict())))
    assert restored.transform([2.0, 4.0]) == pytest.approx([0.0, 0.0])


def test_binary_logistic_learns_separable_signal_and_roundtrips() -> None:
    rows = [[float(i)] for i in range(-10, 11)]
    labels = [i > 0 for i in range(-10, 11)]
    model = fit_binary_logistic(rows, labels, feature_names=["x"])
    assert model.predict_proba_vector([-5]) < 0.2
    assert model.predict_proba_vector([5]) > 0.8
    restored = BinaryLogisticModel.from_dict(json.loads(json.dumps(model.as_dict())))
    assert restored.predict_proba_vector([2]) == pytest.approx(model.predict_proba_vector([2]))


def test_softmax_probabilities_sum_to_one_and_roundtrip() -> None:
    rows = [[-3.0], [-2.0], [-1.0], [1.0], [2.0], [3.0], [8.0], [9.0], [10.0]]
    labels = ["left", "left", "left", "mid", "mid", "mid", "right", "right", "right"]
    model = fit_softmax(rows, labels, feature_names=["x"])
    probs = model.predict_proba_vector([9.0])
    assert sum(probs.values()) == pytest.approx(1.0)
    assert max(probs, key=probs.get) == "right"
    restored = SoftmaxModel.from_dict(json.loads(json.dumps(model.as_dict())))
    assert restored.predict_proba_vector([-2]) == pytest.approx(model.predict_proba_vector([-2]))


def test_isotonic_groups_duplicate_probabilities_and_is_monotone() -> None:
    calibrator = fit_isotonic(
        [0.1, 0.1, 0.2, 0.3, 0.4, 0.8, 0.8, 0.9],
        [False, True, True, False, True, True, False, True],
    )
    assert len(calibrator.upper_bounds) == len(set(calibrator.upper_bounds))
    predictions = [calibrator.predict(i / 100) for i in range(101)]
    assert all(a <= b + 1e-12 for a, b in zip(predictions, predictions[1:]))
    restored = IsotonicCalibrator.from_dict(json.loads(json.dumps(calibrator.as_dict())))
    assert restored.predict(0.8) == pytest.approx(calibrator.predict(0.8))


def test_model_deserialization_rejects_invalid_scaler_width() -> None:
    with pytest.raises(ValueError):
        BinaryLogisticModel.from_dict({
            "kind": "binary_logistic_v1", "feature_names": ["a"], "weights": [1],
            "intercept": 0, "standardizer": {"means": [0, 1], "scales": [1, 1]},
        })
