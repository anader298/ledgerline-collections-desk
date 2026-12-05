-- Workstream D figures quoted in WORKLOG.md section D. Run from the project root:
--   ~/.duckdb/cli/latest/duckdb -c ".read tool/sql/d_drafts_summary.sql"

-- 1. customer drafts by template: invoices, messages (one per customer), tone fails, needing a person
SELECT template_id, count(*) AS invoices, count(DISTINCT customer_id) AS messages,
       count(*) FILTER (WHERE NOT tone_pass) AS tone_fail,
       count(*) FILTER (WHERE review_required) AS review_required,
       count(*) FILTER (WHERE ai_used) AS ai_used
FROM read_parquet('tool/build/out/drafts.parquet') GROUP BY 1 ORDER BY 1;

-- 2. internal documents by kind
SELECT template_id, count(*) AS docs, count(*) FILTER (WHERE NOT tone_pass) AS tone_fail
FROM read_parquet('tool/build/out/internal_drafts.parquet') GROUP BY 1 ORDER BY 1;

-- 3. decisions versus drafts: send/human_review with no draft, hold/escalate with a draft
SELECT d.outcome, count(*) AS decisions, count(x.invoice_id) AS with_draft
FROM read_parquet('tool/build/out/decisions.parquet') d
LEFT JOIN (SELECT DISTINCT invoice_id FROM read_parquet('tool/build/out/drafts.parquet')) x USING (invoice_id)
WHERE CAST(d.as_of AS DATE) = DATE '2026-10-31' GROUP BY 1 ORDER BY 1;

-- 4. tone test set: blocked versus passed per set
SELECT "set", count(*) AS cases, count(*) FILTER (WHERE result = 'blocked') AS blocked,
       count(*) FILTER (WHERE result = 'pass') AS passed
FROM read_parquet('tool/build/out/tone_cases.parquet') GROUP BY 1 ORDER BY 1;

-- 5. call brief length (words), read in 60 seconds at about 250 words a minute
SELECT customer_name, len(string_split(trim(body), ' ')) AS words
FROM read_parquet('tool/build/out/internal_drafts.parquet') WHERE template_id = 'call_brief';

-- 6. routing: drafts that may go out unread; top 50 or disputed must be 0
SELECT count(*) FILTER (WHERE auto_send) AS auto_send, count(*) FILTER (WHERE review_required) AS review,
       count(*) FILTER (WHERE is_top50 AND auto_send) AS top50_auto, count(*) FILTER (WHERE is_disputed AND auto_send) AS disputed_auto
FROM read_parquet('tool/build/out/drafts.parquet');
