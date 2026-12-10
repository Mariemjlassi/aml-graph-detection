"""US-03 — Create the graph schema (constraint + indexes) and check that indexed queries are fast.

Run after scripts/load_neo4j.ps1, with Neo4j started. Credentials come from .env.
"""

from __future__ import annotations

import logging
import os
import time

from dotenv import load_dotenv
from neo4j import GraphDatabase

log = logging.getLogger("neo4j_schema")

DATABASE = "neo4j"
SCHEMA = [
    "CREATE CONSTRAINT account_id_unique IF NOT EXISTS FOR (a:Account) REQUIRE a.account_id IS UNIQUE",
    "CREATE INDEX transfers_ts IF NOT EXISTS FOR ()-[t:TRANSFERS]-() ON (t.ts)",
]
LOOKUP = "MATCH (a:Account {account_id: $id})-[t:TRANSFERS]-() RETURN count(t) AS degree"
MAX_SECONDS = 2.0


def plan_operators(plan) -> set[str]:
    return {plan["operatorType"].split("@")[0]} | {op for child in plan.get("children", []) for op in plan_operators(child)}


def main() -> None:
    load_dotenv()
    auth = (os.environ["NEO4J_USER"], os.environ["NEO4J_PASSWORD"])
    with GraphDatabase.driver(os.environ["NEO4J_URI"], auth=auth) as driver:
        driver.verify_connectivity()

        for statement in SCHEMA:
            driver.execute_query(statement, database_=DATABASE)
        driver.execute_query("CALL db.awaitIndexes(600)", database_=DATABASE)
        log.info("Constraint and indexes online")

        nodes = driver.execute_query("MATCH (a:Account) RETURN count(a) AS n", database_=DATABASE, routing_="r").records[0]["n"]
        rels = driver.execute_query("MATCH ()-[t:TRANSFERS]->() RETURN count(t) AS n", database_=DATABASE, routing_="r").records[0]["n"]
        log.info("Graph: %s Account nodes, %s TRANSFERS relationships", f"{nodes:,}", f"{rels:,}")

        sample_id = driver.execute_query("MATCH (a:Account) RETURN a.account_id AS id LIMIT 1", database_=DATABASE, routing_="r").records[0]["id"]
        summary = driver.execute_query("EXPLAIN " + LOOKUP, id=sample_id, database_=DATABASE, routing_="r").summary
        operators = plan_operators(summary.plan)
        if not any("IndexSeek" in op for op in operators):
            raise RuntimeError(f"Account lookup does not use the index: {sorted(operators)}")

        start = time.perf_counter()
        degree = driver.execute_query(LOOKUP, id=sample_id, database_=DATABASE, routing_="r").records[0]["degree"]
        elapsed = time.perf_counter() - start
        log.info("Indexed lookup of %s (degree %s) in %.3fs", sample_id, degree, elapsed)
        if elapsed > MAX_SECONDS:
            raise RuntimeError(f"Indexed lookup took {elapsed:.2f}s (> {MAX_SECONDS}s)")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("neo4j").setLevel(logging.WARNING)
    main()
