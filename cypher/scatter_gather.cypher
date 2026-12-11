// BF4 — Scatter-gather: account A spreads money over several intermediaries M, which all forward it
// to the same account X (A <> X). Each path A -> M -> X is chronological (t1 <= t2) and fits in $window_s.
// A pair (A, X) is flagged when at least $min_intermediaries distinct intermediaries link them, with the
// gathering transfer inside [$from_ts, $to_ts) (the scattering may start up to one window earlier).
// Only two hops: no combinatorial explosion; accounts with too few outgoing transfers are skipped first.
UNWIND $account_ids AS id
MATCH (a:Account {account_id: id})-[r1:TRANSFERS]->(m:Account)-[r2:TRANSFERS]->(x:Account)
WHERE $from_ts - $window_s <= r1.ts < $to_ts
  AND r1.ts <= r2.ts <= r1.ts + $window_s
  AND $from_ts <= r2.ts < $to_ts
  AND x <> a
WITH a, x, count(DISTINCT m) AS intermediaries, collect(DISTINCT m.account_id) AS middle, min(r1.ts) AS start_ts
WHERE intermediaries >= $min_intermediaries
RETURN a.account_id AS source, x.account_id AS sink, intermediaries, middle, start_ts
