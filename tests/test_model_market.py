import tempfile
import unittest
from contextlib import closing
from datetime import date
from pathlib import Path

from history.store import HistoryStore
from model.market import market_prices


class MarketCutoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = HistoryStore(Path(tmp.name) / "history.sqlite3")
        self.addCleanup(self.store.close)

    def add_market(self, match_id, start, draft_end, points):
        market = str(match_id * 100)
        event = str(match_id * 100 + 1)
        self.store.save_day("matches", date(2026, 12, 1), [{
            "match_id": match_id, "start_time": start, "end_time_estimate": start + 1200,
            "draft_completed_at": draft_end,
        }], start + 9999)
        self.store.save_day("events", date(2026, 12, 1), [{
            "event_id": event, "start_time": start,
        }], start + 9999)
        self.store.save_links([{
            "match_id": match_id, "event_id": event, "market_id": market, "map_number": 1,
            "radiant_token_id": "801", "dire_token_id": "802",
        }])
        self.store.save_price_window(market, start - 1800, start + 1800, points, start + 10000)

    def test_exact_cutoff_excludes_later_prices_and_preserves_quote_times(self):
        self.add_market(120, 10_000, 10_100, {
            "801": [(10_070, 0.62), (10_101, 0.99)],
            "802": [(10_061, 0.33), (10_105, 0.01)],
        })
        quote = market_prices(self.store.db, {120})[120]
        self.assertEqual(quote["cohort"], "draft_cutoff")
        self.assertEqual((quote["radiant_observed_at"], quote["dire_observed_at"]), (10_070, 10_061))
        self.assertAlmostEqual(quote["probability"], 0.62 / 0.95)

    def test_start_proxy_is_a_separate_cohort(self):
        self.add_market(121, 10_000, None, {
            "801": [(9_995, 0.575), (10_040, 0.995)],
            "802": [(9_989, 0.425), (10_040, 0.005)],
        })
        quote = market_prices(self.store.db, {121})[121]
        self.assertEqual(quote["cohort"], "start_time_proxy")
        self.assertEqual(quote["cutoff"], 10_000)
        self.assertAlmostEqual(quote["probability"], 0.575)
        self.assertEqual(market_prices(self.store.db, {122}), {})

    def test_invalid_last_pick_cannot_select_a_quote_after_the_map(self):
        for invalid in (True, 11_201):
            with self.subTest(invalid=invalid):
                self.add_market(121, 10_000, invalid, {
                    "801": [(9_995, 0.6), (11_199, 1.0)],
                    "802": [(9_989, 0.4), (11_200, 0.0)],
                })
                quote = market_prices(self.store.db, {121})[121]
                self.assertEqual((quote["cohort"], quote["probability"]), ("start_time_proxy", 0.6))

    def test_missing_stale_or_zero_pair_does_not_create_probability(self):
        for points in (
            {"801": [(9_999, 0.9)], "802": [(9_399, 0.1)]},
            {"801": [(9_999, 0.9)], "802": [(9_930, 0.1)]},
            {"801": [(9_999, 0.9)], "802": [(10_001, 0.1)]},
            {"801": [(9_999, 0)], "802": [(9_999, 0)]},
        ):
            with self.subTest(points=points), closing(HistoryStore(":memory:")) as isolated:
                original = self.store
                self.store = isolated
                try:
                    self.add_market(122, 10_000, None, points)
                    self.assertEqual(market_prices(self.store.db, {122}), {})
                finally:
                    self.store = original


if __name__ == "__main__":
    unittest.main()
