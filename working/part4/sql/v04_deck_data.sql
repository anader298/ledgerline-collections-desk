-- V04 Chart data for the deck, written to part4/build/*.json. Run from ledgerline-case/:
--   duckdb -readonly dataroom.duckdb -c ".read part4/sql/v04_deck_data.sql"
.output /dev/null
.read part4/sql/v03_exit.sql
.output
-- Overdue after matching by month end, and disputed dollars (replay outputs)
COPY (SELECT m.month, m.overdue_after_matching overdue, coalesce(d.disputed_dollars,0) disputed
      FROM 'tool/build/out/eval_maya_monthly.parquet' m LEFT JOIN 'tool/build/out/eval_maya_disputed.parquet' d USING (month)
      WHERE m.month >= '2025-11' ORDER BY 1) TO 'part4/build/overdue.json' (FORMAT json, ARRAY true);
-- Waterfall, base case, $K: enterprise value added (cash-free: the one-time cash is NOT a step; it is shown separately)
COPY (WITH s AS (
  SELECT * FROM (VALUES
    (1,'Lead Desk ARR x3', (SELECT lead_arr*arr_mult FROM x WHERE scenario='2 base')),
    (2,'Renewal saves ARR x3', (SELECT renew_arr*arr_mult FROM x WHERE scenario='2 base')),
    (3,'Bad debt avoided x10', (SELECT coll_bad_debt_yr*ebitda_mult FROM x WHERE scenario='2 base')),
    (4,'Running cost x10', (SELECT run_cost_yr*ebitda_mult FROM x WHERE scenario='2 base'))) t(i,label,v)),
  c AS (SELECT i, label, v, sum(v) OVER (ORDER BY i) cum FROM s)
  SELECT i, label, round(v/1000,1) v_k, round(least(cum, cum - v)/1000,1) base_k, round(abs(v)/1000,1) bar_k, v < 0 neg FROM c
  UNION ALL SELECT 5, 'EV added', round(sum(v)/1000,1), 0, round(sum(v)/1000,1), false FROM s
  ORDER BY i) TO 'part4/build/waterfall.json' (FORMAT json, ARRAY true);
-- Scenario totals, $K: EV added (cash excluded), cash once (separate), hours upside (ASSUMED, separate)
COPY (SELECT scenario, round(ev_added/1000,0) ev_k, round(ev.cash_once/1000,0) cash_k, round(hours_upside_ev/1000,0) hours_upside_k,
             round(x.arr_added/1000,1) arr_k, round(x.run_cost_yr*x.ebitda_mult/1000,0) run_cost_k
      FROM ev JOIN x USING (scenario) ORDER BY 1) TO 'part4/build/scenarios.json' (FORMAT json, ARRAY true);
-- Renewal bands (EVAL_PART2.md table, read from the replay output)
COPY (SELECT band, count(*) renewals, count(*) FILTER (WHERE churned) churned, round(100.0*count(*) FILTER (WHERE churned)/count(*),1) churn_pct
      FROM 'tool/build/out/renewals_replay.parquet' GROUP BY 1) TO 'part4/build/bands.json' (FORMAT json, ARRAY true);
