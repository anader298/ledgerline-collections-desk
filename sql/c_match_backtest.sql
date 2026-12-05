-- Workstream C backtest metrics. Every number in WORKLOG section C comes from here.
-- Parameters: $parquet (match_backtest.parquet), $start, $end (DATE window replayed),
-- $min_suggest, $min_ambiguous, $min_auto (minutes per item; assumptions, see WORKLOG C).
-- Statements are separated by a line holding only "-- @query <name>".

-- @query by_band
WITH b AS (SELECT * FROM read_parquet($parquet)), n AS (SELECT count(*) AS total FROM b)
SELECT band,
       count(*)                                                   AS receipts,
       count(*) FILTER (WHERE correct)                            AS top_correct,
       count(*) FILTER (WHERE NOT correct)                        AS top_wrong,
       count(*) FILTER (WHERE truth_in_candidates)                AS truth_in_candidates,
       round(100.0 * count(*) FILTER (WHERE correct) / count(*), 1)             AS precision_pct,
       round(100.0 * count(*) FILTER (WHERE truth_in_candidates) / count(*), 1) AS coverage_pct,
       round(100.0 * count(*) / any_value(n.total), 1)                          AS share_pct,
       round(100.0 * count(*) FILTER (WHERE correct) / any_value(n.total), 1)   AS recall_pct
FROM b, n GROUP BY band
ORDER BY list_position(['auto','suggest','ambiguous','none'], band);

-- @query by_method_band
SELECT method, band, count(*) AS receipts, count(*) FILTER (WHERE correct) AS top_correct,
       round(100.0 * count(*) FILTER (WHERE correct) / count(*), 1) AS precision_pct
FROM read_parquet($parquet) GROUP BY method, band ORDER BY method, list_position(['auto','suggest','ambiguous','none'], band);

-- @query totals
SELECT count(*) AS receipts,
       count(*) FILTER (WHERE band = 'auto') AS auto_n,
       round(100.0 * count(*) FILTER (WHERE band = 'auto') / count(*), 1) AS auto_share_pct,
       count(*) FILTER (WHERE band = 'auto' AND NOT correct) AS auto_wrong,
       count(*) FILTER (WHERE truth_in_candidates) AS truth_in_candidates,
       round(100.0 * count(*) FILTER (WHERE truth_in_candidates) / count(*), 1) AS coverage_pct,
       count(*) FILTER (WHERE correct) AS top_correct_all,
       round(100.0 * count(*) FILTER (WHERE correct) / count(*), 1) AS top_correct_all_pct
FROM read_parquet($parquet);

-- @query weekly_load
WITH b AS (SELECT * FROM read_parquet($parquet)),
w AS (SELECT (CAST($end AS DATE) - CAST($start AS DATE) + 1) / 7.0 AS weeks)
SELECT round(any_value(w.weeks), 2)                                         AS weeks_replayed,
       round(count(*) / any_value(w.weeks), 2)                              AS receipts_per_week,
       round(count(*) FILTER (WHERE band = 'auto') / any_value(w.weeks), 2)      AS auto_per_week,
       round(count(*) FILTER (WHERE band = 'suggest') / any_value(w.weeks), 2)   AS suggest_per_week,
       round(count(*) FILTER (WHERE band = 'ambiguous') / any_value(w.weeks), 2) AS ambiguous_per_week,
       round(count(*) FILTER (WHERE band = 'none') / any_value(w.weeks), 2)      AS none_per_week,
       round((count(*) FILTER (WHERE band = 'suggest') * $min_suggest
            + count(*) FILTER (WHERE band IN ('ambiguous','none')) * $min_ambiguous) / any_value(w.weeks), 1)
                                                                            AS review_minutes_per_week,
       round(count(*) FILTER (WHERE band = 'auto') * $min_auto / any_value(w.weeks), 1) AS auto_confirm_minutes_per_week,
       round((count(*) FILTER (WHERE band = 'suggest') * $min_suggest
            + count(*) FILTER (WHERE band IN ('ambiguous','none')) * $min_ambiguous
            + count(*) FILTER (WHERE band = 'auto') * $min_auto) / any_value(w.weeks), 1) AS total_minutes_per_week,
       round((count(*) FILTER (WHERE band = 'suggest') * $min_suggest
            + count(*) FILTER (WHERE band IN ('ambiguous','none')) * $min_ambiguous
            + count(*) FILTER (WHERE band = 'auto') * $min_auto) / any_value(w.weeks) / 60.0, 2) AS total_hours_per_week
FROM b, w;

-- @query ambiguous_oldest_first
SELECT count(*) AS ambiguous, count(*) FILTER (WHERE correct) AS oldest_due_first_correct
FROM read_parquet($parquet) WHERE band = 'ambiguous';

-- @query misses
SELECT payment_id, received_date, method, amount, payer_name, memo, true_invoice_id, top_invoice_id, band, n_candidates, receipt_notes
FROM read_parquet($parquet) WHERE NOT correct OR band <> 'auto' ORDER BY band, received_date;
