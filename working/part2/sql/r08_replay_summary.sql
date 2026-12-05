-- R08 Renewal Desk replay summary (as-of safe). Input: tool/build/out/renewals_replay.parquet,
-- written by tool/renewals/replay.py. Run from the case folder:
--   duckdb -f part2/sql/r08_replay_summary.sql
.mode markdown
CREATE VIEW r AS SELECT * FROM 'tool/build/out/renewals_replay.parquet';
SELECT band, count(*) renewals, count(*) FILTER (WHERE churned) churned,
  round(100.0*count(*) FILTER (WHERE churned)/count(*),1) churn_pct,
  coalesce(sum(arr) FILTER (WHERE churned),0) arr_lost
FROM r GROUP BY 1 ORDER BY 1;
SELECT count(*) FILTER (WHERE churned) churned, count(*) FILTER (WHERE churned AND band='red') caught_red,
  round(100.0*sum(arr) FILTER (WHERE churned AND band='red')/sum(arr) FILTER (WHERE churned),1) pct_arr_caught,
  count(*) FILTER (WHERE band='red' AND NOT churned) red_renewed
FROM r;
