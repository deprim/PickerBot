"""Chronological CLOB observations for the model evaluation cohorts."""

import sqlite3

from .timing import prediction_instant

DRAFT_CUTOFF = "draft_cutoff"
START_TIME_PROXY = "start_time_proxy"
MAX_QUOTE_AGE_SECONDS = 600
MAX_PAIR_SKEW_SECONDS = 60


def market_prices(db: sqlite3.Connection, match_ids: set[int]) -> dict[int, dict]:
    """Select the most recent past observation for each token on the same map."""
    if not match_ids:
        return {}
    matches = db.execute("""
        SELECT l.match_id, l.market_id, l.radiant_token_id, l.dire_token_id, m.start_time,
               CASE WHEN json_type(m.payload, '$.draft_completed_at') = 'integer'
                    THEN json_extract(m.payload, '$.draft_completed_at') END,
               json_extract(m.payload, '$.end_time_estimate')
        FROM match_market_links l JOIN matches m USING (match_id)
    """)
    result = {}
    for match_id, market_id, radiant_token, dire_token, start, verified_draft_end, game_end in matches:
        if match_id not in match_ids:
            continue
        cutoff, is_exact = prediction_instant(start, verified_draft_end, game_end)
        radiant = latest_price(db, market_id, radiant_token, cutoff)
        dire = latest_price(db, market_id, dire_token, cutoff)
        if radiant is None or dire is None or abs(radiant[0] - dire[0]) > MAX_PAIR_SKEW_SECONDS:
            continue
        total = radiant[1] + dire[1]
        if total <= 0:
            continue
        result[match_id] = {
            "cohort": DRAFT_CUTOFF if is_exact else START_TIME_PROXY,
            "market_id": market_id,
            "cutoff": cutoff,
            "probability": radiant[1] / total,
            "radiant_observed_at": radiant[0],
            "dire_observed_at": dire[0],
            "radiant_price": radiant[1],
            "dire_price": dire[1],
        }
    return result


def latest_price(db: sqlite3.Connection, market_id: str, token_id: str, cutoff: int):
    return db.execute("""
        SELECT observed_at, probability FROM price_points
        WHERE market_id = ? AND token_id = ? AND observed_at BETWEEN ? AND ?
        ORDER BY observed_at DESC LIMIT 1
    """, (market_id, token_id, cutoff - MAX_QUOTE_AGE_SECONDS, cutoff)).fetchone()
