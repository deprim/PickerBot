"""Normalize provider records and match historical maps to market outcomes."""

import json
import re
import unicodedata
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

Record = dict[str, Any]
RADIANT = "radiant"
DIRE = "dire"
SIDES = (RADIANT, DIRE)
BO_FORMATS = {0: 1, 1: 3, 2: 5}
TEAM_ALIASES = {
    "auroragaming": "aurora",
    "innercirclexinsanity": "innercircle",
    "navi": "natusvincere",
    "teamliquid": "liquid",
    "teamspirit": "spirit",
}
MAP_LABEL = re.compile(r"Game (\d+) Winner", re.IGNORECASE)
MAP_SLUG = re.compile(r"-game(\d+)$", re.IGNORECASE)
BEST_OF = re.compile(r"\(BO([1-5])\)", re.IGNORECASE)
SERIES_SCORE = re.compile(r"[^|]*\|(\d+)-(\d+)\|BO([135])", re.IGNORECASE)


def positive_int(value: Any) -> int | None:
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and value > 0 else None


def account_id(value: Any) -> int | None:
    number = positive_int(value)
    return number if number is not None and number < 2**32 - 1 else None


def nonnegative_int_value(value: Any) -> int | None:
    return value if type(value) is int and value >= 0 else None


def text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def utc_timestamp(value: Any) -> int | None:
    try:
        when = datetime.fromisoformat(text(value).replace("Z", "+00:00"))
        return int(when.timestamp()) if when.tzinfo else None
    except (ValueError, OverflowError):
        return None


def canonical_team(value: str) -> str:
    name = "".join(c for c in unicodedata.normalize("NFKC", value).casefold() if c.isalnum())
    return TEAM_ALIASES.get(name, name)


def team_pair(names: list[str]) -> tuple[str, str] | None:
    keys = sorted(canonical_team(name) for name in names)
    if len(keys) == 2 and keys[0] and keys[0] != keys[1]:
        return keys[0], keys[1]
    return None


def parse_players(raw: Any) -> list[Record]:
    by_slot: dict[int, Record] = {}
    conflicting_slots: set[int] = set()
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        slot = entry.get("player_slot")
        if type(slot) is not int or slot not in {*range(5), *range(128, 133)}:
            continue
        player = {
            "player_slot": slot,
            "side": RADIANT if slot < 128 else DIRE,
            "account_id": account_id(entry.get("account_id")),
            "hero_id": positive_int(entry.get("hero_id")),
            "lane": positive_int(entry.get("lane")),
            "lane_role": positive_int(entry.get("lane_role")),
            "last_hits_at_10": nonnegative_int_value(entry.get("last_hits_at_10")),
            "is_roaming": entry.get("is_roaming") if type(entry.get("is_roaming")) is bool else None,
        }
        if slot in by_slot and by_slot[slot] != player:
            conflicting_slots.add(slot)
        by_slot[slot] = player
    return [player for slot, player in sorted(by_slot.items()) if slot not in conflicting_slots]


def parse_draft(raw: Any, players: list[Record]) -> Record:
    actions = []
    for entry in raw or []:
        if not isinstance(entry, dict):
            continue
        order, side, pick = entry.get("order"), entry.get("team"), entry.get("is_pick")
        hero = positive_int(entry.get("hero_id"))
        if type(order) is int and order >= 0 and type(side) is int and side in (0, 1) and type(pick) is bool and hero:
            actions.append({"order": order, "side": SIDES[side], "hero_id": hero, "is_pick": pick})
    actions.sort(key=lambda action: action["order"])
    picks = {side: [a["hero_id"] for a in actions if a["side"] == side and a["is_pick"]] for side in SIDES}
    assignments = {side: [p["hero_id"] for p in players if p["side"] == side and p["hero_id"]] for side in SIDES}
    draft_complete = complete_heroes(picks)
    assignments_complete = complete_heroes(assignments)
    conflict = draft_complete and any(
        not set(assignments[side]).issubset(picks[side]) for side in SIDES
    )
    if conflict:
        return {"source": "conflict", "actions": actions, RADIANT: [], DIRE: []}
    if draft_complete:
        return {"source": "picks_bans", "actions": actions, **picks}
    if assignments_complete:
        return {"source": "players", "actions": actions, **assignments}
    return {"source": "incomplete", "actions": actions, RADIANT: [], DIRE: []}


def complete_heroes(heroes: Record) -> bool:
    return (
        all(len(heroes[side]) == 5 for side in SIDES)
        and len(set(heroes[RADIANT] + heroes[DIRE])) == 10
    )


def parse_match(row: Record) -> Record:
    match_id = positive_int(row.get("match_id"))
    start = positive_int(row.get("start_time"))
    duration = positive_int(row.get("duration"))
    league = positive_int(row.get("league_id"))
    if not (match_id and start and duration and league and type(row.get("radiant_win")) is bool):
        raise ValueError("Invalid completed-match metadata")
    players = parse_players(row.get("players"))
    draft = parse_draft(row.get("picks_bans"), players)
    accounts = {player["account_id"] for player in players if player["account_id"] is not None}
    assigned_heroes = {player["hero_id"] for player in players if player["hero_id"] is not None}
    return {
        "match_id": match_id, "start_time": start, "duration": duration,
        "end_time_estimate": start + duration,
        "game_mode": row.get("game_mode"), "league_id": league,
        "league_name": text(row.get("league_name")), "league_tier": text(row.get("league_tier")),
        "series_id": positive_int(row.get("series_id")),
        "series_type": row.get("series_type") if type(row.get("series_type")) is int else None,
        "radiant_team_id": positive_int(row.get("radiant_team_id")),
        "dire_team_id": positive_int(row.get("dire_team_id")),
        "radiant_team_name": text(row.get("radiant_team_name")),
        "dire_team_name": text(row.get("dire_team_name")),
        "radiant_win": row["radiant_win"], "patch": text(row.get("patch")) or None,
        "draft": draft, "draft_timings": row.get("draft_timings") or None, "draft_completed_at": None,
        "players": players,
        "player_heroes_complete": (
            len(accounts) == len(assigned_heroes) == 10
            and draft["source"] in ("picks_bans", "players")
        ),
    }


def string_array(value: Any) -> list[str]:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if isinstance(value, list) and all(isinstance(item, str) and item.strip() for item in value):
        return [item.strip() for item in value]
    return []


def parse_event(raw: Record) -> Record | None:
    event_id = text(raw.get("id")) or str(positive_int(raw.get("id")) or "")
    when = utc_timestamp(raw.get("startTime"))
    title = text(raw.get("title"))
    format_match = BEST_OF.search(title)
    if not (event_id and when):
        return None
    best_of = int(format_match[1]) if format_match else None
    markets = []
    for entry in raw.get("markets") or []:
        if not isinstance(entry, dict):
            continue
        kind = entry.get("sportsMarketType")
        if kind not in ("child_moneyline", "moneyline"):
            continue
        market_id = text(entry.get("id")) or str(positive_int(entry.get("id")) or "")
        outcomes = string_array(entry.get("outcomes"))
        tokens = string_array(entry.get("clobTokenIds"))
        if not (market_id and team_pair(outcomes) and len(tokens) == len(set(tokens)) == 2
                and all(token.isascii() and token.isdecimal() for token in tokens)):
            continue
        number = None
        if kind == "child_moneyline":
            label = MAP_LABEL.fullmatch(text(entry.get("groupItemTitle")))
            slug = MAP_SLUG.search(text(entry.get("slug")))
            if label and slug and label[1] != slug[1]:
                continue
            number = positive_int((label or slug)[1]) if label or slug else None
            if number is None or (best_of is not None and number > best_of):
                continue
        markets.append({"market_id": market_id, "type": kind, "map_number": number,
                        "outcomes": outcomes, "tokens": tokens,
                        "resolved_winner": resolved_winner(entry, outcomes)})
    pairs = {team_pair(market["outcomes"]) for market in markets}
    if len(pairs) != 1:
        return None
    return {"event_id": event_id, "slug": text(raw.get("slug")), "title": title,
            "start_time": when, "best_of": best_of, "markets": markets,
            "final_map_count": final_map_count(raw.get("score"), best_of),
            "closed": raw.get("closed"), "ended": raw.get("ended"),
            "teams": list(pairs.pop())}


def final_map_count(raw: Any, best_of: int | None) -> int | None:
    score = SERIES_SCORE.fullmatch(text(raw))
    if not score or best_of != int(score[3]):
        return None
    left, right, length = map(int, score.groups())
    needed = length // 2 + 1
    if max(left, right) == needed and min(left, right) < needed:
        return left + right
    return None


def resolved_winner(market: Record, outcomes: list[str]) -> str | None:
    if market.get("closed") is not True:
        return None
    try:
        prices = [float(price) for price in string_array(market.get("outcomePrices"))]
    except ValueError:
        return None
    return canonical_team(outcomes[prices.index(1.0)]) if sorted(prices) == [0.0, 1.0] else None


def map_team_pair(record: Record) -> tuple[str, str] | None:
    return team_pair([record["radiant_team_name"], record["dire_team_name"]])


def completed_series(maps: list[Record]) -> int | None:
    kinds = {record["series_type"] for record in maps}
    if len(kinds) != 1:
        return None
    best_of = BO_FORMATS.get(kinds.pop())
    if not best_of or len(maps) > best_of or len(maps) < best_of // 2 + 1:
        return None
    if not all(map_team_pair(record) == map_team_pair(maps[0]) for record in maps):
        return None
    # Cancelled, overlapping, and continued games can make chronology ambiguous.
    if any(first["end_time_estimate"] > second["start_time"] for first, second in zip(maps, maps[1:])):
        return None
    wins: Counter[str] = Counter()
    needed = best_of // 2 + 1
    for index, record in enumerate(maps):
        wins[map_winner(record)] += 1
        if max(wins.values()) == needed:
            return best_of if index == len(maps) - 1 else None
    return None


def map_winner(record: Record) -> str:
    side = RADIANT if record["radiant_win"] else DIRE
    return canonical_team(record[f"{side}_team_name"])


def match_markets(matches: list[Record], events: list[Record], max_offset_seconds: int = 6 * 3600) -> list[Record]:
    groups: dict[tuple[int, int], list[Record]] = defaultdict(list)
    by_team: dict[tuple[str, ...], list[Record]] = defaultdict(list)
    for record in matches:
        groups[record["league_id"], record["series_id"] or -record["match_id"]].append(record)
    for event in events:
        by_team[tuple(event["teams"])].append(event)

    candidates: list[tuple[list[Record], list[Record]]] = []
    event_use: Counter[str] = Counter()
    for maps in groups.values():
        maps.sort(key=lambda item: (item["start_time"], item["match_id"]))
        best_of = completed_series(maps)
        pair = map_team_pair(maps[0])
        if not pair:
            continue
        all_nearby = [event for event in by_team[pair]
                      if abs(event["start_time"] - maps[0]["start_time"]) <= max_offset_seconds]
        # An incomplete adjacent series can still make a candidate non-unique.
        event_use.update(event["event_id"] for event in all_nearby)
        if best_of is not None:
            candidates.append((maps, [
                event for event in all_nearby
                if event["best_of"] == best_of and (event.get("final_map_count") or best_of) == len(maps)
            ]))

    links = []
    for maps, nearby in candidates:
        if len(nearby) != 1 or event_use[nearby[0]["event_id"]] != 1:
            continue
        event = nearby[0]
        series_links = []
        for number, record in enumerate(maps, 1):
            markets = [market for market in event["markets"] if market["map_number"] == number]
            if not markets and event["best_of"] == 1:
                markets = [market for market in event["markets"] if market["type"] == "moneyline"]
            if len(markets) != 1:
                continue
            market = markets[0]
            if market.get("resolved_winner") and market["resolved_winner"] != map_winner(record):
                # A settlement disagreement makes the numbering of this entire series unsafe.
                series_links.clear()
                break
            tokens = {canonical_team(name): token for name, token in zip(market["outcomes"], market["tokens"])}
            series_links.append({"match_id": record["match_id"], "event_id": event["event_id"],
                                 "market_id": market["market_id"], "map_number": number,
                                 "radiant_token_id": tokens[canonical_team(record["radiant_team_name"])],
                                 "dire_token_id": tokens[canonical_team(record["dire_team_name"])]})
        links.extend(series_links)
    occurrences = Counter(link["market_id"] for link in links)
    return sorted((link for link in links if occurrences[link["market_id"]] == 1), key=lambda link: link["match_id"])
