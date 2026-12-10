"""US-02 — Clean the raw IBM AML (HI-Small) files into Parquet for ML and CSV for neo4j-admin import.

Applies decisions D-01 to D-05 of docs/DECISIONS.md.
Usage: python scripts/prepare_data.py [--raw-dir data] [--out-dir data/processed]
"""

from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

log = logging.getLogger("prepare_data")

CUTOFF = datetime(2022, 9, 8, tzinfo=timezone.utc)
TAIL_START = datetime(2022, 9, 11, tzinfo=timezone.utc)
USD = "US Dollar"

RAW_COLUMNS = [
    "timestamp", "from_bank", "from_account", "to_bank", "to_account",
    "amount_received", "receiving_currency", "amount_paid", "payment_currency",
    "payment_format", "is_laundering",
]
TEXT_COLUMNS = {c: pl.String for c in ("from_bank", "from_account", "to_bank", "to_account")}


def load_transactions(path: Path) -> pl.LazyFrame:
    return (
        pl.scan_csv(path, has_header=False, skip_rows=1, new_columns=RAW_COLUMNS, schema_overrides=TEXT_COLUMNS)
        .with_columns(
            pl.col("timestamp").str.strptime(pl.Datetime("ms"), "%Y/%m/%d %H:%M").dt.replace_time_zone("UTC"),
            pl.col("from_bank", "to_bank").cast(pl.UInt32),
            pl.col("is_laundering").cast(pl.Int8),
        )
        .with_columns(
            from_id=pl.format("{}_{}", "from_bank", "from_account"),
            to_id=pl.format("{}_{}", "to_bank", "to_account"),
        )
    )


def assign_split(lf: pl.LazyFrame) -> pl.LazyFrame:
    ts = pl.col("timestamp")
    return lf.with_columns(
        split=pl.when(ts < CUTOFF).then(pl.lit("train")).when(ts < TAIL_START).then(pl.lit("test")).otherwise(pl.lit("tail")),
        is_self_loop=pl.col("from_id") == pl.col("to_id"),
        ts=ts.dt.epoch("s"),
    ).drop("timestamp")


def estimate_usd_rates(df: pl.DataFrame) -> dict[str, float]:
    valid = (pl.col("amount_paid") > 0) & (pl.col("amount_received") > 0)
    paid_in_foreign = df.filter(
        valid & (pl.col("receiving_currency") == USD) & (pl.col("payment_currency") != USD)
    ).select(currency="payment_currency", rate=pl.col("amount_received") / pl.col("amount_paid"))
    received_in_foreign = df.filter(
        valid & (pl.col("payment_currency") == USD) & (pl.col("receiving_currency") != USD)
    ).select(currency="receiving_currency", rate=pl.col("amount_paid") / pl.col("amount_received"))
    rates = pl.concat([paid_in_foreign, received_in_foreign]).group_by("currency").agg(pl.col("rate").median())
    return dict(zip(rates["currency"], rates["rate"])) | {USD: 1.0}


def add_amount_usd(df: pl.DataFrame, usd_rates: dict[str, float]) -> pl.DataFrame:
    return df.with_columns(
        amount_usd=pl.col("amount_paid") * pl.col("payment_currency").replace_strict(usd_rates, return_dtype=pl.Float64)
    )


def account_labels(df: pl.DataFrame) -> pl.DataFrame:
    """One row per (account, split) where the account is active; label = 1 if it took part in any laundering transaction."""
    active = df.filter(pl.col("split") != "tail")
    roles = pl.concat([
        active.select("split", "is_laundering", account_id="from_id"),
        active.select("split", "is_laundering", account_id="to_id"),
    ])
    return roles.group_by("account_id", "split").agg(label=pl.col("is_laundering").max()).sort("split", "account_id")


def load_accounts(path: Path) -> pl.DataFrame:
    return (
        pl.read_csv(path, schema_overrides={"Bank ID": pl.UInt32, "Account Number": pl.String, "Entity ID": pl.String})
        .rename({"Bank Name": "bank_name", "Bank ID": "bank_id", "Account Number": "account",
                 "Entity ID": "entity_id", "Entity Name": "entity_name"})
        .with_columns(
            account_id=pl.format("{}_{}", "bank_id", "account"),
            entity_type=pl.col("entity_name").str.replace(r"\s*#\d+$", ""),
        )
    )


def graph_transfers(df: pl.DataFrame) -> pl.DataFrame:
    """Edges loaded into Neo4j: no self-loops (D-03), no simulator tail (D-05), no label (kept out of the database)."""
    return df.filter(~pl.col("is_self_loop") & (pl.col("split") != "tail")).select(
        pl.col("from_id").alias(":START_ID(Account)"),
        pl.col("to_id").alias(":END_ID(Account)"),
        pl.col("ts").alias("ts:long"),
        pl.col("amount_usd").alias("amount_usd:double"),
        pl.col("amount_paid").alias("amount_paid:double"),
        "payment_currency",
        "payment_format",
    )


def graph_accounts(accounts: pl.DataFrame, transfers: pl.DataFrame) -> pl.DataFrame:
    used = pl.concat([
        transfers.select(account_id=":START_ID(Account)"),
        transfers.select(account_id=":END_ID(Account)"),
    ]).unique()
    missing = used.join(accounts, on="account_id", how="anti").height
    if missing:
        raise ValueError(f"{missing} accounts used in transfers are missing from the accounts file")
    return accounts.join(used, on="account_id", how="semi").select(
        pl.col("account_id").alias("account_id:ID(Account)"),
        pl.col("bank_id").alias("bank_id:int"),
        "bank_name",
        "entity_id",
        "entity_type",
    )


def main(raw_dir: Path, out_dir: Path) -> None:
    start = time.perf_counter()
    neo4j_dir = out_dir / "neo4j"
    neo4j_dir.mkdir(parents=True, exist_ok=True)

    tx = assign_split(load_transactions(raw_dir / "HI-Small_Trans.csv")).collect()
    log.info("Loaded %s transactions", f"{tx.height:,}")

    usd_rates = estimate_usd_rates(tx.filter(pl.col("split") == "train"))
    tx = add_amount_usd(tx, usd_rates)
    pl.DataFrame({"currency": list(usd_rates), "usd_rate": list(usd_rates.values())}).sort("currency").write_csv(out_dir / "fx_rates.csv")

    tx.write_parquet(out_dir / "transactions.parquet")
    labels = account_labels(tx)
    labels.write_parquet(out_dir / "account_labels.parquet")

    accounts = load_accounts(raw_dir / "HI-Small_accounts.csv")
    accounts.write_parquet(out_dir / "accounts.parquet")

    transfers = graph_transfers(tx)
    nodes = graph_accounts(accounts, transfers)
    transfers.write_csv(neo4j_dir / "transfers.csv")
    nodes.write_csv(neo4j_dir / "accounts.csv")

    summary = tx.group_by("split").agg(transactions=pl.len(), laundering=pl.col("is_laundering").sum()).sort("split")
    label_summary = labels.group_by("split").agg(accounts=pl.len(), positive=pl.col("label").sum()).sort("split")
    log.info("Transactions per split:\n%s", summary)
    log.info("Account labels per split:\n%s", label_summary)
    log.info("Neo4j import: %s nodes, %s relationships", f"{nodes.height:,}", f"{transfers.height:,}")
    log.info("Done in %.1fs -> %s", time.perf_counter() - start, out_dir)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--raw-dir", type=Path, default=Path("data"))
    parser.add_argument("--out-dir", type=Path, default=Path("data/processed"))
    args = parser.parse_args()
    main(args.raw_dir, args.out_dir)
