// BF2 — Fan-out: accounts that send money to at least $min_counterparties distinct accounts
// within a time window of $window_hours, between $from_ts (included) and $to_ts (excluded).
// Hopping windows of length W shifted by W/2: any burst lasting <= W/2 falls entirely in one window,
// and every account is scanned once (linear cost, even for hubs).
MATCH (a:Account)
WHERE COUNT { (a)-[:TRANSFERS]->() } >= $min_counterparties
MATCH (a)-[t:TRANSFERS]->(b:Account)
WHERE $from_ts <= t.ts < $to_ts
WITH a, b, t.ts AS ts, $window_hours * 3600 AS w
UNWIND [0, w / 2] AS offset
WITH a, ts, b, toInteger(floor(toFloat(ts - offset) / w)) AS bucket, offset
WITH a, offset, bucket, count(DISTINCT b) AS counterparties, min(ts) AS window_start
WHERE counterparties >= $min_counterparties
RETURN a.account_id AS account_id,
       max(counterparties) AS max_counterparties,
       min(window_start) AS first_window_ts
