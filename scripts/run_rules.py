"""US-04 to US-06 — Run the Cypher detection rules on one period and save the flagged accounts.

Usage: python scripts/run_rules.py --split test [--rules fan_out fan_in] [--window-hours 96] [--min-counterparties N]
Output: data/processed/rules/<rule>_<split>.parquet (one row per flagged account).
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from dotenv import load_dotenv
from neo4j import GraphDatabase, Query

from prepare_data import CUTOFF, TAIL_START

log = logging.getLogger("run_rules")

DATABASE = "neo4j"
CYPHER_DIR = Path(__file__).resolve().parent.parent / "cypher"
DATA_START = datetime(2022, 9, 1, tzinfo=timezone.utc)
PERIODS = {"train": (DATA_START, CUTOFF), "test": (CUTOFF, TAIL_START)}
QUERY_TIMEOUT_S = 900
# Thresholds calibrated on the train period (best F1, then fewest alerts) — see docs/DECISIONS.md D-07.
MIN_COUNTERPARTIES = {"fan_out": 8, "fan_in": 6}


def run_rule(driver, rule: str, params: dict) -> pl.DataFrame:
    query = Query((CYPHER_DIR / f"{rule}.cypher").read_text(encoding="utf-8"), timeout=QUERY_TIMEOUT_S)
    records = driver.execute_query(query, params, database_=DATABASE, routing_="r").records
    return pl.DataFrame([r.data() for r in records], schema={
        "account_id": pl.String, "max_counterparties": pl.Int64, "first_window_ts": pl.Int64,
    })


def main(split: str, rules: list[str], window_hours: int, min_counterparties: int | None, out_dir: Path) -> None:
    load_dotenv()
    start, end = PERIODS[split]
    base_params = {"from_ts": int(start.timestamp()), "to_ts": int(end.timestamp()), "window_hours": window_hours}
    out_dir.mkdir(parents=True, exist_ok=True)
    auth = (os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"])
    with GraphDatabase.driver(os.environ["NEO4J_URI"], auth=auth) as driver:
        driver.verify_connectivity()
        for rule in rules:
            params = base_params | {"min_counterparties": min_counterparties or MIN_COUNTERPARTIES[rule]}
            began = time.perf_counter()
            flagged = run_rule(driver, rule, params)
            flagged.write_parquet(out_dir / f"{rule}_{split}.parquet")
            log.info("%s on %s (min %s counterparties in %sh): %s accounts flagged in %.1fs", rule, split,
                     params["min_counterparties"], window_hours, f"{flagged.height:,}", time.perf_counter() - began)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("neo4j").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=PERIODS, required=True)
    parser.add_argument("--rules", nargs="+", default=["fan_out", "fan_in"])
    parser.add_argument("--window-hours", type=int, default=96)
    parser.add_argument("--min-counterparties", type=int, default=None, help="override the calibrated per-rule threshold")
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed/rules"))
    args = parser.parse_args()
    main(args.split, args.rules, args.window_hours, args.min_counterparties, args.out_dir)
