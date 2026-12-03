"""Public historical APIs with bounded requests and provider-specific pagination."""

import gzip
import io
import json
import random
import time
from collections.abc import Iterator
from datetime import date, datetime, time as utc_time, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .domain import Record, nonnegative_int_value, parse_event, parse_match, positive_int

BODY_LIMIT = 16 * 1024 * 1024


class ProviderError(RuntimeError):
    """The provider did not return a usable response."""


class RequestBudgetExceeded(ProviderError):
    """A local or upstream request limit reached its ceiling."""


class JsonClient:
    def __init__(self, base: str, name: str, *, min_interval: float, max_requests: int,
                 connect=urlopen, sleep=time.sleep) -> None:
        self.base = base
        self.name = name
        self.min_interval = min_interval
        self.max_requests = max_requests
        self.connect = connect
        self.sleep = sleep
        self.requests = 0
        self.remaining_day: int | None = None
        self.last_request = float("-inf")

    def get(self, path: str, params: Record | None = None):
        query = "?" + urlencode(params) if params else ""
        request = Request(self.base + path + query, headers={
            "User-Agent": "PickerBot/0.1 (public Dota 2 history collector)",
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        })
        for attempt in range(4):
            self._take_request()
            try:
                with self.connect(request, timeout=20) as response:
                    self._observe_quota(response.headers)
                    body = response.read(BODY_LIMIT + 1)
                    if len(body) > BODY_LIMIT:
                        raise ProviderError(f"{self.name} response is too large")
                    if response.headers.get("Content-Encoding") == "gzip":
                        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                            body = stream.read(BODY_LIMIT + 1)
                    if len(body) > BODY_LIMIT:
                        raise ProviderError(f"{self.name} decoded response is too large")
                    return json.loads(body)
            except HTTPError as error:
                error.close()
                self._observe_quota(error.headers)
                if self.remaining_day is not None and self.remaining_day <= 0:
                    raise RequestBudgetExceeded(f"{self.name} daily quota exhausted") from None
                if error.code == 429 and attempt == 3:
                    raise RequestBudgetExceeded(f"{self.name} remained rate limited after retries") from None
                if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                    raise ProviderError(f"{self.name} {path}: HTTP {error.code}") from None
                delay = retry_delay(error.headers)
                if delay is not None and delay > 90:
                    raise RequestBudgetExceeded(f"{self.name} requested a later retry") from None
                self.sleep(delay if delay is not None else backoff(attempt))
            except (URLError, OSError, EOFError, ValueError):
                if attempt == 3:
                    raise ProviderError(f"{self.name} {path}: network or decoding error") from None
                self.sleep(backoff(attempt))
        raise AssertionError("request attempts exhausted")

    def _take_request(self) -> None:
        if self.requests >= self.max_requests or (self.remaining_day is not None and self.remaining_day <= 0):
            raise RequestBudgetExceeded(f"{self.name} request budget exhausted")
        delay = self.min_interval - (time.monotonic() - self.last_request)
        if delay > 0:
            self.sleep(delay)
        self.requests += 1
        self.last_request = time.monotonic()

    def _observe_quota(self, headers) -> None:
        remaining = integer_header(headers, "X-Rate-Limit-Remaining-Day")
        if remaining is not None:
            self.remaining_day = remaining


def integer_header(headers, name: str) -> int | None:
    try:
        return int(headers.get(name))
    except (TypeError, ValueError):
        return None


def retry_delay(headers) -> float | None:
    retry = headers.get("Retry-After")
    if retry:
        try:
            return max(0, int(retry))
        except ValueError:
            try:
                return max(0, parsedate_to_datetime(retry).timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                pass
    remaining_minute = integer_header(headers, "X-Rate-Limit-Remaining-Minute")
    if remaining_minute is not None and remaining_minute < 0:
        return 61 - time.time() % 60
    return None


def backoff(attempt: int) -> float:
    return 2**attempt + random.uniform(0, 0.5)


def day_bounds(day: date) -> tuple[int, int]:
    midnight = datetime.combine(day, utc_time.min, tzinfo=timezone.utc)
    return int(midnight.timestamp()), int((midnight + timedelta(days=1)).timestamp())


class OpenDota:
    def __init__(self, client: JsonClient, page_size: int = 150) -> None:
        if not 1 <= page_size <= 200:
            raise ValueError("OpenDota page size must be between 1 and 200")
        self.client = client
        self.page_size = page_size

    def matches(self, day: date) -> Iterator[Record]:
        start, end = day_bounds(day)
        cursor = start, 0
        while True:
            result = self.client.get("/explorer", {"sql": match_query(start, end, cursor, self.page_size)})
            if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
                raise ProviderError("OpenDota Explorer response has no rows array")
            page = result["rows"]
            if len(page) > self.page_size:
                raise ProviderError("OpenDota page exceeds its advertised size")
            for row in page:
                try:
                    record = parse_match(row)
                except (AttributeError, TypeError, ValueError) as error:
                    raise ProviderError("OpenDota returned invalid match data") from error
                key = record["start_time"], record["match_id"]
                if key <= cursor or not start <= key[0] < end:
                    raise ProviderError("OpenDota keyset order or date moved unexpectedly")
                cursor = key
                yield record
            if len(page) < self.page_size:
                break

    def role_evidence(self, match_ids: list[int]) -> dict[tuple[int, int], int | None]:
        if not 1 <= len(match_ids) <= 150 or not all(type(value) is int and value > 0 for value in match_ids):
            raise ValueError("Provide 1 to 150 positive match IDs")
        keyset = ", ".join(str(match_id) for match_id in match_ids)
        result = self.client.get("/explorer", {"sql": f"""
SELECT p.match_id, p.player_slot, p.lh_t[array_position(p.times, 600)] AS last_hits_at_10
FROM player_matches p WHERE p.match_id IN ({keyset})
""".strip()})
        if not isinstance(result, dict) or not isinstance(result.get("rows"), list):
            raise ProviderError("OpenDota historical role response has no rows array")
        wanted = set(match_ids)
        evidence = {}
        for row in result["rows"]:
            if not isinstance(row, dict):
                raise ProviderError("OpenDota returned invalid role evidence")
            match_id = positive_int(row.get("match_id"))
            slot = nonnegative_int_value(row.get("player_slot"))
            if match_id not in wanted or slot is None:
                raise ProviderError("OpenDota returned role evidence for an unexpected match or slot")
            evidence[match_id, slot] = nonnegative_int_value(row.get("last_hits_at_10"))
        return evidence


def match_query(start: int, end: int, cursor: tuple[int, int], page_size: int) -> str:
    # Select one bounded page before reading player rows and replay metadata.
    return f"""
WITH page AS (
  SELECT m.match_id, m.start_time, m.duration, m.game_mode, m.leagueid AS league_id,
         l.name AS league_name, l.tier AS league_tier, m.radiant_win, m.series_id, m.series_type,
         m.radiant_team_id, m.dire_team_id, m.radiant_team_name, m.dire_team_name,
         m.picks_bans, m.draft_timings
  FROM matches m
  JOIN leagues l ON l.leagueid = m.leagueid
  WHERE m.start_time >= {start} AND m.start_time < {end}
    AND (m.start_time, m.match_id) > ({cursor[0]}, {cursor[1]})
    AND m.game_mode = 2 AND m.duration >= 300 AND m.radiant_win IS NOT NULL
    AND l.tier IN ('premium', 'professional')
  ORDER BY m.start_time, m.match_id LIMIT {page_size}
)
SELECT page.match_id, page.start_time, page.duration, page.game_mode, page.league_id,
       page.league_name, page.league_tier, page.radiant_win, page.series_id, page.series_type,
       page.radiant_team_id, page.dire_team_id,
       COALESCE(NULLIF(page.radiant_team_name, ''), rad.name) AS radiant_team_name,
       COALESCE(NULLIF(page.dire_team_name, ''), dire.name) AS dire_team_name,
       patches.patch, page.picks_bans, page.draft_timings, rosters.players
FROM page
LEFT JOIN teams rad ON rad.team_id = page.radiant_team_id
LEFT JOIN teams dire ON dire.team_id = page.dire_team_id
LEFT JOIN match_patch patches ON patches.match_id = page.match_id
LEFT JOIN LATERAL (
  SELECT json_agg(json_build_object(
    'player_slot', p.player_slot, 'account_id', p.account_id, 'hero_id', p.hero_id,
    'lane', p.lane, 'lane_role', p.lane_role, 'is_roaming', p.is_roaming,
    'last_hits_at_10', p.lh_t[array_position(p.times, 600)]
  ) ORDER BY p.player_slot) AS players
  FROM player_matches p WHERE p.match_id = page.match_id
) rosters ON TRUE
ORDER BY page.start_time, page.match_id
""".strip()


class Polymarket:
    def __init__(self, gamma: JsonClient, clob: JsonClient) -> None:
        self.gamma = gamma
        self.clob = clob

    def events(self, day: date) -> Iterator[Record]:
        start, end = day_bounds(day)
        args = {
            "series_id": 10309, "closed": "any", "limit": 20,
            "start_time_min": iso_timestamp(start), "start_time_max": iso_timestamp(end),
        }
        seen_cursors: set[str] = set()
        while True:
            result = self.gamma.get("/events/keyset", args.copy())
            if not isinstance(result, dict) or not isinstance(result.get("events"), list):
                raise ProviderError("Polymarket Gamma response has no events array")
            for row in result["events"]:
                if not isinstance(row, dict):
                    raise ProviderError("Polymarket Gamma returned an invalid event")
                record = parse_event(row)
                if record and start <= record["start_time"] < end:
                    yield record
            next_cursor = result.get("next_cursor")
            if next_cursor is None:
                break
            if not isinstance(next_cursor, str) or not next_cursor or next_cursor in seen_cursors:
                raise ProviderError("Polymarket Gamma pagination did not advance")
            seen_cursors.add(next_cursor)
            args["after_cursor"] = next_cursor

    def prices(self, token: str, start: int, end: int) -> list[tuple[int, float]]:
        result = self.clob.get("/prices-history", {
            "market": token, "startTs": start, "endTs": end, "fidelity": 1,
        })
        if not isinstance(result, dict) or not isinstance(result.get("history"), list):
            raise ProviderError("Polymarket CLOB response has no history array")
        points: dict[int, float] = {}
        for point in result["history"]:
            if not isinstance(point, dict):
                continue
            observed_at, probability = positive_int(point.get("t")), point.get("p")
            if observed_at and start <= observed_at <= end and type(probability) in (float, int) and 0 <= probability <= 1:
                points[observed_at] = float(probability)
        return sorted(points.items())


def iso_timestamp(when: int) -> str:
    return datetime.fromtimestamp(when, tz=timezone.utc).isoformat().replace("+00:00", "Z")
