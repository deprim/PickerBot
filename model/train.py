"""Fit, backtest, and export PickerBot models from a collected SQLite archive."""

import argparse
import gzip
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory

from .features import FEATURE_LABELS, FEATURE_SETS, historical_rows
from .market import market_prices
from .report import DRAFT_ABLATION, plot_calibration, summarize, write_report
from .training import fit_deployment, walk_forward


def utc_timestamp(value: str) -> int:
    try:
        when = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if when.tzinfo is None:
            raise ValueError
        return int(when.timestamp())
    except (ValueError, OverflowError):
        raise argparse.ArgumentTypeError("Use an ISO-8601 timestamp with timezone") from None


def read_matches(db: sqlite3.Connection, as_of: int) -> list[dict]:
    return [json.loads(payload) for payload, in db.execute(
        "SELECT payload FROM matches WHERE start_time < ? ORDER BY start_time, match_id", (as_of,),
    )]


def dump_json(path: Path, payload: dict) -> None:
    with path.open("w", encoding="utf-8") as file:
        json.dump(payload, file, ensure_ascii=False, allow_nan=False, indent=2)
        file.write("\n")


def save_outputs(output: Path, summary: dict, predictions: list[dict], quotes: dict[int, dict],
                 coefficients: dict, state: dict) -> None:
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="model-", dir=output) as temp_path:
        temp = Path(temp_path)
        dump_json(temp / "coefficients.json", coefficients)
        dump_json(temp / "metrics.json", summary)
        with (temp / "feature-state.json.gz").open("wb") as target:
            with TextIOWrapper(gzip.GzipFile(filename="", fileobj=target, mode="wb", mtime=0),
                               encoding="utf-8") as file:
                json.dump(state, file, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        with (temp / "predictions.jsonl").open("w", encoding="utf-8") as file:
            for row in predictions:
                record = {**row, "market": quotes.get(row["match_id"])}
                file.write(json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n")
        write_report(summary, summary["data"], temp / "report.md")
        plot_calibration(summary, temp / "calibration.png")
        for path in temp.iterdir():
            path.replace(output / path.name)


def run(source: Path, output: Path, as_of: int) -> dict:
    with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        matches = read_matches(db, as_of)
        print(f"Building point-in-time features for {len(matches)} historical maps", flush=True)
        rows, state = historical_rows(matches, as_of)
        eligible = [row for row in rows if row["available_at"] < as_of]
        evaluation_sets = {
            **FEATURE_SETS,
            DRAFT_ABLATION: FEATURE_SETS["team_baseline"] + FEATURE_SETS["draft_only"],
        }
        predictions, folds = walk_forward(eligible, evaluation_sets)
        if not predictions or any(fold["train_n"] == 0 or fold["calibration_n"] == 0 for fold in folds):
            raise ValueError("Insufficient dated history for independent walk-forward training and calibration")
        quotes = market_prices(db, {row["match_id"] for row in predictions})
    summary = summarize(predictions, folds, quotes)
    summary["data"] = {"archive_n": len(matches), "eligible_n": len(eligible), "as_of": as_of}
    models = fit_deployment(eligible, FEATURE_SETS, as_of)
    if any(model["train_n"] == 0 or model["calibration_n"] == 0 for model in models.values()):
        raise ValueError("Insufficient independent training or calibration observations for export")
    print(f"Scored {len(predictions)} out-of-fold maps in {len(folds)} periods", flush=True)
    frozen_state = state.export(as_of)
    coefficients = {
        "schema_version": 1,
        "generated_at": as_of,
        "main_model": "players_draft",
        "feature_labels": FEATURE_LABELS,
        "stars": summary["stars"],
        "models": models,
    }
    save_outputs(output, summary, predictions, quotes, coefficients, frozen_state)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Run walk-forward fitting and export calibrated Dota models.")
    parser.add_argument("--db", type=Path, default=Path(".pickerbot/history.sqlite3"))
    parser.add_argument("--out", type=Path, default=Path(".pickerbot/model"))
    parser.add_argument("--as-of", type=utc_timestamp, default=int(datetime.now(timezone.utc).timestamp()))
    args = parser.parse_args()
    try:
        summary = run(args.db, args.out, args.as_of)
    except (ValueError, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({"overall": summary["overall"]["metrics"],
                      "market_n": {key: value["n"] for key, value in summary["market"].items()}},
                     sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
