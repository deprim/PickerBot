import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date
from email.message import Message
from types import SimpleNamespace
from urllib.error import HTTPError
from unittest.mock import patch

from history.collect import collect_catalogs, collect_day, collect_price_window, enrich_roles
from history.providers import JsonClient, OpenDota, Polymarket, ProviderError, RequestBudgetExceeded
from history.store import HistoryStore
from test_history_domain import event_row, match_row


class Reply:
    def __init__(self, content, headers=None):
        self.content = content.encode()
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size):
        return self.content[:size]


class ProviderTests(unittest.TestCase):
    def test_limit_with_retry_after_recovers(self):
        calls = 0
        waits = []

        def upstream(request, *, timeout):
            nonlocal calls
            calls += 1
            if calls == 1:
                headers = Message()
                headers["Retry-After"] = "2"
                raise HTTPError(request.full_url, 429, "", headers, None)
            return Reply('{"rows": []}')

        client = JsonClient("https://example.test", "Test", min_interval=0, max_requests=2,
                            connect=upstream, sleep=waits.append)
        self.assertEqual(client.get("/history"), {"rows": []})
        self.assertEqual(waits, [2])
        with self.assertRaises(RequestBudgetExceeded):
            client.get("/history")

    def test_daily_upstream_limit_prevents_repeated_requests(self):
        calls = []

        def upstream(request, *, timeout):
            calls.append(request)
            return Reply("[]", {"X-Rate-Limit-Remaining-Day": "0"})

        client = JsonClient("https://example.test", "Test", min_interval=0, max_requests=20,
                            connect=upstream)
        self.assertEqual(client.get("/history"), [])
        with self.assertRaises(RequestBudgetExceeded):
            client.get("/history")
        self.assertEqual(len(calls), 1)

    def test_opendota_keyset_keeps_matches_with_identical_start_times(self):
        records = [match_row(120), match_row(121), match_row(122)]
        client = StubClient([{"rows": records[:2]}, {"rows": records[2:]}])
        provider = OpenDota(client, page_size=2)
        result = list(provider.matches(date(2027, 1, 15)))
        self.assertEqual([r["match_id"] for r in result], [120, 121, 122])
        self.assertIn("(1800000000, 121)", client.queries[1]["sql"])

    def test_role_evidence_keeps_zero_last_hits_at_ten(self):
        client = StubClient([{"rows": [
            {"match_id": 120, "player_slot": 4, "last_hits_at_10": 0},
            {"match_id": 120, "player_slot": 3, "last_hits_at_10": None},
        ]}])
        self.assertEqual(OpenDota(client).role_evidence([120]), {(120, 4): 0, (120, 3): None})
        self.assertIn("array_position(p.times, 600)", client.queries[0]["sql"])

    def test_gamma_keyset_keeps_distinct_events(self):
        gamma = StubClient([{"events": [event_row()], "next_cursor": "continued"},
                            {"events": [event_row("31")]}])
        provider = Polymarket(gamma, StubClient([]))
        self.assertEqual([e["event_id"] for e in provider.events(date(2027, 1, 15))], ["30", "31"])
        self.assertEqual(gamma.queries[1]["after_cursor"], "continued")

    def test_price_points_do_not_snap_forward_or_use_out_of_range_prices(self):
        clob = StubClient([{"history": [
            {"t": 1000, "p": 0.22}, {"t": 1100, "p": 0.35}, {"t": 1200, "p": 0.45},
            {"t": 1400, "p": 0.99}, {"t": 1150, "p": 1.5},
        ]}])
        provider = Polymarket(StubClient([]), clob)
        self.assertEqual(provider.prices("800", 1050, 1200), [(1100, 0.35), (1200, 0.45)])


class StubClient:
    def __init__(self, replies):
        self.replies = iter(replies)
        self.queries = []

    def get(self, path, params=None):
        self.queries.append(params)
        return next(self.replies)


class StoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = tmp.name + "/checkpoint.sqlite3"
        self.store = HistoryStore(self.path)
        self.addCleanup(self.store.close)

    def test_failed_day_is_retried_without_duplicate_matches(self):
        day = date(2027, 1, 15)
        valid = list(OpenDota(StubClient([{"rows": [match_row()]}])).matches(day))

        def interrupted(_day):
            yield valid[0]
            raise ProviderError("late page failed")

        with self.assertRaises(ProviderError):
            collect_day(self.store, "matches", day, interrupted, 1)
        self.assertEqual(self.store.matches(), [])
        self.assertEqual(self.store.pending_days("matches", day, 1, 0, 5), [day])
        collect_day(self.store, "matches", day, lambda _: iter(valid), 1_800_172_800)
        self.assertEqual(self.store.pending_days("matches", day, 1, 0, 5), [])
        collect_day(self.store, "matches", day, lambda _: iter(valid), 1_800_172_801)
        self.assertEqual(len(self.store.matches()), 1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM coverage").fetchone()[0], 1)

    def test_open_day_is_always_refreshed_and_archive_resume_skips_closed_days(self):
        old = date(2027, 1, 13)
        today = date(2027, 1, 15)
        self.store.save_day("events", old, [], 1_800_172_800)
        self.store.save_day("events", today, [], 1_800_172_800)
        self.assertEqual(self.store.pending_days("events", today, 3, 1, 5),
                         [today, date(2027, 1, 14)])

    def test_day_fetched_before_its_end_is_not_a_final_checkpoint(self):
        provisional = date(2027, 1, 15)
        self.store.save_day("matches", provisional, [], 1_800_000_000)
        self.assertIn(provisional, self.store.pending_days("matches", date(2027, 1, 20), 8, 1, 8))

    def test_single_catalog_error_does_not_starve_older_dates(self):
        today = date(2027, 1, 15)
        older = date(2027, 1, 14)

        def fail_for_one_day(day):
            if day == today:
                raise ProviderError("unusable page for current date")
            return []

        args = SimpleNamespace(lookback_days=2, refresh_days=0, max_days=2)
        with patch("history.collect.time.time", return_value=1_800_000_000):
            errors = collect_catalogs(self.store, today, args,
                                      SimpleNamespace(matches=fail_for_one_day),
                                      SimpleNamespace(events=lambda _: []))
        self.assertEqual(len(errors), 1)
        self.assertNotIn(older, self.store.pending_days("matches", today, 2, 0, 2))
        self.assertIn(today, self.store.pending_days("matches", today, 2, 0, 2))

    def test_empty_window_retries_after_a_day_with_a_bounded_attempt_count(self):
        self.store.save_price_window("30", 900, 1100, {"800": [(1000, 0.25)], "801": []}, 1500)
        self.assertFalse(self.store.price_window_due("30", 900, 1100, 1600))
        self.assertTrue(self.store.price_window_due("30", 900, 1100, 1500 + 86_400))
        self.store.save_price_window("30", 900, 1100, {"800": [(1000, 0.25)], "801": []}, 1500 + 86_400)
        self.assertFalse(self.store.price_window_due("30", 900, 1100, 1500 + 86_400 * 2))

    def test_legacy_roles_are_enriched_by_match_and_slot_and_then_skipped(self):
        day = date(2027, 1, 15)
        row = OpenDota(StubClient([{"rows": [match_row()]}])).matches(day)
        records = list(row)
        for player in records[0]["players"]:
            player.pop("last_hits_at_10", None)
        self.store.save_day("matches", day, records, 1_800_172_800)
        client = StubClient([{"rows": [{"match_id": 120, "player_slot": 4, "last_hits_at_10": 0}]}])
        self.assertEqual(enrich_roles(self.store, OpenDota(client)), [])
        self.assertEqual(enrich_roles(self.store, OpenDota(client)), [])
        players = self.store.matches()[0]["players"]
        self.assertEqual(players[4]["last_hits_at_10"], 0)
        self.assertIsNone(players[3]["last_hits_at_10"])
        self.assertEqual(len(client.queries), 1)

    def test_half_fetched_price_window_is_retried_atomically(self):
        link = {"match_id": 120, "market_id": "30", "radiant_token_id": "800", "dire_token_id": "801"}
        replies = {"800": [(1000, 0.25)], "801": [(1000, 0.75)]}

        def fails_on_dire(token, window_start, window_end):
            if token == "801":
                raise ProviderError("dire temporarily unavailable")
            return replies[token]

        with self.assertRaises(ProviderError):
            collect_price_window(self.store, link, 900, 1100, fails_on_dire, 1001)
        self.assertTrue(self.store.price_window_due("30", 900, 1100, 1001))
        collect_price_window(self.store, link, 900, 1100, lambda token, *_: replies[token], 1002)
        self.assertFalse(self.store.price_window_due("30", 900, 1100, 1002))
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(
                db.execute("SELECT token_id,observed_at,probability FROM price_points ORDER BY token_id").fetchall(),
                [("800", 1000, 0.25), ("801", 1000, 0.75)],
            )


if __name__ == "__main__":
    unittest.main()
