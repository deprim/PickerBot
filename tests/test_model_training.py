import json
import math
import unittest

from model.training import (
    calibration_bins,
    fit_deployment,
    metrics,
    paired_brier_interval,
    predict_probability,
    star_profile,
    walk_forward,
)


DAY = 86400
ORIGIN = 1_800_057_600
FEATURES = {
    "players_draft": ("draft", "player"),
    "draft_only": ("draft",),
    "team_baseline": ("team",),
}


def sample_row(day, *, available_at=None, outcome=None):
    start = ORIGIN + day * DAY + 100
    outcome = day % 2 if outcome is None else outcome
    return {
        "match_id": day,
        "start_time": start,
        "available_at": start + 3600 if available_at is None else available_at,
        "series_key": f"series-{day // 2}",
        "outcome": outcome,
        "features": {
            "draft": 20.0 + 2.0 * (day % 2) + day / 1000,
            "player": float(day % 5),
            "team": float(day % 3),
            "unused": 1e6 * outcome,
        },
    }


class WalkForwardTests(unittest.TestCase):
    def test_verified_prediction_time_can_fall_before_the_first_test_day(self):
        rows = [sample_row(day) for day in range(182)]
        rows[150]["prediction_time"] = ORIGIN + 150 * DAY - 1
        predictions, folds = walk_forward(rows, FEATURES)
        first = [row for row in predictions if row["fold"] == 1]
        self.assertEqual(first[0]["match_id"], 151)
        self.assertEqual(folds[0]["test_n"], 29)

    def test_strict_label_availability_and_calendar_boundaries(self):
        train_end = ORIGIN + 120 * DAY
        calibration_end = ORIGIN + 150 * DAY
        rows = [sample_row(day) for day in range(182)]
        rows[119]["available_at"] = train_end
        rows[149]["available_at"] = calibration_end

        predictions, folds = walk_forward(list(reversed(rows)), FEATURES)

        self.assertEqual(set(folds[0]["calibration_methods"]), set(FEATURES))
        self.assertEqual({key: value for key, value in folds[0].items() if key != "calibration_methods"}, {
            "fold": 1,
            "train_start": ORIGIN + 45 * DAY,
            "train_end": train_end,
            "calibration_start": train_end,
            "calibration_end": calibration_end,
            "test_start": calibration_end,
            "test_end": ORIGIN + 180 * DAY,
            "train_n": 74,
            "calibration_n": 29,
            "test_n": 30,
        })
        self.assertEqual([row["match_id"] for row in predictions if row["fold"] == 1], list(range(150, 180)))
        self.assertEqual(folds[1]["train_n"], 104)
        self.assertEqual(predictions[0]["series_key"], "series-75")

    def test_fold_prediction_does_not_fit_embargoed_or_test_labels(self):
        boundary = ORIGIN + 150 * DAY
        rows = [sample_row(day) for day in range(180)]
        rows[149]["available_at"] = boundary
        mutated = [dict(row, outcome=1 - row["outcome"]) if row["match_id"] >= 149 else row for row in rows]
        first, _ = walk_forward(rows, FEATURES)
        second, _ = walk_forward(mutated, FEATURES)
        self.assertEqual(
            [{name: row[name] for name in FEATURES} for row in first],
            [{name: row[name] for name in FEATURES} for row in second],
        )
        self.assertNotEqual(first[0]["outcome"], second[0]["outcome"])


class DeploymentTests(unittest.TestCase):
    def test_constant_logits_are_calibrated_to_independent_prevalence(self):
        rows = [sample_row(day, outcome=int(day < 140) if day >= 120 else None) for day in range(150)]
        for row in rows:
            row["features"] = {name: 0.0 for name in ("draft", "player", "team")}
        models = fit_deployment(rows, FEATURES, ORIGIN + 150 * DAY)
        for model in models.values():
            self.assertEqual(model["calibration"]["method"], "platt_constant")
            self.assertAlmostEqual(predict_probability(model, rows[0]["features"]), 2 / 3)

    def test_export_replays_oof_probability_and_restricts_features(self):
        rows = [sample_row(day) for day in range(180)]
        predictions, _ = walk_forward(rows, FEATURES)
        deployed = json.loads(json.dumps(fit_deployment(rows, FEATURES, ORIGIN + 150 * DAY)))
        features = rows[150]["features"]

        for name, names in FEATURES.items():
            fit = deployed[name]
            self.assertEqual(fit["feature_names"], list(names))
            self.assertEqual(set(fit["weights"]), set(names))
            probability = predict_probability(fit, features)
            self.assertAlmostEqual(probability, predictions[0][name], places=12)
            self.assertEqual(probability, predict_probability(fit, {item: features[item] for item in names}))
            raw_logit = fit["raw_intercept"] + sum(fit["raw_weights"][item] * features[item] for item in names)
            calibration = fit["calibration"]
            self.assertGreaterEqual(calibration["slope"], 0)
            logit = calibration["intercept"] + calibration["slope"] * raw_logit
            self.assertAlmostEqual(probability, 1 / (1 + math.exp(-logit)), places=12)
        self.assertEqual(deployed["players_draft"]["calibration"]["method"], "platt")

    def test_deployment_disables_platt_fit_on_one_calibration_class(self):
        rows = [sample_row(day, outcome=1 if day >= 120 else None) for day in range(151)]
        deployed = fit_deployment(rows, FEATURES, ORIGIN + 150 * DAY)
        for model in deployed.values():
            self.assertEqual(model["calibration"]["slope"], 1.0)
            self.assertEqual(model["calibration"]["intercept"], 0.0)
            self.assertEqual(model["calibration"]["method"], "identity_insufficient_classes")
            self.assertEqual(model["intercept"], model["raw_intercept"])
            self.assertEqual(model["weights"], model["raw_weights"])


class ScoreTests(unittest.TestCase):
    def test_binary_metrics_have_known_values(self):
        score = metrics([1, 0, 0, 1], [0.8, 0.2, 0.9, 0.4])
        self.assertEqual(score["n"], 4)
        self.assertEqual(score["accuracy"], 0.5)
        self.assertAlmostEqual(score["brier"], 0.3125)
        self.assertAlmostEqual(score["log_loss"], -math.log(0.8 * 0.8 * 0.1 * 0.4) / 4)
        self.assertEqual(metrics([], []), {"accuracy": None, "brier": None, "log_loss": None, "n": 0})

    def test_equal_width_bins_include_endpoints_and_show_empty_bins(self):
        bins = calibration_bins([0, 1, 1, 1, 0], [0.0, 0.1, 0.2, 0.99, 1.0])
        self.assertEqual(len(bins), 10)
        self.assertEqual(bins[0], {"lower": 0.0, "upper": 0.1, "n": 1, "mean_probability": 0.0, "win_rate": 0.0})
        self.assertEqual(bins[2]["n"], 1)
        self.assertEqual(bins[2]["win_rate"], 1.0)
        self.assertEqual(bins[4]["n"], 0)
        self.assertIsNone(bins[4]["mean_probability"])
        self.assertEqual(bins[-1]["n"], 2)
        self.assertEqual(bins[-1]["win_rate"], 0.5)

    def test_star_bands_keep_ties_and_report_thin_bands(self):
        predictions = [{"players_draft": 0.5, "outcome": 0}] * 55
        predictions += [{"players_draft": 0.85, "outcome": 1}] * 45
        profile = star_profile(predictions)
        thresholds = profile["thresholds"]
        bands = profile["bands"]
        self.assertEqual(thresholds[0], 0.5)
        self.assertTrue(all(left < right for left, right in zip(thresholds, thresholds[1:])))
        self.assertEqual(sum(band["n"] for band in bands), 100)
        self.assertEqual(sorted(band["n"] for band in bands), [0, 0, 0, 45, 55])
        self.assertEqual(bands[0]["accuracy"], 0.0)
        self.assertTrue(all(band["low_sample"] == (band["n"] < 40) for band in bands))

    def test_paired_brier_interval_resamples_entire_series(self):
        predictions = [
            {"series_key": "A", "outcome": 1, "players_draft": 1.0, "draft_only": 0.0},
            {"series_key": "A", "outcome": 0, "players_draft": 1.0, "draft_only": 0.0},
            {"series_key": "B", "outcome": 0, "players_draft": 1.0, "draft_only": 0.0},
        ]
        interval = paired_brier_interval(predictions, "players_draft", "draft_only")
        self.assertEqual(interval, {"difference": 1 / 3, "lower": 0.0, "upper": 1.0, "n": 3, "series_n": 2})
