"""Daily collection entry point. Run with python3 -m history.collect."""

import argparse
import json
import sys
import time
from collections.abc import Callable, Iterable
from contextlib import closing
from datetime import date, datetime, timezone

from .domain import Record, match_markets
from .providers import JsonClient, OpenDota, Polymarket, ProviderError, RequestBudgetExceeded
from .store import HistoryStore

PRICE_HALF_WINDOW = 30 * 60


def collect_day(store: HistoryStore, source: str, day: date,
                fetch: Callable[[date], Iterable[Record]], fetched_at: int) -> int:
    records = list(fetch(day))
    store.save_day(source, day, records, fetched_at)
    return len(records)


def collect_price_window(store: HistoryStore, link: Record, start: int, end: int,
                         fetch: Callable[[str, int, int], list[tuple[int, float]]],
                         fetched_at: int) -> int:
    tokens = (link["radiant_token_id"], link["dire_token_id"])
    points = {token: fetch(token, start, end) for token in tokens}
    store.save_price_window(link["market_id"], start, end, points, fetched_at)
    return sum(map(len, points.values()))


def collect_catalogs(store: HistoryStore, today: date, args: argparse.Namespace,
                     dota: OpenDota, polymarket: Polymarket) -> list[str]:
    errors = []
    for source, fetch in (("matches", dota.matches), ("events", polymarket.events)):
        days = store.pending_days(source, today, args.lookback_days, args.refresh_days, args.max_days)
        items = finished = consecutive_errors = 0
        for day in days:
            try:
                items += collect_day(store, source, day, fetch, int(time.time()))
            except RequestBudgetExceeded as error:
                print(f"{source} {day}: {error}. Unfinished dates remain queued.", flush=True)
                break
            except ProviderError as error:
                errors.append(f"{source} {day}: {error}")
                consecutive_errors += 1
                if consecutive_errors >= 3:
                    break
                continue
            consecutive_errors = 0
            finished += 1
            if finished % 10 == 0:
                print(f"{source}: {finished}/{len(days)} dates, {items} records", flush=True)
        print(f"{source}: collected {items} records across {finished}/{len(days)} dates", flush=True)
    return errors


def enrich_roles(store: HistoryStore, dota: OpenDota) -> list[str]:
    # Older SQLite snapshots predate the optional minute-ten replay field.
    batch_size = 150
    pending = store.matches_missing_role_evidence(55 * batch_size)
    if not pending:
        return []
    updated = 0
    for offset in range(0, len(pending), batch_size):
        ids = pending[offset:offset + batch_size]
        try:
            evidence = dota.role_evidence(ids)
        except RequestBudgetExceeded as error:
            print(f"role evidence: {error}. Remaining matches stay queued.", flush=True)
            break
        except ProviderError as error:
            return [f"role evidence: {error}"]
        store.save_role_evidence(ids, evidence)
        updated += len(ids)
    print(f"role evidence: checked {updated}/{len(pending)} legacy matches", flush=True)
    return []


def collect_prices(store: HistoryStore, matches: list[Record], links: list[Record],
                   limit: int, polys: Polymarket) -> list[str]:
    if not limit:
        return []
    match_times = {record["match_id"]: record["start_time"] for record in matches}
    now = int(time.time())
    processed = points = 0
    errors = []
    for link in sorted(links, key=lambda row: match_times[row["match_id"]], reverse=True):
        if processed >= limit:
            break
        match_time = match_times[link["match_id"]]
        start, end = match_time - PRICE_HALF_WINDOW, match_time + PRICE_HALF_WINDOW
        if end > now or not store.price_window_due(link["market_id"], start, end, now):
            continue
        processed += 1
        try:
            points += collect_price_window(store, link, start, end, polys.prices, int(time.time()))
        except RequestBudgetExceeded as error:
            print(f"prices: {error}. Unfinished windows remain queued.", flush=True)
            break
        except ProviderError as error:
            errors.append(f"market {link['market_id']}: {error}")
            # A provider outage should not fan out into retries for every market.
            if len(errors) >= 3:
                break
    print(f"prices: {processed} attempted windows, {points} recorded observations", flush=True)
    return errors


def nonnegative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("expected an integer") from None
    if number < 0:
        raise argparse.ArgumentTypeError("expected a nonnegative integer")
    return number


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Collect pro Dota 2 maps and historical Polymarket observations.")
    parser.add_argument("--db", default=".pickerbot/history.sqlite3")
    parser.add_argument("--lookback-days", type=nonnegative_int, default=365)
    parser.add_argument("--max-days", type=nonnegative_int, default=40, help="maximum dates per source this run")
    parser.add_argument("--refresh-days", type=nonnegative_int, default=3, help="recent dates to revisit each run")
    parser.add_argument("--max-price-windows", type=nonnegative_int, default=100)
    args = parser.parse_args(argv)
    if not 1 <= args.lookback_days <= 730 or not 1 <= args.max_days <= 366:
        parser.error("lookback must be 1–730 dates and max-days must be 1–366")
    if args.refresh_days >= args.max_days:
        parser.error("refresh-days must be smaller than max-days to leave room for backfill")
    if args.max_price_windows > 300:
        parser.error("max-price-windows cannot exceed 300")

    dota_client = JsonClient("https://api.opendota.com/api", "OpenDota", min_interval=1.1, max_requests=600)
    gamma_client = JsonClient("https://gamma-api.polymarket.com", "Gamma", min_interval=0.1, max_requests=600)
    clob_client = JsonClient("https://clob.polymarket.com", "CLOB", min_interval=0.1, max_requests=620)
    dota, polys = OpenDota(dota_client), Polymarket(gamma_client, clob_client)
    today = datetime.now(timezone.utc).date()
    with closing(HistoryStore(args.db)) as store:
        errors = collect_catalogs(store, today, args, dota, polys)
        errors.extend(enrich_roles(store, dota))
        matches = store.matches()
        links = match_markets(matches, store.events())
        store.save_links(links)
        errors.extend(collect_prices(store, matches, links, args.max_price_windows, polys))
        summary = {**store.counts(), "requests": {
            client.name: client.requests for client in (dota_client, gamma_client, clob_client)
        }}
    print(json.dumps(summary, sort_keys=True), flush=True)
    for error in errors:
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
