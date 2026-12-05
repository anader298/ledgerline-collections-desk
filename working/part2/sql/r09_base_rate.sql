-- R09 Base rate: what renews with no brief at all (Q1 for Maya).
-- The replay covers history, when no desk existed, so every outcome here is "no intervention".
-- Inputs: tool/build/out/renewals_replay.parquet (scored 60 to 90 days ahead, as-of safe) and the
-- next contract term (starts the day after the term end) from customers.contracts for what was paid.
-- Run from the case folder:
--   duckdb -readonly dataroom.duckdb -f part2/sql/r09_base_rate.sql
.mode markdown
CREATE TEMP VIEW r AS SELECT * FROM read_parquet('tool/build/out/renewals_replay.parquet');
CREATE TEMP VIEW nx AS
SELECT r.*, c.arr AS next_arr, c.change_type AS next_change
FROM r LEFT JOIN customers.contracts c
  ON c.customer_id = r.customer_id AND c.term_start = r.renewal_date::DATE + 1;

-- 1. Red vs all: count, ARR up for renewal, renewed vs churned (ARR at the old price)
SELECT 'red' AS group_, count(*) renewals, sum(arr) arr_up,
  count(*) FILTER (WHERE NOT churned) renewed_n, sum(arr) FILTER (WHERE NOT churned) renewed_arr,
  round(100.0*sum(arr) FILTER (WHERE NOT churned)/sum(arr),1) renewed_pct_of_arr,
  count(*) FILTER (WHERE churned) churned_n, coalesce(sum(arr) FILTER (WHERE churned),0) churned_arr,
  round(100.0*coalesce(sum(arr) FILTER (WHERE churned),0)/sum(arr),1) churned_pct_of_arr
FROM nx WHERE band='red'
UNION ALL
SELECT 'all renewals', count(*), sum(arr), count(*) FILTER (WHERE NOT churned), sum(arr) FILTER (WHERE NOT churned),
  round(100.0*sum(arr) FILTER (WHERE NOT churned)/sum(arr),1),
  count(*) FILTER (WHERE churned), sum(arr) FILTER (WHERE churned),
  round(100.0*sum(arr) FILTER (WHERE churned)/sum(arr),1)
FROM nx
UNION ALL
SELECT 'amber', count(*), sum(arr), count(*) FILTER (WHERE NOT churned), sum(arr) FILTER (WHERE NOT churned),
  round(100.0*sum(arr) FILTER (WHERE NOT churned)/sum(arr),1),
  count(*) FILTER (WHERE churned), sum(arr) FILTER (WHERE churned),
  round(100.0*sum(arr) FILTER (WHERE churned)/sum(arr),1)
FROM nx WHERE band='amber'
UNION ALL
SELECT 'green', count(*), sum(arr), count(*) FILTER (WHERE NOT churned), sum(arr) FILTER (WHERE NOT churned),
  round(100.0*sum(arr) FILTER (WHERE NOT churned)/sum(arr),1),
  count(*) FILTER (WHERE churned), coalesce(sum(arr) FILTER (WHERE churned),0), 0.0
FROM nx WHERE band='green';

-- 2. Of the renewals that stayed: flat, expanded, or renewed at lower ARR (contraction).
--    old_arr = ARR of the term that ended; new_arr = ARR of the next term (what was actually renewed).
SELECT 'red' AS group_, next_change, count(*) n, sum(arr) old_arr, sum(next_arr) new_arr, sum(next_arr)-sum(arr) change_arr
FROM nx WHERE NOT churned AND band='red' GROUP BY 2
UNION ALL
SELECT 'all', next_change, count(*), sum(arr), sum(next_arr), sum(next_arr)-sum(arr)
FROM nx WHERE NOT churned GROUP BY 2
ORDER BY 1, 2;

-- 3. Roll-up: red renewed (stayed) ARR at the new price, and ARR given back through contraction
SELECT band, count(*) FILTER (WHERE NOT churned) stayed_n,
  sum(arr) FILTER (WHERE NOT churned) stayed_old_arr, sum(next_arr) FILTER (WHERE NOT churned) stayed_new_arr,
  count(*) FILTER (WHERE next_change='contraction') downgraded_n,
  coalesce(sum(arr - next_arr) FILTER (WHERE next_change='contraction'),0) arr_given_back,
  round(100.0*count(*) FILTER (WHERE next_change='contraction')/count(*) FILTER (WHERE NOT churned),1) pct_of_stayers_downgraded
FROM nx GROUP BY ROLLUP(band) ORDER BY band NULLS LAST;
