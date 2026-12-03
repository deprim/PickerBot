"""SQLite history and per-provider checkpoints."""

import json
import sqlite3
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from .domain import Record

SCHEMA = """
CREATE TABLE IF NOT EXISTS matches (
    match_id INTEGER PRIMARY KEY,
    start_time INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS matches_start_time ON matches(start_time, match_id);
CREATE TABLE IF NOT EXISTS market_events (
    event_id TEXT PRIMARY KEY,
    start_time INTEGER NOT NULL,
    payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS market_events_start_time ON market_events(start_time, event_id);
CREATE TABLE IF NOT EXISTS coverage (
    source TEXT NOT NULL,
    day TEXT NOT NULL,
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY (source, day)
);
CREATE TABLE IF NOT EXISTS match_market_links (
    match_id INTEGER PRIMARY KEY REFERENCES matches(match_id),
    event_id TEXT NOT NULL REFERENCES market_events(event_id),
    market_id TEXT NOT NULL UNIQUE,
    map_number INTEGER NOT NULL,
    radiant_token_id TEXT NOT NULL,
    dire_token_id TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS price_points (
    market_id TEXT NOT NULL,
    token_id TEXT NOT NULL,
    observed_at INTEGER NOT NULL,
    probability REAL NOT NULL CHECK (probability BETWEEN 0.0 AND 1.0),
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY (market_id, token_id, observed_at)
);
CREATE TABLE IF NOT EXISTS price_windows (
    market_id TEXT NOT NULL,
    window_start INTEGER NOT NULL,
    window_end INTEGER NOT NULL,
    fetched_at INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (market_id, window_start, window_end)
);
"""

SOURCES = {"matches": ("matches", "match_id"), "events": ("market_events", "event_id")}
RETRY_WINDOW_SECONDS = 24 * 3600


class HistoryStore:
    def __init__(self, path: str | Path) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
            with self.db:
                columns = {row["name"] for row in self.db.execute("PRAGMA table_info(price_windows)")}
                if "attempts" not in columns:
                    self.db.execute("ALTER TABLE price_windows ADD COLUMN attempts INTEGER NOT NULL DEFAULT 1")
                # Refresh event dates from snapshots that predate final series score capture.
                self.db.execute("DELETE FROM coverage WHERE source='events'")
                self.db.execute("PRAGMA user_version=1")

    def close(self) -> None:
        self.db.close()

    def pending_days(self, source: str, today: date, days: int, refresh: int, limit: int) -> list[date]:
        oldest = today - timedelta(days=days - 1)
        completed = {}
        for row in self.db.execute(
            "SELECT day, fetched_at FROM coverage WHERE source=? AND day>=?", (source, oldest.isoformat()),
        ):
            day = date.fromisoformat(row["day"])
            next_midnight = datetime.combine(day + timedelta(days=1), time.min, tzinfo=timezone.utc)
            completed[day] = row["fetched_at"] >= next_midnight.timestamp()
        recent = today - timedelta(days=refresh)
        order = [today - timedelta(days=offset) for offset in range(days)]
        return [day for day in order if day > recent or not completed.get(day, False)][:limit]

    def save_day(self, source: str, day: date, records: list[Record], fetched_at: int) -> None:
        table, field = SOURCES[source]
        with self.db:
            self.db.executemany(
                f"""INSERT INTO {table} ({field}, start_time, payload) VALUES (?, ?, ?)
                    ON CONFLICT({field}) DO UPDATE SET start_time=excluded.start_time, payload=excluded.payload""",
                [(item[field], item["start_time"], json.dumps(item, ensure_ascii=False, separators=(",", ":")))
                 for item in records],
            )
            self.db.execute(
                """INSERT INTO coverage (source, day, fetched_at) VALUES (?, ?, ?)
                   ON CONFLICT(source, day) DO UPDATE SET fetched_at=excluded.fetched_at""",
                (source, day.isoformat(), fetched_at),
            )

    def matches(self) -> list[Record]:
        return [json.loads(row["payload"]) for row in self.db.execute(
            "SELECT payload FROM matches ORDER BY start_time, match_id",
        )]

    def events(self) -> list[Record]:
        return [json.loads(row["payload"]) for row in self.db.execute(
            "SELECT payload FROM market_events ORDER BY start_time, event_id",
        )]

    def matches_missing_role_evidence(self, limit: int) -> list[int]:
        return [row["match_id"] for row in self.db.execute(
            """SELECT m.match_id FROM matches m
               WHERE EXISTS (
                 SELECT 1 FROM json_each(m.payload, '$.players') p
                 WHERE json_type(p.value, '$.last_hits_at_10') IS NULL
               )
               ORDER BY m.start_time DESC, m.match_id DESC LIMIT ?""",
            (limit,),
        )]

    def save_role_evidence(self, match_ids: list[int], evidence: dict[tuple[int, int], int | None]) -> None:
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            for match_id in match_ids:
                row = self.db.execute("SELECT payload FROM matches WHERE match_id=?", (match_id,)).fetchone()
                record = json.loads(row["payload"])
                for player in record["players"]:
                    if "last_hits_at_10" not in player:
                        player["last_hits_at_10"] = evidence.get((match_id, player["player_slot"]))
                self.db.execute("UPDATE matches SET payload=? WHERE match_id=?", (
                    json.dumps(record, ensure_ascii=False, separators=(",", ":")), match_id,
                ))

    def save_links(self, links: list[Record]) -> None:
        with self.db:
            self.db.execute("DELETE FROM match_market_links")
            self.db.executemany(
                """INSERT INTO match_market_links
                   (match_id, event_id, market_id, map_number, radiant_token_id, dire_token_id)
                   VALUES (:match_id, :event_id, :market_id, :map_number, :radiant_token_id, :dire_token_id)""",
                links,
            )

    def price_window_due(self, market_id: str, start: int, end: int, now: int) -> bool:
        window = self.db.execute(
            """SELECT fetched_at, attempts FROM price_windows
               WHERE market_id=? AND window_start=? AND window_end=?""",
            (market_id, start, end),
        ).fetchone()
        if window is None:
            return True
        if window["attempts"] >= 2 or now < window["fetched_at"] + RETRY_WINDOW_SECONDS:
            return False
        token_count = self.db.execute(
            """SELECT COUNT(DISTINCT token_id) FROM price_points
               WHERE market_id=? AND observed_at BETWEEN ? AND ?""",
            (market_id, start, end),
        ).fetchone()[0]
        return token_count < 2

    def save_price_window(self, market_id: str, start: int, end: int,
                          points: dict[str, list[tuple[int, float]]], fetched_at: int) -> None:
        with self.db:
            self.db.executemany(
                """INSERT INTO price_points VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(market_id, token_id, observed_at)
                   DO UPDATE SET probability=excluded.probability, fetched_at=excluded.fetched_at""",
                [(market_id, token, instant, probability, fetched_at)
                 for token, observation in points.items() for instant, probability in observation],
            )
            self.db.execute(
                """INSERT INTO price_windows (market_id, window_start, window_end, fetched_at) VALUES (?, ?, ?, ?)
                   ON CONFLICT(market_id, window_start, window_end)
                   DO UPDATE SET fetched_at=excluded.fetched_at, attempts=price_windows.attempts+1""",
                (market_id, start, end, fetched_at),
            )

    def counts(self) -> dict[str, int]:
        tables = ("matches", "market_events", "match_market_links", "price_windows", "price_points")
        return {name: self.db.execute(f"SELECT COUNT(*) FROM {name}").fetchone()[0] for name in tables}
