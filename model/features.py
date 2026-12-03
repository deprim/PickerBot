"""Point-in-time draft, lineup and team features for completed-map prediction."""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from itertools import combinations, permutations, product
from math import log1p

from history.domain import SIDES, account_id, canonical_team, positive_int, text
from model.glicko import INITIAL_DEVIATION, INITIAL_VALUE, INACTIVITY_PER_ROOT_DAY, Rating
from model.timing import prediction_instant

DAY = 86400
DAILY_CUTOFF = 3 * 3600 + 17 * 60
EMBARGO = DAY
HALF_LIFE_DAYS = 180.0
PROFILE_PRIOR = 8.0
PLAYER_PROFILE_MAX_WEIGHT = 0.35
RATE_PRIORS = {
    "hero": (24.0, 18.0),
    "matchup": (18.0, 16.0),
    "synergy": (18.0, 16.0),
    "lane_matchup": (12.0, 12.0),
    "player_hero": (12.0, 10.0),
}
PROFILE_TYPES = ("hero", "player", "player_hero")
POSITIONS = tuple(permutations(range(5)))
EMPTY_PROFILE = (0.0,) * 8
MIRROR_LANES = (2, 1, 0)

FEATURE_SETS = {
    "draft_only": ("hero_win_rate", "hero_matchup", "hero_synergy", "hero_lane_matchup", "hero_position_fit"),
    "team_baseline": ("team_rating",),
}
FEATURE_SETS["players_draft"] = FEATURE_SETS["draft_only"] + (
    "lineup_lane_matchup", "lineup_position_fit", "player_hero_win_rate", "player_hero_experience", "team_rating",
)
FEATURE_LABELS = {
    "hero_win_rate": "История побед героев",
    "hero_matchup": "История встреч героев по разные стороны",
    "hero_synergy": "История побед пар героев в одной команде",
    "hero_lane_matchup": "История встреч на предполагаемых линиях по героям",
    "hero_position_fit": "Сочетаемость предполагаемых позиций по героям",
    "lineup_lane_matchup": "История встреч на предполагаемых линиях по составу",
    "lineup_position_fit": "Сочетаемость предполагаемых позиций по составу",
    "player_hero_win_rate": "История побед игроков на выбранных героях",
    "player_hero_experience": "Опыт игроков на выбранных героях",
    "team_rating": "Рейтинг команд с учётом состава",
}


def snapshot_cutoff(when: int) -> int:
    """Return the last scheduled snapshot at or before a UTC epoch timestamp."""
    return (when - DAILY_CUTOFF) // DAY * DAY + DAILY_CUTOFF


def _decay(seconds: int) -> float:
    return 2.0 ** (-seconds / (HALF_LIFE_DAYS * DAY))


def _hero_draft(match: dict) -> dict[str, tuple[int, ...]] | None:
    draft = match.get("draft") or {}
    picks = {side: tuple(draft.get(side) or ()) for side in SIDES}
    heroes = picks["radiant"] + picks["dire"]
    if not all(len(picks[side]) == 5 for side in SIDES):
        return None
    if any(type(hero) is not int or hero <= 0 for hero in heroes) or len(set(heroes)) != 10:
        return None
    return {side: tuple(sorted(picks[side])) for side in SIDES}


def _matching_players(match: dict, draft: dict[str, tuple[int, ...]]) -> dict[str, dict[int, dict]]:
    matched = defaultdict(list)
    for player in match.get("players") or ():
        side, hero = player.get("side"), player.get("hero_id")
        if hero in draft.get(side, ()):
            matched[side, hero].append(player)
    return {
        side: {hero: matched[side, hero][0] for hero in draft[side] if len(matched[side, hero]) == 1}
        for side in SIDES
    }


def _accounts(players: dict[str, dict[int, dict]]) -> dict[str, dict[int, int]]:
    ids = {
        side: {hero: account_id(player.get("account_id")) for hero, player in players[side].items()}
        for side in SIDES
    }
    counts = Counter(account for side in SIDES for account in ids[side].values() if account is not None)
    return {side: {hero: account for hero, account in ids[side].items() if counts[account] == 1} for side in SIDES}


def _team_key(match: dict, side: str) -> str:
    identifier = positive_int(match.get(f"{side}_team_id"))
    if identifier:
        return f"id:{identifier}"
    name = canonical_team(text(match.get(f"{side}_team_name")))
    return f"name:{name}" if name else ""


def _rosters(match: dict) -> dict[str, frozenset[int]]:
    entries = [(player.get("side"), account_id(player.get("account_id")))
               for player in match.get("players") or () if player.get("side") in SIDES]
    counts = Counter(account for _, account in entries if account is not None)
    rosters = {
        side: frozenset(account for player_side, account in entries if player_side == side and counts[account] == 1)
        for side in SIDES
    }
    return {side: roster if len(roster) == 5 else frozenset() for side, roster in rosters.items()}


def _patch(match: dict) -> str:
    return text(match.get("patch")).lower()


def _pair_key(first: int, second: int) -> str:
    return f"{min(first, second)}:{max(first, second)}"


def _lane_pair_key(first: int, second: int, lane: int) -> str:
    return f"{_pair_key(first, second)}:{lane if first < second else MIRROR_LANES[lane]}"


def _observed_lanes(players: dict[int, dict]) -> dict[int, int]:
    # OpenDota lane_role is team-relative: safe, mid, off.
    return {hero: player["lane_role"] - 1 for hero, player in players.items()
            if type(player.get("lane_role")) is int and player["lane_role"] in (1, 2, 3)}


def _observed_positions(players: dict[int, dict], lanes: dict[int, int]) -> dict[int, int]:
    """Use 0-indexed positions and retain unknowns when evidence is ambiguous."""
    by_lane = [[hero for hero, lane in lanes.items() if lane == index] for index in range(3)]
    positions = {}
    if len(by_lane[1]) == 1:
        positions[by_lane[1][0]] = 1
    for lane, core, support in ((0, 0, 4), (2, 2, 3)):
        if len(by_lane[lane]) != 2:
            continue
        first, second = by_lane[lane]
        a = players[first].get("last_hits_at_10")
        b = players[second].get("last_hits_at_10")
        if type(a) is int and type(b) is int and min(a, b) >= 0 and a != b:
            high, low = (first, second) if a > b else (second, first)
            positions.update({high: core, low: support})
    return positions


@dataclass(frozen=True)
class _TeamRating:
    rating: Rating
    at: int
    roster: frozenset[int]

    def at_cutoff(self, cutoff: int, roster: frozenset[int]) -> Rating:
        rating = self.rating.inactive((cutoff - self.at) / DAY)
        if self.roster and roster and roster != self.roster:
            return rating.with_retention(len(self.roster & roster) / 5)
        return rating


class FeatureState:
    """Feature data at a daily cutoff, with per-table exponential decay."""

    def __init__(self, cutoff: int) -> None:
        self.cutoff = cutoff
        # A rate entry stores its update time followed by decayed count and wins.
        self._rates: dict[str, dict[tuple[str, str], tuple[int, float, float]]] = {
            name: {} for name in RATE_PRIORS
        }
        # Each profile stores its update time followed by three lane and five position counts.
        self._profiles: dict[str, dict[str, tuple[int, list[float]]]] = {
            name: {} for name in PROFILE_TYPES
        }
        self._teams: dict[str, _TeamRating] = {}

    def _checked_cutoff(self, when: int) -> int:
        cutoff = snapshot_cutoff(when)
        if cutoff < self.cutoff:
            raise ValueError("Prediction time precedes this feature snapshot")
        return cutoff

    def _rate_entry(self, table: str, patch: str, key: str, cutoff: int) -> tuple[float, float]:
        entry = self._rates[table].get((patch, key))
        if entry is None:
            return 0.0, 0.0
        updated, count, wins = entry
        factor = _decay(cutoff - updated)
        return count * factor, wins * factor

    def _rate(self, table: str, key: str, patch: str, cutoff: int) -> float:
        global_strength, patch_strength = RATE_PRIORS[table]
        count, wins = self._rate_entry(table, "", key, cutoff)
        patch_count, patch_wins = self._rate_entry(table, patch, key, cutoff) if patch else (0.0, 0.0)
        # A patch's examples cannot also contribute to that patch's prior.
        prior = (wins - patch_wins + global_strength * 0.5) / (count - patch_count + global_strength)
        return (patch_wins + patch_strength * prior) / (patch_count + patch_strength)

    def _record_rate(self, table: str, key: str, patch: str, score: int, weight: float) -> None:
        for context in ("", patch) if patch else ("",):
            count, wins = self._rate_entry(table, context, key, self.cutoff)
            self._rates[table][context, key] = (self.cutoff, count + weight, wins + weight * score)

    def _profile_entry(self, table: str, key: str, cutoff: int) -> tuple[float, ...]:
        entry = self._profiles[table].get(key)
        if entry is None:
            return EMPTY_PROFILE
        updated, values = entry
        factor = _decay(cutoff - updated)
        return tuple(value * factor for value in values)

    def _record_profile(self, table: str, key: str, lane: int, position: int | None, weight: float) -> None:
        count = list(self._profile_entry(table, key, self.cutoff))
        count[lane] += weight
        if position is not None:
            count[3 + position] += weight
        self._profiles[table][key] = (self.cutoff, count)

    def _hero_profile(self, hero: int, cutoff: int) -> tuple[float, ...]:
        counts = self._profile_entry("hero", str(hero), cutoff)
        strength = sum(counts[:3]) + PROFILE_PRIOR
        return tuple(count / strength for count in counts)

    def _lineup_profile(self, hero: int, account: int | None, prior: tuple[float, ...], cutoff: int) -> tuple[float, ...]:
        if account is None:
            return prior
        individual = self._profile_entry("player", str(account), cutoff)
        player_games = sum(individual[:3])
        if player_games:
            strength = player_games + PROFILE_PRIOR
            weight = PLAYER_PROFILE_MAX_WEIGHT * player_games / strength if any(prior) else 1.0
            prior = tuple((1.0 - weight) * prob + weight * count / strength
                          for prob, count in zip(prior, individual))
        assignment = self._profile_entry("player_hero", f"{account}:{hero}", cutoff)
        strength = sum(assignment[:3]) + PROFILE_PRIOR
        return tuple((count + PROFILE_PRIOR * prob) / strength for count, prob in zip(assignment, prior))

    @staticmethod
    def _lane_matchup(pairs: list[tuple[int, int]], profiles: dict[int, tuple[float, ...]],
                      rates: dict[tuple[int, int, int], float]) -> float:
        total = 0.0
        for first, second in pairs:
            for lane, mirror in enumerate(MIRROR_LANES):
                total += profiles[first][lane] * profiles[second][mirror] * rates[first, second, lane]
        return total / len(pairs)

    @staticmethod
    def _position_fit(heroes: tuple[int, ...], profiles: dict[int, tuple[float, ...]]) -> float:
        rows = [profiles[hero][3:] for hero in heroes]
        # The best legal assignment allocates a different position to each hero.
        return max(sum(row[position] for row, position in zip(rows, assignment)) for assignment in POSITIONS) / 5

    def _team_rating(self, key: str, roster: frozenset[int], cutoff: int) -> Rating:
        known = self._teams.get(key)
        return known.at_cutoff(cutoff, roster) if known else Rating()

    def features(self, match: dict, when: int) -> dict[str, float]:
        """Score a complete draft using its known assignments and a prior snapshot."""
        cutoff = self._checked_cutoff(when)
        draft = _hero_draft(match)
        if draft is None:
            raise ValueError("A complete ten-hero draft is required")
        radiant, dire = SIDES
        patch = _patch(match)
        heroes = draft[radiant] + draft[dire]
        pairs = list(product(draft[radiant], draft[dire]))
        accounts = _accounts(_matching_players(match, draft))

        hero_profiles = {hero: self._hero_profile(hero, cutoff) for hero in heroes}
        lineup_profiles = {hero: self._lineup_profile(hero, accounts[side].get(hero), hero_profiles[hero], cutoff)
                           for side in SIDES for hero in draft[side]}
        lane_rates = {(first, second, lane): (1 if first < second else -1)
                      * (self._rate("lane_matchup", _lane_pair_key(first, second, lane), patch, cutoff) - 0.5)
                      for first, second in pairs for lane in range(3)}

        side_features = {}
        for side in SIDES:
            lineup = draft[side]
            roster = accounts[side]
            player_keys = [f"{account}:{hero}" for hero, account in roster.items()]
            side_features[side] = {
                "hero_win_rate": sum(self._rate("hero", str(hero), patch, cutoff) for hero in lineup) / 5,
                "hero_synergy": sum(self._rate("synergy", _pair_key(first, second), patch, cutoff)
                                    for first, second in combinations(lineup, 2)) / 10,
                "hero_position_fit": self._position_fit(lineup, hero_profiles),
                "lineup_position_fit": self._position_fit(lineup, lineup_profiles),
                "player_hero_win_rate": sum(self._rate("player_hero", key, patch, cutoff) - 0.5
                                            for key in player_keys) / 5,
                "player_hero_experience": sum(log1p(self._rate_entry("player_hero", "", key, cutoff)[0])
                                              for key in player_keys) / 5,
            }
        values = {name: score - side_features[dire][name] for name, score in side_features[radiant].items()}
        values["hero_matchup"] = sum((1 if first < second else -1) *
                                    (self._rate("matchup", _pair_key(first, second), patch, cutoff) - 0.5)
                                    for first, second in pairs) / 25
        values["hero_lane_matchup"] = self._lane_matchup(pairs, hero_profiles, lane_rates)
        values["lineup_lane_matchup"] = self._lane_matchup(pairs, lineup_profiles, lane_rates)
        team_keys = [_team_key(match, side) for side in SIDES]
        values["team_rating"] = 0.0
        if all(team_keys) and team_keys[0] != team_keys[1]:
            rosters = _rosters(match)
            ratings = [self._team_rating(key, rosters[side], cutoff)
                       for side, key in zip(SIDES, team_keys)]
            values["team_rating"] = ratings[0].log_odds(ratings[1])
        return values

    def _observe_draft(self, match: dict, draft: dict[str, tuple[int, ...]]) -> None:
        patch = _patch(match)
        win = int(match["radiant_win"])
        weight = _decay(self.cutoff - match["start_time"])
        players = _matching_players(match, draft)
        accounts = _accounts(players)
        lanes = {side: _observed_lanes(players[side]) for side in SIDES}
        for side, score in zip(SIDES, (win, 1 - win)):
            positions = _observed_positions(players[side], lanes[side])
            for hero in draft[side]:
                self._record_rate("hero", str(hero), patch, score, weight)
            for first, second in combinations(draft[side], 2):
                self._record_rate("synergy", _pair_key(first, second), patch, score, weight)
            for hero, account in accounts[side].items():
                self._record_rate("player_hero", f"{account}:{hero}", patch, score, weight)
            for hero, lane in lanes[side].items():
                position = positions.get(hero)
                self._record_profile("hero", str(hero), lane, position, weight)
                if account := accounts[side].get(hero):
                    self._record_profile("player", str(account), lane, position, weight)
                    self._record_profile("player_hero", f"{account}:{hero}", lane, position, weight)

        for first, second in product(draft["radiant"], draft["dire"]):
            score = win if first < second else 1 - win
            self._record_rate("matchup", _pair_key(first, second), patch, score, weight)
            lane = lanes["radiant"].get(first)
            if lane is not None and lanes["dire"].get(second) == MIRROR_LANES[lane]:
                self._record_rate("lane_matchup", _lane_pair_key(first, second, lane), patch, score, weight)

    def _observe_period(self, cutoff: int, matches: list[dict]) -> None:
        self.cutoff = cutoff
        games = []
        latest_roster = {}
        for match in matches:
            draft = _hero_draft(match)
            if draft:
                self._observe_draft(match, draft)
            keys = tuple(_team_key(match, side) for side in SIDES)
            if not all(keys) or keys[0] == keys[1]:
                continue
            rosters = _rosters(match)
            for side, key in zip(SIDES, keys):
                roster = rosters[side]
                if roster:
                    latest_roster[key] = roster
            games.append((*keys, int(match["radiant_win"])))

        # Glicko-1 opponents stay fixed during a rating period. If a lineup varies
        # within the period, represent the team by its latest complete lineup.
        keys = {key for first, second, _ in games for key in (first, second)}
        pre_period = {key: self._team_rating(key, latest_roster.get(key, frozenset()), cutoff) for key in keys}
        results = defaultdict(list)
        for first, second, score in games:
            results[first].append((pre_period[second], score))
            results[second].append((pre_period[first], 1 - score))
        for key, opponents in results.items():
            previous = self._teams.get(key)
            roster = latest_roster.get(key) or (previous.roster if previous else frozenset())
            self._teams[key] = _TeamRating(pre_period[key].after(opponents), cutoff, roster)

    def export(self, as_of: int) -> dict:
        """Serialize a snapshot with compact, deterministic rows for runtime lookup."""
        cutoff = self._checked_cutoff(as_of)
        return {
            "version": 1,
            "as_of": as_of,
            "cutoff": cutoff,
            "params": {
                "day_seconds": DAY,
                "daily_cutoff_seconds": DAILY_CUTOFF,
                "embargo_seconds": EMBARGO,
                "half_life_days": HALF_LIFE_DAYS,
                "rate_priors": RATE_PRIORS,
                "profile_prior": PROFILE_PRIOR,
                "player_profile_max_weight": PLAYER_PROFILE_MAX_WEIGHT,
                "glicko_initial_value": INITIAL_VALUE,
                "glicko_initial_deviation": INITIAL_DEVIATION,
                "glicko_inactivity_per_root_day": INACTIVITY_PER_ROOT_DAY,
            },
            "feature_sets": FEATURE_SETS,
            "feature_labels": FEATURE_LABELS,
            # Rate keys combine the patch (empty for pooled history) with the table key.
            "rates": {
                table: [[f"{patch}|{key}", *self._rate_entry(table, patch, key, cutoff)]
                        for patch, key in sorted(entries)]
                for table, entries in self._rates.items()
            },
            "profiles": {
                table: [[key, *self._profile_entry(table, key, cutoff)] for key in sorted(entries)]
                for table, entries in self._profiles.items()
            },
            "teams": [
                [key, item.rating.value, item.rating.deviation, item.at, sorted(item.roster)]
                for key, item in sorted(self._teams.items())
            ],
        }


def historical_rows(matches: list[dict], as_of: int) -> tuple[list[dict], FeatureState]:
    """Replay daily evidence cutoffs and emit chronologically ordered training rows."""
    final_cutoff = snapshot_cutoff(as_of)
    eligible = []
    for match in matches:
        start = positive_int(match.get("start_time"))
        match_id = positive_int(match.get("match_id"))
        end = positive_int(match.get("end_time_estimate"))
        if not (start and match_id and end and end > start and type(match.get("radiant_win")) is bool):
            continue
        available = end + EMBARGO
        scored_at, _ = prediction_instant(start, match.get("draft_completed_at"), end)
        if scored_at < available < final_cutoff:
            eligible.append((scored_at, match_id, available, match))
    eligible.sort(key=lambda item: item[:2])

    periods = defaultdict(list)
    for _, _, available, match in eligible:
        first_cutoff = snapshot_cutoff(available + DAY)
        periods[first_cutoff].append(match)
    pending = deque((cutoff, sorted(items, key=lambda match: (match["start_time"], match["match_id"])))
                    for cutoff, items in sorted(periods.items()))
    first_cutoff = snapshot_cutoff(eligible[0][0]) if eligible else final_cutoff
    state = FeatureState(first_cutoff)
    rows = []
    for scored_at, match_id, available, match in eligible:
        when = snapshot_cutoff(scored_at)
        while pending and pending[0][0] <= when:
            state._observe_period(*pending.popleft())
        if _hero_draft(match) is None:
            continue
        series_id = positive_int(match.get("series_id"))
        series_key = f"series:{match.get('league_id')}:{series_id}" if series_id else f"map:{match_id}"
        rows.append({
            "match_id": match_id,
            "start_time": match["start_time"],
            "prediction_time": scored_at,
            "available_at": available,
            "series_key": series_key,
            "outcome": int(match["radiant_win"]),
            "features": state.features(match, scored_at),
        })
    while pending:
        state._observe_period(*pending.popleft())
    state.cutoff = final_cutoff
    return rows, state
