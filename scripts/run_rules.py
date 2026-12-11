"""US-04 to US-06 — Run the Cypher detection rules on one period and save the flagged accounts.

Usage: python scripts/run_rules.py --split test [--rules fan_out fan_in cycles scatter_gather] [--window-hours 96]
                                   [--min-counterparties N] [--min-intermediaries N] [--max-hops 6] [--workers 6]
Output: data/processed/rules/<rule>_<split>.parquet (one row per flagged account),
        plus cycle_paths_<split>.parquet and scatter_gather_pairs_<split>.parquet (one row per detected
        pattern, for investigation and the demo).
"""

from __future__ import annotations

import argparse
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import polars as pl
from dotenv import load_dotenv
from neo4j import Driver, GraphDatabase, Query

from prepare_data import CUTOFF, TAIL_START

log = logging.getLogger("run_rules")

DATABASE = "neo4j"
CYPHER_DIR = Path(__file__).resolve().parent.parent / "cypher"
DATA_START = datetime(2022, 9, 1, tzinfo=timezone.utc)
PERIODS = {"train": (DATA_START, CUTOFF), "test": (CUTOFF, TAIL_START)}
QUERY_TIMEOUT_S = 900
# Thresholds calibrated on the train period (best F1, then fewest alerts) — see docs/DECISIONS.md D-07.
MIN_COUNTERPARTIES = {"fan_out": 8, "fan_in": 6}
MIN_INTERMEDIARIES = 3
CYCLE_CANDIDATES = """
MATCH (a:Account)
WHERE COUNT { (a)-[:TRANSFERS]->() } > 0 AND COUNT { (a)<-[:TRANSFERS]-() } > 0
RETURN a.account_id AS id
"""
SCATTER_CANDIDATES = """
MATCH (a:Account)
WHERE COUNT { (a)-[:TRANSFERS]->() } >= $min_intermediaries
RETURN a.account_id AS id
"""


def load_query(rule: str) -> str:
    return (CYPHER_DIR / f"{rule}.cypher").read_text(encoding="utf-8")


def records_to_frame(records, keys) -> pl.DataFrame:
    return pl.DataFrame({k: [r[k] for r in records] for k in keys})


def run_counterparty_rule(driver: Driver, rule: str, params: dict) -> pl.DataFrame:
    query = Query(load_query(rule), timeout=QUERY_TIMEOUT_S)
    records, _, keys = driver.execute_query(query, params, database_=DATABASE, routing_="r")
    return records_to_frame(records, keys)


def run_batched(driver: Driver, name: str, query: str, candidates: str, params: dict, workers: int) -> pl.DataFrame:
    """Split the candidate start accounts into batches and run them in parallel (one CPU per query in Community)."""
    query = Query(query, timeout=QUERY_TIMEOUT_S)
    ids = [r["id"] for r in driver.execute_query(candidates, params, database_=DATABASE, routing_="r").records]
    chunk = max(1, len(ids) // (workers * 8))
    batches = [ids[i:i + chunk] for i in range(0, len(ids), chunk)]

    def run_batch(batch: list[str]) -> pl.DataFrame:
        records, _, keys = driver.execute_query(query, params | {"account_ids": batch}, database_=DATABASE, routing_="r")
        return records_to_frame(records, keys)

    log.info("%s: %s candidate accounts in %s batches, %s workers", name, f"{len(ids):,}", len(batches), workers)
    frames, step = [], max(1, len(batches) // 10)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for done, future in enumerate(as_completed(pool.submit(run_batch, b) for b in batches), start=1):
            frames.append(future.result())
            if done % step == 0 or done == len(batches):
                log.info("%s: %d/%d batches done", name, done, len(batches))
    return pl.concat(frames, how="vertical_relaxed")


def run_cycles(driver: Driver, params: dict, max_hops: int, workers: int) -> tuple[pl.DataFrame, pl.DataFrame]:
    query = load_query("cycles").replace("{MAX_REST}", str(max_hops - 1))
    paths = run_batched(driver, "cycles", query, CYCLE_CANDIDATES, params, workers)
    if paths.is_empty():
        return pl.DataFrame(schema={"account_id": pl.String, "n_cycles": pl.UInt32, "min_cycle_length": pl.Int64,
                                    "first_cycle_ts": pl.Int64}), paths
    per_account = (
        paths.with_row_index("cycle_id")
        .explode("accounts")
        .unique(["cycle_id", "accounts"])
        .group_by(account_id="accounts")
        .agg(n_cycles=pl.len(), min_cycle_length=pl.col("length").min(), first_cycle_ts=pl.col("start_ts").min())
    )
    return per_account, paths


def run_scatter_gather(driver: Driver, params: dict, workers: int) -> tuple[pl.DataFrame, pl.DataFrame]:
    pairs = run_batched(driver, "scatter_gather", load_query("scatter_gather"), SCATTER_CANDIDATES, params, workers)
    if pairs.is_empty():
        return pl.DataFrame(schema={"account_id": pl.String, "n_patterns": pl.UInt32, "max_intermediaries": pl.Int64,
                                    "first_pattern_ts": pl.Int64}), pairs
    members = pairs.with_row_index("pattern_id").select(
        "pattern_id", "intermediaries", "start_ts",
        account_id=pl.concat_list(pl.col("source"), pl.col("sink"), pl.col("middle")),
    )
    per_account = (
        members.explode("account_id")
        .unique(["pattern_id", "account_id"])
        .group_by("account_id")
        .agg(n_patterns=pl.len(), max_intermediaries=pl.col("intermediaries").max(), first_pattern_ts=pl.col("start_ts").min())
    )
    return per_account, pairs


def main(split: str, rules: list[str], window_hours: int, min_counterparties: int | None,
         min_intermediaries: int | None, max_hops: int, workers: int, out_dir: Path) -> None:
    load_dotenv()
    start, end = PERIODS[split]
    base_params = {
        "from_ts": int(start.timestamp()),
        "to_ts": int(end.timestamp()),
        "window_hours": window_hours,
        "window_s": window_hours * 3600,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    auth = (os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"])
    with GraphDatabase.driver(os.environ["NEO4J_URI"], auth=auth, max_connection_pool_size=workers + 2) as driver:
        driver.verify_connectivity()
        for rule in rules:
            began = time.perf_counter()
            if rule == "cycles":
                flagged, paths = run_cycles(driver, base_params, max_hops, workers)
                paths.write_parquet(out_dir / f"cycle_paths_{split}.parquet")
                detail = f"max {max_hops} hops, {paths.height:,} cycles"
            elif rule == "scatter_gather":
                threshold = min_intermediaries or MIN_INTERMEDIARIES
                flagged, pairs = run_scatter_gather(driver, base_params | {"min_intermediaries": threshold}, workers)
                pairs.write_parquet(out_dir / f"scatter_gather_pairs_{split}.parquet")
                detail = f"min {threshold} intermediaries, {pairs.height:,} source/sink pairs"
            else:
                threshold = min_counterparties or MIN_COUNTERPARTIES[rule]
                flagged = run_counterparty_rule(driver, rule, base_params | {"min_counterparties": threshold})
                detail = f"min {threshold} counterparties"
            flagged.write_parquet(out_dir / f"{rule}_{split}.parquet")
            log.info("%s on %s (%s, %sh window): %s accounts flagged in %.1fs", rule, split, detail, window_hours,
                     f"{flagged.height:,}", time.perf_counter() - began)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("neo4j").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=PERIODS, required=True)
    rules = ["fan_out", "fan_in", "cycles", "scatter_gather"]
    parser.add_argument("--rules", nargs="+", choices=rules, default=rules)
    parser.add_argument("--window-hours", type=int, default=96)
    parser.add_argument("--min-counterparties", type=int, default=None, help="override the calibrated fan-out/fan-in threshold")
    parser.add_argument("--min-intermediaries", type=int, default=None, help="override the scatter-gather threshold")
    parser.add_argument("--max-hops", type=int, choices=range(2, 13), default=6, metavar="2..12")
    parser.add_argument("--workers", type=int, default=6)
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed/rules"))
    args = parser.parse_args()
    main(args.split, args.rules, args.window_hours, args.min_counterparties, args.min_intermediaries,
         args.max_hops, args.workers, args.out_dir)
