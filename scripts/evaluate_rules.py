"""US-07 — Baseline 1: precision, recall, F1 and alert count of the Cypher rules alone, on one period.

Reads the outputs of run_rules.py (no Neo4j query) and the account labels of prepare_data.py.
Usage: python scripts/evaluate_rules.py [--split test] [--out reports/baseline1_rules.csv]
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path

import polars as pl

log = logging.getLogger("evaluate_rules")

RULES = ["fan_out", "fan_in", "cycles", "scatter_gather"]


def scores(flagged: set[str], positives: set[str]) -> dict:
    tp = len(flagged & positives)
    precision = tp / len(flagged) if flagged else 0.0
    recall = tp / len(positives) if positives else 0.0
    f1 = 2 * precision * recall / (precision + recall) if tp else 0.0
    return {"alerts": len(flagged), "true_positives": tp, "precision": round(precision, 4),
            "recall": round(recall, 4), "f1": round(f1, 4)}


def main(split: str, processed: Path, out: Path) -> None:
    labels = pl.read_parquet(processed / "account_labels.parquet").filter(pl.col("split") == split)
    positives = set(labels.filter(pl.col("label") == 1)["account_id"])
    flagged = {rule: set(pl.read_parquet(processed / "rules" / f"{rule}_{split}.parquet")["account_id"]) for rule in RULES}

    rows = [{"method": rule} | scores(accounts, positives) for rule, accounts in flagged.items()]
    any_rule = set().union(*flagged.values())
    rows.append({"method": "any_rule"} | scores(any_rule, positives))
    votes = pl.DataFrame({"account_id": [a for accounts in flagged.values() for a in accounts]}).group_by("account_id").len()
    rows.append({"method": "at_least_2_rules"} | scores(set(votes.filter(pl.col("len") >= 2)["account_id"]), positives))

    table = pl.DataFrame(rows).with_columns(pl.lit(split).alias("split"), pl.lit(len(positives)).alias("positives"))
    out.parent.mkdir(parents=True, exist_ok=True)
    table.write_csv(out)
    with pl.Config(tbl_rows=-1, tbl_hide_dataframe_shape=True, tbl_hide_column_data_types=True):
        log.info("Baseline 1 on %s (%s positive accounts out of %s):\n%s", split, f"{len(positives):,}",
                 f"{labels.height:,}", table.drop("split", "positives"))
    log.info("Saved to %s", out)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--split", choices=["train", "test"], default="test")
    parser.add_argument("--processed", type=Path, default=Path("data/processed"))
    parser.add_argument("--out", type=Path, default=Path("reports/baseline1_rules.csv"))
    args = parser.parse_args()
    main(args.split, args.processed, args.out)
