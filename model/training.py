"""Chronological model fitting, calibration, and out-of-fold evaluation."""

from collections import defaultdict
from collections.abc import Sequence
from math import fsum, log

import numpy as np
from scipy.special import expit
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler


DAY = 86400
HISTORY_DAYS = 365
WARMUP_DAYS = 45
FIRST_TEST_DAY = 150
WINDOW_DAYS = 30
REGULARIZATION_C = 1.0
MIN_CALIBRATION_CLASS_N = 5
MIN_STAR_BAND_N = 40


def _utc_day(timestamp: int) -> int:
    return timestamp - timestamp % DAY


def _prediction_time(row: dict) -> int:
    return row.get("prediction_time", row["start_time"])


def _fit_rows(rows: list[dict], start: int, end: int) -> list[dict]:
    return [row for row in rows if start <= _prediction_time(row) < end and row["available_at"] < end]


def _matrix(rows: list[dict], feature_names: Sequence[str]) -> np.ndarray:
    return np.array([[row["features"][name] for name in feature_names] for row in rows], dtype=float)


def _logistic() -> LogisticRegression:
    return LogisticRegression(C=REGULARIZATION_C, solver="lbfgs", max_iter=500, tol=1e-8)


def _calibrate(scores: np.ndarray, outcomes: np.ndarray) -> dict:
    n = len(outcomes)
    wins = int(outcomes.sum())
    identity = {"slope": 1.0, "intercept": 0.0, "n": n}
    if min(wins, n - wins) < MIN_CALIBRATION_CLASS_N:
        return {**identity, "method": "identity_insufficient_classes"}
    constant = {"slope": 0.0, "intercept": log(wins / (n - wins)), "method": "platt_constant", "n": n}
    if np.ptp(scores) <= 1e-12:
        return constant

    fit = _logistic().fit(scores.reshape(-1, 1), outcomes)
    slope = float(fit.coef_[0, 0])
    if slope <= 0.0:
        # With a nonnegative slope constraint, this optimum lies on the boundary.
        return constant
    return {"slope": slope, "intercept": float(fit.intercept_[0]), "method": "platt", "n": n}


def _fit_model(train: list[dict], calibration: list[dict], feature_names: Sequence[str]) -> dict:
    train_outcomes = np.array([row["outcome"] for row in train], dtype=int)
    wins = int(train_outcomes.sum())
    if 0 < wins < len(train):
        scaler = StandardScaler()
        standardized = scaler.fit_transform(_matrix(train, feature_names))
        fit = _logistic().fit(standardized, train_outcomes)
        raw_weights = fit.coef_[0] / scaler.scale_
        raw_intercept = float(fit.intercept_[0] - scaler.mean_ @ raw_weights)
    else:
        raw_weights = np.zeros(len(feature_names))
        raw_intercept = log((wins + 0.5) / (len(train) - wins + 0.5))

    calibration_outcomes = np.array([row["outcome"] for row in calibration], dtype=int)
    scores = _matrix(calibration, feature_names) @ raw_weights + raw_intercept if calibration else np.empty(0)
    adjustment = _calibrate(scores, calibration_outcomes)
    slope = adjustment["slope"]
    return {
        "feature_names": list(feature_names),
        "weights": dict(zip(feature_names, (raw_weights * slope).tolist())),
        "intercept": raw_intercept * slope + adjustment["intercept"],
        "raw_weights": dict(zip(feature_names, raw_weights.tolist())),
        "raw_intercept": raw_intercept,
        "calibration": adjustment,
    }


def predict_probability(model: dict, features: dict[str, float]) -> float:
    """Evaluate the exported calibrated model directly in original feature units."""
    logit = model["intercept"] + fsum(weight * features[name] for name, weight in model["weights"].items())
    return float(expit(logit))


def _fit_periods(rows: list[dict], feature_sets: dict, train_start: int, calibration_start: int, cutoff: int) -> tuple[dict, dict]:
    train = _fit_rows(rows, train_start, calibration_start)
    calibration = _fit_rows(rows, calibration_start, cutoff)
    models = {name: _fit_model(train, calibration, names) for name, names in feature_sets.items()}
    return models, {
        "train_start": train_start,
        "train_end": calibration_start,
        "calibration_start": calibration_start,
        "calibration_end": cutoff,
        "train_n": len(train),
        "calibration_n": len(calibration),
    }


def walk_forward(rows: list[dict], feature_sets: dict) -> tuple[list[dict], list[dict]]:
    """Score expanding folds using UTC dates and only labels known at each fit cutoff."""
    ordered = sorted(rows, key=lambda row: (_prediction_time(row), row["match_id"]))
    if not ordered:
        return [], []

    last_day = _utc_day(_prediction_time(ordered[-1]))
    first_day = max(_utc_day(_prediction_time(ordered[0])), last_day - (HISTORY_DAYS - 1) * DAY)
    test_window = WINDOW_DAYS * DAY
    train_start = first_day + WARMUP_DAYS * DAY
    first_test = first_day + FIRST_TEST_DAY * DAY
    predictions, folds = [], []
    for fold, test_start in enumerate(range(first_test, last_day + DAY, test_window), start=1):
        test_end = test_start + test_window
        test = [row for row in ordered if test_start <= _prediction_time(row) < test_end]
        if not test:
            continue
        models, fit_periods = _fit_periods(ordered, feature_sets, train_start, test_start - test_window, test_start)
        folds.append({
            "fold": fold, **fit_periods, "test_start": test_start, "test_end": test_end, "test_n": len(test),
            "calibration_methods": {name: model["calibration"]["method"] for name, model in models.items()},
        })
        for row in test:
            predictions.append({
                "match_id": row["match_id"],
                "start_time": row["start_time"],
                "prediction_time": _prediction_time(row),
                "available_at": row["available_at"],
                "series_key": row["series_key"],
                "outcome": row["outcome"],
                "fold": fold,
                **{name: predict_probability(model, row["features"]) for name, model in models.items()},
            })
    return predictions, folds


def fit_deployment(rows: list[dict], feature_sets: dict, as_of: int) -> dict:
    """Fit with recent calibration and strictly earlier eligible training labels."""
    cutoff_day = _utc_day(as_of)
    first_day = cutoff_day - HISTORY_DAYS * DAY
    if rows:
        first_day = max(first_day, _utc_day(min(map(_prediction_time, rows))))
    calibration_start = cutoff_day - WINDOW_DAYS * DAY
    train_start = min(first_day + WARMUP_DAYS * DAY, calibration_start)
    models, fit_periods = _fit_periods(rows, feature_sets, train_start, calibration_start, as_of)
    return {name: {**model, **fit_periods} for name, model in models.items()}


def _binary_arrays(outcomes: Sequence[int], probabilities: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    actual = np.asarray(outcomes)
    predicted = np.asarray(probabilities, dtype=float)
    if actual.ndim != 1 or actual.shape != predicted.shape:
        raise ValueError("Outcomes and probabilities must be paired one-dimensional sequences")
    if not np.all(np.isin(actual, (0, 1))):
        raise ValueError("Outcomes must be binary")
    if not np.all((0 <= predicted) & (predicted <= 1)):
        raise ValueError("Probabilities must be in [0, 1]")
    return actual, predicted


def metrics(outcomes: Sequence[int], probabilities: Sequence[float]) -> dict:
    actual, predicted = _binary_arrays(outcomes, probabilities)
    n = len(actual)
    if not n:
        return {"n": 0, "accuracy": None, "brier": None, "log_loss": None}
    observed_probability = np.where(actual == 1, predicted, 1.0 - predicted)
    return {
        "n": n,
        "accuracy": float(np.mean((predicted >= 0.5) == actual)),
        "brier": float(np.mean((predicted - actual) ** 2)),
        "log_loss": float(-np.mean(np.log(np.maximum(observed_probability, np.finfo(float).eps)))),
    }


def calibration_bins(outcomes: Sequence[int], probabilities: Sequence[float]) -> list[dict]:
    actual, predicted = _binary_arrays(outcomes, probabilities)
    boundaries = [index / 10 for index in range(11)]
    membership = np.searchsorted(boundaries[1:-1], predicted, side="right")
    bins = []
    for index, (lower, upper) in enumerate(zip(boundaries, boundaries[1:])):
        mask = membership == index
        n = int(mask.sum())
        bins.append({
            "lower": lower,
            "upper": upper,
            "n": n,
            "mean_probability": float(predicted[mask].mean()) if n else None,
            "win_rate": float(actual[mask].mean()) if n else None,
        })
    return bins


def star_profile(predictions: list[dict]) -> dict:
    """Choose equal-coverage confidence bands from model A's out-of-fold confidences."""
    outcomes, probabilities = _binary_arrays(
        [row["outcome"] for row in predictions], [row["players_draft"] for row in predictions]
    )
    confidence = np.maximum(probabilities, 1.0 - probabilities)
    if predictions:
        cutoffs = np.quantile(confidence, [0.2, 0.4, 0.6, 0.8], method="inverted_cdf").tolist()
        thresholds = sorted({0.5, *cutoffs})
        # Fill repeated quantile boundaries inside the widest gaps, keeping ties together.
        while len(thresholds) < 5:
            lower, upper = max(zip(thresholds, [*thresholds[1:], 1.0]), key=lambda bounds: bounds[1] - bounds[0])
            thresholds = sorted([*thresholds, (lower + upper) / 2])
    else:
        thresholds = [0.5, 0.6, 0.7, 0.8, 0.9]

    membership = np.searchsorted(thresholds[1:], confidence, side="right")
    correct = (probabilities >= 0.5) == outcomes
    bands = []
    for index, (lower, upper) in enumerate(zip(thresholds, [*thresholds[1:], 1.0])):
        mask = membership == index
        n = int(mask.sum())
        bands.append({
            "stars": index + 1,
            "lower": lower,
            "upper": upper,
            "n": n,
            "accuracy": float(correct[mask].mean()) if n else None,
            "low_sample": n < MIN_STAR_BAND_N,
        })
    return {"thresholds": thresholds, "bands": bands}


def paired_brier_interval(predictions: list[dict], first: str, second: str) -> dict:
    """Estimate first minus second Brier loss with a paired series bootstrap."""
    groups = defaultdict(list)
    for row in predictions:
        outcome = row["outcome"]
        difference = (row[first] - outcome) ** 2 - (row[second] - outcome) ** 2
        groups[row["series_key"]].append(difference)

    n = len(predictions)
    series_n = len(groups)
    totals = np.array([fsum(group) for group in groups.values()])
    sizes = np.array([len(group) for group in groups.values()])
    result = {
        "difference": float(totals.sum() / n) if n else None,
        "lower": None,
        "upper": None,
        "n": n,
        "series_n": series_n,
    }
    if series_n < 2:
        return result

    rng = np.random.default_rng(42)
    draws = np.empty(2000)
    batch_size = max(1, 1_000_000 // series_n)
    for start in range(0, len(draws), batch_size):
        stop = min(start + batch_size, len(draws))
        sample = rng.integers(series_n, size=(stop - start, series_n))
        draws[start:stop] = totals[sample].sum(axis=1) / sizes[sample].sum(axis=1)
    lower, upper = np.quantile(draws, [0.025, 0.975]).tolist()
    return {**result, "lower": lower, "upper": upper}
