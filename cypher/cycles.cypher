// BF3 — Chronological cycles: money leaves an account and comes back to it through 1 to (max_hops - 1)
// intermediaries, with t1 <= t2 <= ... <= tn, all within $window_s seconds of the first transfer.
// The closing transfer must fall in [$from_ts, $to_ts); earlier transfers may start up to one window
// before $from_ts (the past is known at detection time, the future never is).
// Two cuts keep the search tractable: a start transfer is skipped when no money comes back to the account
// within the window (EXISTS), and paths that go back in time are pruned during expansion (allReduce).
// {MAX_REST} is replaced by the runner with a validated integer: Cypher quantifiers cannot be parameters.
CYPHER 25
UNWIND $account_ids AS id
MATCH (a:Account {account_id: id})-[r0:TRANSFERS]->(b:Account)
WHERE $from_ts - $window_s <= r0.ts < $to_ts
  AND EXISTS {
    (a)<-[back:TRANSFERS]-()
    WHERE r0.ts <= back.ts <= r0.ts + $window_s AND $from_ts <= back.ts < $to_ts
  }
MATCH p = (b)-[rs:TRANSFERS WHERE r0.ts <= rs.ts <= r0.ts + $window_s AND rs.ts < $to_ts]->{1,{MAX_REST}}(a)
WHERE allReduce(acc = r0.ts, r IN rs | CASE WHEN r.ts >= acc THEN r.ts ELSE -1 END, acc >= 0)
  AND rs[-1].ts >= $from_ts
RETURN [n IN nodes(p) | n.account_id] AS accounts, size(rs) + 1 AS length, r0.ts AS start_ts, rs[-1].ts AS end_ts
