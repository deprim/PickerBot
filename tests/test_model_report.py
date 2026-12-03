import unittest

from model.report import summarize


class ModelReportTests(unittest.TestCase):
    def test_draft_added_to_glicko_is_a_separate_paired_diagnostic(self):
        rows = [
            {"match_id": 1, "start_time": 10, "outcome": 1, "series_key": "s1",
             "players_draft": 0.8, "draft_only": 0.6, "team_baseline": 0.7,
             "team_plus_draft": 0.9},
            {"match_id": 2, "start_time": 20, "outcome": 0, "series_key": "s2",
             "players_draft": 0.2, "draft_only": 0.6, "team_baseline": 0.3,
             "team_plus_draft": 0.1},
        ]
        report = summarize(rows, [], {
            1: {"probability": 0.8, "cohort": "draft_cutoff"},
            2: {"probability": 0.4, "cohort": "start_time_proxy"},
        })
        evidence = report["draft_ablation"]
        self.assertAlmostEqual(evidence["metrics"]["brier"], 0.01)
        self.assertAlmostEqual(evidence["brier_vs_team"]["difference"], -0.08)
        self.assertNotIn("team_plus_draft", report["overall"]["metrics"])
        for cohort in report["market"].values():
            self.assertEqual({row["n"] for row in cohort["metrics"].values()}, {1})


if __name__ == "__main__":
    unittest.main()
