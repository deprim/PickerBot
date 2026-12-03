import copy
import json
import unittest

from model.features import FEATURE_LABELS, FEATURE_SETS, historical_rows
from model.glicko import Rating

DAY = 86400
START = 22500 * DAY
DAILY_CUTOFF = 3 * 3600 + 17 * 60


def match(match_id, start, *, win=True, patch="7.41", farm=True):
    roles = (1, 2, 3, 3, 1)
    farm_at_10 = (74, 62, 53, 12, 0)
    players = [
        {
            "side": side,
            "account_id": 100 + side_index * 5 + i,
            "hero_id": 1 + side_index * 5 + i,
            "lane_role": roles[i],
            "last_hits_at_10": farm_at_10[i] if farm else None,
        }
        for side_index, side in enumerate(("radiant", "dire"))
        for i in range(5)
    ]
    return {
        "match_id": match_id,
        "start_time": start,
        "end_time_estimate": start + 1800,
        "radiant_win": win,
        "league_id": 15,
        "series_id": 20,
        "patch": patch,
        "radiant_team_id": 20,
        "dire_team_id": 30,
        "draft": {"radiant": list(range(1, 6)), "dire": list(range(6, 11))},
        "players": players,
    }


class HistoricalFeatureTests(unittest.TestCase):
    def test_outcomes_enter_at_first_daily_cutoff_after_the_embargo(self):
        first = match(1, START + 4 * 3600)
        simultaneous = match(2, first["start_time"])
        after_embargo_before_cutoff = match(3, START + DAY + 5 * 3600)
        before_cutoff = match(4, START + 2 * DAY + DAILY_CUTOFF - 1)
        after_cutoff = match(5, START + 2 * DAY + DAILY_CUTOFF)
        rows, _ = historical_rows(
            [after_cutoff, simultaneous, after_embargo_before_cutoff, before_cutoff, first],
            START + 4 * DAY + DAILY_CUTOFF,
        )
        self.assertEqual([row["match_id"] for row in rows], [1, 2, 3, 4, 5])
        self.assertEqual(rows[0]["available_at"], first["end_time_estimate"] + DAY)
        self.assertEqual(rows[0]["series_key"], rows[1]["series_key"])
        self.assertEqual(rows[0]["outcome"], 1)
        self.assertEqual(rows[1]["outcome"], 1)
        self.assertTrue(all(row["features"] == rows[0]["features"] for row in rows[:4]))
        self.assertGreater(rows[4]["features"]["player_hero_win_rate"], 0)

    def test_future_labels_and_unsupported_drafts_are_not_emitted(self):
        incomplete = match(1, START)
        incomplete["draft"]["radiant"].pop()
        future = match(2, START + 2 * DAY)
        rows, state = historical_rows([incomplete, future], START + DAY + DAILY_CUTOFF)
        self.assertEqual(rows, [])
        self.assertFalse(state.export(START + DAY + DAILY_CUTOFF)["rates"]["hero"])

    def test_exact_embargo_boundary_waits_until_the_next_snapshot(self):
        first = match(1, START + DAILY_CUTOFF - 1800)
        embargo_boundary = START + DAY + DAILY_CUTOFF
        rows, state = historical_rows([first], embargo_boundary)
        self.assertEqual(rows, [])
        self.assertFalse(state.export(embargo_boundary)["rates"]["hero"])
        next_day = embargo_boundary + DAY
        rows, state = historical_rows([first], next_day)
        self.assertEqual(rows[0]["available_at"], embargo_boundary)
        self.assertTrue(state.export(next_day)["rates"]["hero"])

    def test_current_map_role_lane_farm_roaming_and_win_do_not_change_features(self):
        prior = match(1, START)
        current = match(2, START + DAY + DAILY_CUTOFF)
        changed = copy.deepcopy(current)
        changed["radiant_win"] = False
        for player in changed["players"]:
            player.update(lane_role=4, lane=5, last_hits_at_10=999, is_roaming=True)
        first, _ = historical_rows([prior, current], START + 3 * DAY + DAILY_CUTOFF)
        second, _ = historical_rows([prior, changed], START + 3 * DAY + DAILY_CUTOFF)
        self.assertEqual(first[1]["features"], second[1]["features"])
        self.assertNotEqual(first[1]["outcome"], second[1]["outcome"])

    def test_verified_draft_before_daily_cutoff_cannot_use_next_snapshot(self):
        prior = match(1, START)
        next_snapshot = START + DAY + DAILY_CUTOFF
        current = match(2, next_snapshot + 60)
        current["draft_completed_at"] = next_snapshot - 60
        rows, _ = historical_rows([prior, current], START + 3 * DAY + DAILY_CUTOFF)
        known, proxy = rows[1], historical_rows(
            [prior, dict(current, draft_completed_at=None)], START + 3 * DAY + DAILY_CUTOFF,
        )[0][1]
        self.assertEqual(known["prediction_time"], next_snapshot - 60)
        self.assertEqual(known["features"]["player_hero_win_rate"], 0)
        self.assertGreater(proxy["features"]["player_hero_win_rate"], 0)

    def test_draft_only_is_independent_of_current_players_and_teams(self):
        prior = match(1, START)
        now = START + DAY + DAILY_CUTOFF
        _, state = historical_rows([prior], now)
        original = match(2, now)
        anonymous = dict(original, players=[], radiant_team_id=99, dire_team_id=None)
        a = state.features(original, now)
        b = state.features(anonymous, now)
        self.assertEqual(set(a), set(FEATURE_LABELS))
        self.assertEqual([a[name] for name in FEATURE_SETS["draft_only"]],
                         [b[name] for name in FEATURE_SETS["draft_only"]])
        self.assertGreater(a["player_hero_experience"] + a["player_hero_win_rate"], 0)
        self.assertEqual(b["player_hero_win_rate"], 0)
        self.assertGreater(a["team_rating"], b["team_rating"])

    def test_roster_substitution_discounts_past_team_strength(self):
        now = START + 4 * DAY + DAILY_CUTOFF
        _, state = historical_rows([match(i + 1, START + i * DAY) for i in range(3)], now)
        stable = match(5, now)
        substitute = copy.deepcopy(stable)
        substitute["players"][0]["account_id"] = 999
        rebuilt = copy.deepcopy(stable)
        for i in range(5):
            rebuilt["players"][i]["account_id"] = 999 + i
        scores = [state.features(record, now)["team_rating"] for record in (stable, substitute, rebuilt)]
        self.assertGreater(scores[0], scores[1])
        self.assertGreater(scores[1], scores[2])

    def test_completed_maps_with_incomplete_drafts_can_supply_team_rosters(self):
        prior = match(1, START)
        prior["draft"] = {}
        now = START + 2 * DAY + DAILY_CUTOFF
        rows, state = historical_rows([prior], now)
        self.assertEqual(rows, [])
        stable = match(2, now)
        substitute = copy.deepcopy(stable)
        substitute["players"][0]["account_id"] = 999
        self.assertGreater(state.features(stable, now)["team_rating"],
                           state.features(substitute, now)["team_rating"])

    def test_small_patch_samples_shrink_and_evidence_decays(self):
        now = START + 4 * DAY + DAILY_CUTOFF
        prior = [match(i + 1, START + i * DAY) for i in range(3)]
        _, state = historical_rows(prior, now)
        features = state.features(match(4, now, patch="7.42"), now)
        current = state.features(match(4, now), now)
        self.assertGreater(features["hero_matchup"], 0)
        self.assertLess(current["hero_matchup"], 0.4)
        far_future = now + 365 * DAY
        aged = state.features(match(5, far_future), far_future)
        self.assertGreater(aged["hero_matchup"], 0)
        self.assertLess(aged["hero_matchup"], current["hero_matchup"])
        self.assertLess(aged["hero_matchup"], features["hero_matchup"])

    def test_export_preserves_unknown_roles_and_observations_with_zero_farm(self):
        now = START + 3 * DAY + DAILY_CUTOFF
        prior = [match(1, START, farm=False), match(2, START + DAY)]
        _, state = historical_rows(prior, now)
        payload = json.loads(json.dumps(state.export(now), allow_nan=False))
        heroes = {key: counts for key, *counts in payload["profiles"]["hero"]}
        # Hero 5 has two safe-lane observations but a single position 5 observation.
        self.assertGreater(heroes["5"][0], heroes["5"][7])
        self.assertGreater(heroes["5"][7], 0)
        self.assertEqual(sum(heroes["5"][3:7]), 0)
        self.assertEqual(payload["cutoff"], now)
        self.assertEqual(payload["params"]["embargo_seconds"], DAY)
        self.assertTrue(payload["teams"])

    def test_snapshot_refuses_to_score_a_time_before_it(self):
        now = START + 2 * DAY + DAILY_CUTOFF
        _, state = historical_rows([match(1, START)], now)
        with self.assertRaises(ValueError):
            state.features(match(2, now - 1), now - 1)

    def test_team_picks_and_assignments_keep_orientation_when_sides_swap(self):
        now = START + 2 * DAY + DAILY_CUTOFF
        _, state = historical_rows([match(1, START)], now)
        radiant = match(2, now)
        radiant["players"][0]["account_id"] = 999
        dire = copy.deepcopy(radiant)
        dire["draft"]["radiant"], dire["draft"]["dire"] = dire["draft"]["dire"], dire["draft"]["radiant"]
        dire["radiant_team_id"], dire["dire_team_id"] = dire["dire_team_id"], dire["radiant_team_id"]
        for player in dire["players"]:
            player["side"] = "radiant" if player["side"] == "dire" else "dire"
        features = state.features(radiant, now)
        reversed_features = state.features(dire, now)
        self.assertLess(features["player_hero_experience"], 0)
        self.assertGreater(features["hero_lane_matchup"], 0)
        for name, value in features.items():
            self.assertAlmostEqual(value, -reversed_features[name], places=12, msg=name)


class GlickoTests(unittest.TestCase):
    def test_glicko_one_reference_rating_period(self):
        player = Rating(1500, 200)
        updated = player.after([(Rating(1400, 30), 1), (Rating(1550, 100), 0), (Rating(1700, 300), 0)])
        self.assertAlmostEqual(updated.value, 1464.1, places=1)
        self.assertAlmostEqual(updated.deviation, 151.4, places=1)

    def test_inactivity_increases_uncertainty_up_to_initial_value(self):
        player = Rating(1700, 60)
        self.assertGreater(player.inactive(5).deviation, player.deviation)
        self.assertEqual(player.inactive(5000), Rating(1700, 350))


if __name__ == "__main__":
    unittest.main()
