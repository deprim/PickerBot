import json
import unittest

from history.domain import match_markets, parse_event, parse_match


def match_row(match_id=120, start=1_800_000_000, *, win=True, tier="professional"):
    players = [
        {"player_slot": index + side * 128, "account_id": 100 + side * 5 + index,
         "hero_id": 1 + side * 5 + index, "lane_role": 1 if index == 0 else None}
        for side in range(2) for index in range(5)
    ]
    return {
        "match_id": match_id, "start_time": start, "duration": 1200, "league_id": 10,
        "league_name": "DreamLeague Season 30", "league_tier": tier, "radiant_win": win,
        "game_mode": 2, "series_id": 41, "series_type": 1, "radiant_team_id": 20,
        "dire_team_id": 30, "radiant_team_name": "HULIGANI", "dire_team_name": "Aurora Gaming",
        "patch": "7.42", "players": players, "picks_bans": [
            {"order": index, "team": index // 5, "hero_id": index + 1, "is_pick": True}
            for index in range(10)
        ],
    }


def event_row(event_id="30", *, suffix="(BO3)", label="Game 1 Winner"):
    return {
        "id": event_id, "slug": "dota2-aur1-huliga-2027-01-15",
        "title": f"Dota 2: Aurora vs HULIGANI {suffix} - DreamLeague Group Stage",
        "startTime": "2027-01-15T08:00:00Z",
        "score": "000-000|0-2|Bo3",
        "markets": [
            {"id": f"{event_id}1", "slug": "dota2-aur1-huliga-2027-01-15-game1",
             "groupItemTitle": label, "sportsMarketType": "child_moneyline",
             "outcomes": '["Aurora","HULIGANI"]', "clobTokenIds": '["801","802"]'},
            {"id": f"{event_id}9", "groupItemTitle": "Match Winner", "sportsMarketType": "moneyline",
             "outcomes": '["Aurora","HULIGANI"]', "clobTokenIds": '["803","804"]'},
        ],
    }


class DraftTests(unittest.TestCase):
    def test_orders_picks_and_maps_numeric_sides(self):
        row = match_row()
        row["picks_bans"] = list(reversed(row["picks_bans"]))
        row["picks_bans"].append({"order": 10, "team": 1, "hero_id": 19, "is_pick": False})
        record = parse_match(row)
        self.assertEqual(record["draft"]["radiant"], [1, 2, 3, 4, 5])
        self.assertEqual(record["draft"]["dire"], [6, 7, 8, 9, 10])
        self.assertEqual(record["draft"]["actions"][-1]["is_pick"], False)
        self.assertEqual(record["players"][5]["side"], "dire")
        self.assertEqual(record["players"][0]["lane_role"], 1)
        self.assertEqual(record["end_time_estimate"], 1_800_001_200)
        self.assertIsNone(record["draft_completed_at"])

    def test_marks_anonymous_and_uses_player_heroes_when_pick_log_absent(self):
        row = match_row()
        row["picks_bans"] = None
        row["players"][2]["account_id"] = 4294967295
        record = parse_match(row)
        self.assertEqual(record["draft"]["source"], "players")
        self.assertEqual(record["draft"]["actions"], [])
        self.assertIsNone(record["players"][2]["account_id"])
        self.assertFalse(record["player_heroes_complete"])

    def test_conflicting_pick_log_does_not_produce_a_verified_draft(self):
        row = match_row()
        row["picks_bans"][0]["hero_id"] = 77
        record = parse_match(row)
        self.assertEqual(record["draft"]["source"], "conflict")
        self.assertFalse(record["player_heroes_complete"])
        self.assertEqual(record["draft"]["radiant"], [])

    def test_duplicate_roster_hero_is_incomplete_even_with_ten_accounts(self):
        row = match_row()
        row["players"][1]["hero_id"] = 1
        self.assertFalse(parse_match(row)["player_heroes_complete"])


class MatchingTests(unittest.TestCase):
    def test_reversed_sides_and_team_alias_match_exact_map(self):
        maps = [parse_match(match_row()), parse_match(match_row(121, 1_800_003_000))]
        market = parse_event(event_row())
        self.assertEqual(match_markets(maps, [market]), [
            {"match_id": 120, "event_id": "30", "market_id": "301", "map_number": 1,
             "radiant_token_id": "802", "dire_token_id": "801"},
        ])

    def test_does_not_use_series_moneyline_for_second_map(self):
        maps = [parse_match(match_row()), parse_match(match_row(121, 1_800_003_000))]
        row = event_row()
        row["markets"] = row["markets"][1:]
        self.assertEqual(match_markets(maps, [parse_event(row)]), [])

    def test_incomplete_or_ambiguous_series_is_skipped(self):
        maps = [parse_match(match_row()), parse_match(match_row(121, 1_800_003_000))]
        market = parse_event(event_row())
        self.assertEqual(match_markets(maps[:1], [market]), [])
        self.assertEqual(match_markets(maps, [market, parse_event(event_row("40"))]), [])
        another_series = [dict(record, match_id=record["match_id"] + 200, series_id=42) for record in maps]
        self.assertEqual(match_markets(maps + another_series, [market]), [])

    def test_conflicting_map_labels_are_ignored(self):
        self.assertEqual(
            [m["type"] for m in parse_event(event_row(label="Game 2 Winner"))["markets"]],
            ["moneyline"],
        )

    def test_missing_first_game_cannot_renumber_the_remaining_two(self):
        row = event_row()
        row["score"] = "000-000|2-1|Bo3"
        event = parse_event(row)
        remaining_maps = [
            parse_match(match_row(121, 1_800_003_000, win=False)),
            parse_match(match_row(122, 1_800_006_000, win=False)),
        ]
        self.assertEqual(match_markets(remaining_maps, [event]), [])

    def test_sweep_without_score_confirmation_has_no_map_market_links(self):
        row = event_row()
        row["score"] = None
        maps = [parse_match(match_row()), parse_match(match_row(121, 1_800_003_000))]
        self.assertEqual(match_markets(maps, [parse_event(row)]), [])

    def test_resolved_market_winner_disagreement_blocks_link(self):
        row = event_row()
        row["markets"][0].update(closed=True, outcomePrices='["1", "0"]')
        maps = [parse_match(match_row()), parse_match(match_row(121, 1_800_003_000))]
        self.assertEqual(match_markets(maps, [parse_event(row)]), [])

    def test_preserves_bo2_catalog_event_without_inventing_series_format(self):
        row = event_row(suffix="(BO2)")
        market = parse_event(row)
        self.assertEqual(market["best_of"], 2)
        self.assertEqual(market["markets"][0]["market_id"], "301")
        self.assertEqual(match_markets([parse_match(match_row())], [market]), [])

    def test_bo1_uses_only_an_explicit_single_map_moneyline(self):
        row = match_row()
        row.update(series_id=0, series_type=0)
        event = event_row(suffix="(BO1)")
        event["markets"] = event["markets"][1:]
        result = match_markets([parse_match(row)], [parse_event(event)])
        self.assertEqual([(link["match_id"], link["map_number"], link["market_id"]) for link in result],
                         [(120, 1, "309")])

    def test_market_uses_full_string_token_ids(self):
        row = event_row()
        token = "123456789" * 8
        row["markets"][0]["clobTokenIds"] = json.dumps([token, "12"])
        market = parse_event(row)["markets"][0]
        self.assertEqual(market["tokens"], [token, "12"])


if __name__ == "__main__":
    unittest.main()
