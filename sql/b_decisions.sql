-- Workstream B numbers quoted in WORKLOG.md section B. Run from the repo root:
--   ~/.duckdb/cli/latest/duckdb -c ".read tool/sql/b_decisions.sql"
-- Inputs: tool/build/out/decisions.parquet and ticket_signals.parquet (engine.py), reader_comparison.parquet (reader_compare.py)

-- B1 outcome counts at the run date
SELECT outcome, count(*) AS invoices, sum(amount) AS amount
FROM 'tool/build/out/decisions.parquet' GROUP BY ALL ORDER BY outcome;

-- B2 counts by rule
SELECT rule_id, outcome, count(*) AS invoices, sum(amount) AS amount
FROM 'tool/build/out/decisions.parquet' GROUP BY ALL ORDER BY rule_id;

-- B3 overdue sends (excludes courtesy notes), to compare with the planner's ~27 / $186,059 estimate
SELECT count(*) AS invoices, sum(amount) AS amount
FROM 'tool/build/out/decisions.parquet' WHERE outcome = 'send' AND rule_id <> 'SEND_COURTESY';

-- B4 queue sizes by person
SELECT queue, outcome, count(*) AS items FROM 'tool/build/out/decisions.parquet'
WHERE outcome <> 'no_action' GROUP BY ALL ORDER BY queue, outcome;

-- B5 rules vs LLM labels on the 700 cached tickets
SELECT llm_signal, rule_signal, count(*) AS tickets,
       sum(CASE WHEN llm_signal = rule_signal THEN 1 ELSE 0 END) AS agree
FROM 'tool/build/out/ticket_signals.parquet' WHERE llm_signal IS NOT NULL GROUP BY ALL ORDER BY 1, 2;

-- B6 overall agreement rate
SELECT count(*) AS tickets, sum(CASE WHEN llm_signal = rule_signal THEN 1 ELSE 0 END) AS agree,
       round(100.0 * sum(CASE WHEN llm_signal = rule_signal THEN 1 ELSE 0 END) / count(*), 1) AS pct_agree
FROM 'tool/build/out/ticket_signals.parquet' WHERE llm_signal IS NOT NULL;

-- B7 LLM label mix on the cache
SELECT llm_signal, count(*) AS tickets, sum(CASE WHEN llm_confidence >= 0.6 THEN 1 ELSE 0 END) AS hold_strength
FROM 'tool/build/out/ticket_signals.parquet' WHERE llm_signal IS NOT NULL GROUP BY 1 ORDER BY 1;

-- B8 decision-level difference, rules-only vs LLM, every day 2026-07-01 to 2026-10-31
SELECT CASE WHEN rules_outcome = 'send' THEN 'rules send, LLM does not'
            WHEN llm_outcome = 'send' THEN 'LLM sends, rules do not'
            ELSE 'both non-send, different rule' END AS kind,
       count(DISTINCT invoice_id) AS invoices, count(*) AS invoice_days
FROM 'tool/build/out/reader_comparison.parquet' GROUP BY 1 ORDER BY 1;

-- B9 the invoices behind B8
SELECT invoice_id, any_value(customer_name) AS customer, llm_rule, rules_rule, min(as_of) AS first_day, max(as_of) AS last_day, count(*) AS days
FROM 'tool/build/out/reader_comparison.parquet' GROUP BY invoice_id, llm_rule, rules_rule ORDER BY invoice_id;

-- B10 invoices 21 or more days past due: which rule decides them (why no day-21 or day-45 reminder goes out on 2026-10-31)
SELECT rule_id, stage, count(*) AS invoices, sum(amount) AS amount, string_agg(invoice_id, ',' ORDER BY invoice_id) AS invoice_ids
FROM 'tool/build/out/decisions.parquet' WHERE days_past_due >= 21 GROUP BY ALL ORDER BY rule_id;

-- B11 rules-only fallback replay (review B, 2026-12-04): new items per variant, Jul to Oct
--   produced by: .venv/bin/python -I tool/collections/reader_compare.py --fallback-replay
WITH f AS (SELECT variant, invoice_id, outcome, rule_id, stage, queue, min(as_of) AS first_day
           FROM 'tool/build/out/rules_fallback_replay.parquet' GROUP BY ALL)
SELECT variant, count(*) FILTER (WHERE outcome = 'send') AS new_sends,
       count(*) FILTER (WHERE outcome = 'hold') AS new_holds,
       count(*) FILTER (WHERE outcome = 'human_review' AND queue = 'marcus') AS new_marcus_reviews,
       round(7.0 * count(*) FILTER (WHERE outcome = 'human_review' AND queue = 'marcus') / 123, 2) AS marcus_reviews_per_week
FROM f GROUP BY 1 ORDER BY 1;

-- B12 complaint chases: a rules variant sends on a day the cached LLM labels do not
WITH x AS (SELECT * FROM 'tool/build/out/rules_fallback_replay.parquet')
SELECT r.variant, count(DISTINCT r.invoice_id) AS invoices, count(*) AS invoice_days
FROM x r JOIN x l ON l.variant = 'llm_cached' AND l.as_of = r.as_of AND l.invoice_id = r.invoice_id
WHERE r.variant <> 'llm_cached' AND r.outcome = 'send' AND l.outcome <> 'send' GROUP BY 1 ORDER BY 1;
