-- Workstream F: evaluation. Every number in tool/docs/EVALUATION.md comes from a block in this file.
-- run_eval.py opens tool/build/collections.duckdb READ ONLY, loads the tool's outputs into TEMP tables
-- (f_days, f_state, f_match, f_tool_dec, f_signals, f_drafts, f_tone, f_labels, f_live_truth,
-- f_match_bt, f_components, f_synthetic), then runs the blocks below in order.
--   "-- @setup <name>"  builds a TEMP table, not reported
--   "-- @query <name>"  result is saved as tool/build/out/eval_<name>.parquet and shown in the report
-- No arithmetic happens in Python. Assumptions are rows in f_assume, written here.

-- @setup f_assume
CREATE OR REPLACE TEMP TABLE f_assume AS
SELECT * FROM (VALUES
  ('min_phone_low',        15.0, 'Phone call plus payment plan offer, low (human review: 15 to 20, not 5 to 8)'),
  ('min_phone_high',       20.0, 'Phone call plus payment plan offer, high'),
  ('min_match_auto',        0.5, 'Confirm an auto match (C WORKLOG)'),
  ('min_match_suggest',     3.0, 'Check a suggested match (C WORKLOG)'),
  ('min_match_ambiguous',   8.0, 'Pick between candidates or chase remittance (C WORKLOG)'),
  ('min_qb_apply',          2.0, 'Key one confirmed bank receipt into QuickBooks (export is pasted, not re-keyed; still 2 min)'),
  ('min_hold_notice',       1.0, 'Read a new dispute or payment hold and confirm the AM/Ana notice'),
  ('min_escalate',          2.0, 'Forward a new escalation to VP Finance or Head of Support'),
  ('min_review',            5.0, 'Read and approve a draft routed to a person (non top 50, tone fail)'),
  ('min_spot_check',        2.0, 'Daily spot check of yesterday''s automatic sends (any day with sends)'),
  ('min_ticket_read',       5.0, 'Read a vague ticket that paused an account, then mark it read or hold with a reason'),
  ('min_second_email',      0.5, 'A second reminder email instead of a call under $1,000 (COO 2026-12-04, built): one supervised click'),
  ('min_crossed_note',      0.5, 'A crossed-payment thank-you note (COO 2026-12-04, built): one supervised click'),
  ('maya_limit_min_week', 150.0, 'Maya: about 2.5 hours a week for collections plus cash application (lead, from human review)'),
  ('hard_limit_min_week', 300.0, 'Switch-off condition: 5 hours a week'),
  ('lever_paid_unmatched',  1.00, 'Share of paid-but-unmatched dollars cleared: the cash is already in the bank; matching applies it'),
  ('lever_disputed',        0.50, 'Share of disputed dollars resolved in two quarters when every hold has an owner, age and 14-day nudge (assumption, no history)'),
  ('lever_top50',           0.50, 'Share of top-50-only dollars collected after Dana''s call (assumption)'),
  ('lever_failed_card',     0.30, 'Share of failed-card dollars recovered by a card-update message after the retry week (assumption)'),
  ('lever_slow_payer',      0.20, 'Extra share of slow-payer dollars collected because reminders go out on time (assumption; no reminder log exists to measure it)')
) t(name, value, note);

-- @setup f_params
CREATE OR REPLACE TEMP TABLE f_p AS
SELECT min(d) AS start_d, max(d) AS end_d, count(*) AS n_days,
       count(*) FILTER (WHERE dayofweek(d) BETWEEN 1 AND 5) AS n_workdays
FROM f_days;

-- @setup f_cut
-- Morning cut-off (Review F, 2026-12-04). The run on day D happens at 08:00: it sees receipts received before D
-- (receipts carry a date only) and tickets created before 08:00 on D. engine.py applies the same cut-off; the
-- baselines below use it too. f_cfg is loaded by run_eval.py from collections/config.yaml.
-- Send-time recheck (2026-12-04): the tool's sends leave at the release (release_hour, 17:00) after
-- engine.release_check, which sees receipts received on or before D and tickets created before 17:00 on D.
-- run_eval.py marks a send the release drops as outcome 'dropped' (RELEASE_DROP_PAYMENT or RELEASE_DROP_HELD).
CREATE OR REPLACE TEMP TABLE f_cut AS
SELECT CAST(coalesce((SELECT value FROM f_cfg WHERE name = 'morning_cutoff_hour'), 8) AS INTEGER) AS h,
       CAST(coalesce((SELECT value FROM f_cfg WHERE name = 'release_hour'), 17) AS INTEGER) AS rh,
       coalesce((SELECT value FROM f_cfg WHERE name = 'call_to_dana_min_amount'), 5000) AS dana_min,
       coalesce((SELECT value FROM f_cfg WHERE name = 'call_to_email_below_amount'), 1000) AS email_below;

-- @setup f_oracle
-- Truth per unpaid invoice per day, from data the tool never sees that morning. The chase tests stay strict:
-- paid_at_bank and gold_disputed count anything dated on or before the send day, even if it arrived after the
-- 08:00 run. The *_before_run columns say whether it was there at 08:00, so the report can split the two.
-- paid_at_bank_ledger leaves out f_live_truth, the 7 receipts with no invoice id, labelled during the build (AI-assisted).
CREATE OR REPLACE TEMP TABLE f_oracle AS
SELECT s.as_of AS d, s.invoice_id, s.customer_id, s.customer_name, s.customer_name_master, s.amount,
       s.payment_method, s.days_past_due, s.days_since_issue, s.is_top50, s.arr_rank, s.contact_is_stale,
       s.contact_email IS NULL AS contact_missing,
       CASE dayofweek(s.as_of) WHEN 6 THEN s.as_of + 2 WHEN 0 THEN s.as_of + 1 ELSE s.as_of END AS work_d,
       EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = s.invoice_id AND p.received_date <= s.as_of)
         OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.invoice_id = s.invoice_id AND t.received_date <= s.as_of)
         AS paid_at_bank,
       EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = s.invoice_id AND p.received_date <= s.as_of)
         AS paid_at_bank_ledger,
       EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = s.invoice_id AND p.received_date < s.as_of)
         OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.invoice_id = s.invoice_id AND t.received_date < s.as_of)
         AS paid_before_run,
       EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'dispute' AND l.strength = 'explicit'
               AND l.invoice_id = s.invoice_id AND l.created_at < s.as_of + to_hours((SELECT h FROM f_cut)))
         OR EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'escalation' AND l.strength = 'explicit'
               AND l.customer_id = s.customer_id AND l.created_at < s.as_of + to_hours((SELECT h FROM f_cut)))
         AS gold_flag_before_run,
       EXISTS (SELECT 1 FROM raw.finance_payments p JOIN raw.finance_invoices i ON i.invoice_id = p.invoice_id
               WHERE i.customer_id = s.customer_id AND p.received_date <= s.as_of
                 AND (p.applied_date IS NULL OR p.applied_date > s.as_of))
         OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.customer_id = s.customer_id AND t.received_date <= s.as_of)
         AS cust_money_waiting,
       EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'dispute' AND l.strength = 'explicit'
               AND l.invoice_id = s.invoice_id AND l.created_at::DATE <= s.as_of) AS gold_disputed,
       EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'escalation' AND l.strength = 'explicit'
               AND l.customer_id = s.customer_id AND l.created_at::DATE <= s.as_of) AS gold_escalated,
       EXISTS (SELECT 1 FROM f_labels l WHERE l.label <> 'unrelated' AND l.strength = 'soft'
               AND l.customer_id = s.customer_id AND l.created_at::DATE <= s.as_of) AS soft_flag,
       EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'dispute' AND l.strength = 'explicit'
               AND l.customer_id = s.customer_id AND l.invoice_id <> s.invoice_id AND l.created_at::DATE <= s.as_of) AS other_invoice_disputed
FROM f_state s;

-- @setup f_events
-- Policy steps: an unpaid-in-ledger invoice on the day a step falls due.
-- Card: silent during the 7-day retry window, failed-card message on day 8 past due, then 21 and 45.
CREATE OR REPLACE TEMP TABLE f_events AS
SELECT o.*, x.stage, x.stage LIKE 'esc%' AS is_escalation_stage
FROM f_oracle o, LATERAL (SELECT
    CASE WHEN o.payment_method <> 'card' AND o.days_past_due = -5 THEN 'courtesy'
         WHEN o.payment_method <> 'card' AND o.days_past_due = 7 THEN 'd7'
         WHEN o.payment_method = 'card' AND o.days_past_due = 8 THEN 'failed_card'
         WHEN o.days_past_due = 21 THEN 'd21'
         WHEN o.days_past_due = 45 THEN 'd45'
         WHEN o.days_past_due = 90 THEN 'esc_90'
         WHEN o.payment_method = 'card' AND o.days_since_issue = 120 THEN 'esc_card_120'
    END AS stage) x
WHERE x.stage IS NOT NULL;

-- @setup f_top50_today
CREATE OR REPLACE TEMP TABLE f_top50_today AS
SELECT DISTINCT customer_id FROM core.invoice_state('2026-10-31') WHERE is_top50;

-- @setup f_routes
-- Policies:
--   ledger_only : Paidly-style, every step goes out from ledger status alone
--   lead_v0     : port of scripts/backtest_queue.sql (exact payer name hold, open-ticket hold,
--                 Billing ticket in last 30 days, top 50 from TODAY's ARR, written-off invoices dropped)
--   reference   : F's rules-only stand-in, kept as a cross-check. C's matcher blocks, any ticket naming
--                 the invoice holds it whatever its status, escalation words escalate, top 50 as of the day.
--   tool_rules  : B's engine.decide(as_of, ticket_mode='rules'), AI fully off
--   tool_ai     : B's engine.decide(as_of, ticket_mode='eval_cached', ai_reader=False), ticket reading from the build-time LLM cache (offline comparison only)
-- Baselines route only on step days. Tool policies keep every non-no_action row B produced plus B's
-- outcome on every step day.
CREATE OR REPLACE TEMP TABLE f_routes AS
WITH esc_kw AS (   -- cd = first morning run that sees the ticket
  SELECT DISTINCT t.customer_id, CAST(t.created_at - to_hours((SELECT h FROM f_cut)) AS DATE) + 1 AS cd FROM raw.support_tickets t
  WHERE regexp_matches(t.subject || ' ' || t.body,
     '(?i)chargeback|consumer affairs|regulator|legal action|attorney|lawsuit|contesting the charge|discontinu|terminat|cancel the account|close our account|do not renew')
),
inv_kw AS (
  SELECT DISTINCT CAST(t.created_at - to_hours((SELECT h FROM f_cut)) AS DATE) + 1 AS cd,
         unnest(regexp_extract_all(t.subject || ' ' || t.body, 'INV-\d{5}')) AS invoice_id
  FROM raw.support_tickets t
),
c_on AS (SELECT count(*) > 0 AS on_ FROM f_components WHERE component = 'C_matching' AND source = 'tool'),
blk AS (SELECT DISTINCT as_of, customer_id FROM f_match WHERE block_customer_reminders AND customer_id IS NOT NULL
             AND received_date < as_of),
lead AS (
  SELECT e.*,
    EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.received_date < e.d
            AND (p.applied_date IS NULL OR p.applied_date >= e.d)
            AND (p.invoice_id = e.invoice_id OR p.invoice_id IS NULL)
            AND lower(p.payer_name) = lower(e.customer_name_master)) AS h_pay,
    EXISTS (SELECT 1 FROM raw.support_tickets t WHERE t.customer_id = e.customer_id
            AND t.created_at < e.d + to_hours((SELECT h FROM f_cut))
            AND (t.resolved_at IS NULL OR t.resolved_at >= e.d + to_hours((SELECT h FROM f_cut)))) AS h_open,
    EXISTS (SELECT 1 FROM raw.support_tickets t WHERE t.customer_id = e.customer_id AND t.category = 'Billing'
            AND t.created_at >= e.d - 30 AND t.created_at < e.d + to_hours((SELECT h FROM f_cut))) AS h_bill,
    e.customer_id IN (SELECT customer_id FROM f_top50_today) AS top_today
  FROM f_events e
  WHERE NOT e.is_escalation_stage
    AND NOT EXISTS (SELECT 1 FROM raw.finance_invoices i WHERE i.invoice_id = e.invoice_id AND i.status = 'written_off')
),
ref AS (
  SELECT e.*,
    CASE WHEN (c_on.on_ AND EXISTS (SELECT 1 FROM blk WHERE blk.as_of = e.d AND blk.customer_id = e.customer_id))
           OR (NOT c_on.on_ AND EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.received_date < e.d
                AND (p.applied_date IS NULL OR p.applied_date >= e.d) AND lower(p.payer_name) = lower(e.customer_name_master)))
              THEN 'HOLD_POSSIBLE_PAYMENT'
         WHEN EXISTS (SELECT 1 FROM esc_kw k WHERE k.customer_id = e.customer_id AND k.cd <= e.d) THEN 'ESCALATE_TICKET'
         WHEN EXISTS (SELECT 1 FROM inv_kw k WHERE k.invoice_id = e.invoice_id AND k.cd <= e.d) THEN 'HOLD_DISPUTE'
         WHEN e.stage = 'esc_90' THEN 'ESCALATE_90_DAYS'
         WHEN e.stage = 'esc_card_120' THEN 'ESCALATE_CARD_WRITEOFF_RISK'
         WHEN e.is_top50 THEN 'REVIEW_TOP50'
         ELSE 'SEND_' || upper(e.stage) END AS rule_id
  FROM f_events e, c_on
)
SELECT 'ledger_only' AS policy, d, invoice_id, stage,
       CASE WHEN is_escalation_stage THEN 'escalate' ELSE 'send' END AS route,
       CASE WHEN is_escalation_stage THEN 'Dana Ruiz' END AS owner, 'LEDGER_ONLY' AS rule_id
FROM f_events
UNION ALL
SELECT 'lead_v0', d, invoice_id, stage,
  CASE WHEN h_pay OR h_open OR h_bill THEN 'hold' WHEN top_today THEN 'human_review' ELSE 'send' END,
  CASE WHEN top_today AND NOT (h_pay OR h_open OR h_bill) THEN 'Dana Ruiz' ELSE 'Marcus Bell' END,
  CASE WHEN h_pay THEN 'HOLD_PAYMENT_NAME' WHEN h_open THEN 'HOLD_OPEN_TICKET' WHEN h_bill THEN 'HOLD_BILLING_30D'
       WHEN top_today THEN 'REVIEW_TOP50_TODAY' ELSE 'SEND' END
FROM lead
UNION ALL
SELECT 'reference', d, invoice_id, stage,
  CASE WHEN rule_id LIKE 'HOLD%' THEN 'hold' WHEN rule_id LIKE 'ESC%' THEN 'escalate'
       WHEN rule_id LIKE 'REVIEW%' THEN 'human_review' ELSE 'send' END,
  CASE WHEN rule_id = 'HOLD_POSSIBLE_PAYMENT' THEN 'Marcus Bell' WHEN rule_id = 'HOLD_DISPUTE' THEN 'Marcus Bell, copy Ana Duarte'
       WHEN rule_id = 'ESCALATE_TICKET' THEN 'Sam Whitfield (Head of Support)' WHEN rule_id LIKE 'ESC%' THEN 'Dana Ruiz'
       WHEN rule_id = 'REVIEW_TOP50' THEN 'Dana Ruiz' ELSE 'Marcus Bell' END,
  rule_id
FROM ref
UNION ALL
SELECT t.policy, t.as_of, t.invoice_id, coalesce(e.stage, t.stage), t.outcome, t.owner, t.rule_id
FROM f_tool_dec t LEFT JOIN f_events e ON e.d = t.as_of AND e.invoice_id = t.invoice_id
WHERE t.outcome <> 'no_action' OR e.invoice_id IS NOT NULL;

-- @setup f_scored
CREATE OR REPLACE TEMP TABLE f_scored AS
SELECT r.policy, r.d, r.invoice_id, r.route, r.owner, r.rule_id,
       coalesce(e.stage, r.stage) AS stage, e.invoice_id IS NOT NULL AS is_event,
       coalesce(e.is_escalation_stage, false) AS is_escalation_stage,
       o.customer_id, o.customer_name, o.amount, o.payment_method, o.days_past_due, o.is_top50, o.work_d,
       o.paid_at_bank, o.paid_at_bank_ledger, o.paid_before_run, o.gold_flag_before_run, o.cust_money_waiting, o.gold_disputed, o.gold_escalated, o.soft_flag, o.other_invoice_disputed,
       r.route IN ('hold', 'dropped') AND r.rule_id ILIKE '%PAY%' AS is_payment_hold,
       r.owner ILIKE '%Dana%' AND r.route = 'human_review' AS is_dana_review
FROM f_routes r JOIN f_oracle o ON o.d = r.d AND o.invoice_id = r.invoice_id
LEFT JOIN f_events e ON e.d = r.d AND e.invoice_id = r.invoice_id;

-- @setup f_sends
-- One send per (policy, invoice, stage): the first day the policy says send. A logged send is never repeated.
CREATE OR REPLACE TEMP TABLE f_sends AS
SELECT s.* FROM f_scored s
WHERE s.route = 'send'
QUALIFY row_number() OVER (PARTITION BY s.policy, s.invoice_id, coalesce(s.rule_id, '') || s.stage ORDER BY s.d) = 1;

-- @setup f_crossed
-- Crossed-payment notes (COO 2026-12-04, collections/crossed.py): a receipt matched to an invoice that got a reminder
-- in the 3 days before the payment was received (reminder day between received - 3 and received). The tool sees the
-- match the first morning the receipt is applied in the ledger (received before that day) or C's matcher puts it in
-- the auto band; the note is offered up to 7 days after the receipt, then goes at that day's 17:00 release. One per
-- invoice; never for a top 50 account. Reminders are the replay's released sends (f_sends; second emails are not in it).
CREATE OR REPLACE TEMP TABLE f_crossed AS
WITH pay AS (
  SELECT payment_id, invoice_id, CAST(received_date AS DATE) AS r, CAST(applied_date AS DATE) AS applied
  FROM raw.finance_payments WHERE invoice_id IS NOT NULL
  UNION ALL
  SELECT payment_id, invoice_id, CAST(received_date AS DATE), NULL FROM f_live_truth WHERE invoice_id IS NOT NULL),
seen AS (
  SELECT y.payment_id, y.invoice_id, y.r,
         least(CASE WHEN y.applied IS NOT NULL THEN greatest(y.applied, y.r + 1) END,
               (SELECT min(m.as_of) FROM f_match m WHERE m.payment_id = y.payment_id AND m.invoice_id = y.invoice_id
                 AND m.band = 'auto' AND m.is_top AND m.received_date < m.as_of)) AS seen_d
  FROM pay y)
SELECT s.policy, s.invoice_id, any_value(s.customer_name) AS customer_name, any_value(s.amount) AS amount,
       arg_max(s.stage, s.d) AS reminder_stage, max(s.d) AS reminder_d, x.payment_id, x.r AS received_date, x.seen_d AS note_d,
       CASE dayofweek(x.seen_d) WHEN 6 THEN x.seen_d + 2 WHEN 0 THEN x.seen_d + 1 ELSE x.seen_d END AS work_d
FROM f_sends s JOIN seen x ON x.invoice_id = s.invoice_id AND s.d BETWEEN x.r - 3 AND x.r
WHERE s.policy IN ('tool_rules', 'tool_ai') AND NOT coalesce(s.is_top50, FALSE)
  AND x.seen_d IS NOT NULL AND x.seen_d <= x.r + 7 AND x.seen_d <= (SELECT end_d FROM f_p)
GROUP BY s.policy, s.invoice_id, x.payment_id, x.r, x.seen_d
QUALIFY row_number() OVER (PARTITION BY s.policy, s.invoice_id ORDER BY x.seen_d, x.payment_id) = 1;

-- @query components
SELECT component, source, detail FROM f_components ORDER BY component;

-- @query replay_window
SELECT start_d, end_d, n_days, n_workdays,
       (SELECT count(*) FROM f_events WHERE NOT is_escalation_stage) AS reminder_events,
       (SELECT count(*) FROM f_events WHERE is_escalation_stage) AS escalation_events,
       (SELECT count(DISTINCT invoice_id) FROM f_events WHERE NOT is_escalation_stage) AS invoices_with_steps,
       (SELECT count(DISTINCT invoice_id) FROM f_events) AS invoices_with_any_step_incl_escalation,
       (SELECT round(sum(amount)) FROM f_events WHERE NOT is_escalation_stage) AS reminder_event_dollars
FROM f_p;

-- @setup f_drops
-- Sends the 08:00 queue wanted and the 17:00 release dropped: the first day per invoice and step, and only while
-- that step has not gone out on an earlier day (the replay's engine is stateless, so it re-proposes a step it already
-- sent; a drop of such a repeat is not a real drop).
CREATE OR REPLACE TEMP TABLE f_drops AS
SELECT s.policy, s.d, s.invoice_id, s.customer_name, s.stage, s.amount, s.rule_id, s.paid_at_bank,
       s.cust_money_waiting AND NOT s.paid_at_bank AS receipt_for_other_invoice, s.paid_before_run AS receipt_before_0800, t.reason
FROM f_scored s JOIN f_tool_dec t ON t.policy = s.policy AND t.as_of = s.d AND t.invoice_id = s.invoice_id
WHERE s.route = 'dropped'
  AND NOT EXISTS (SELECT 1 FROM f_sends x WHERE x.policy = s.policy AND x.invoice_id = s.invoice_id AND x.stage = s.stage AND x.d < s.d)
QUALIFY row_number() OVER (PARTITION BY s.policy, s.invoice_id, s.stage ORDER BY s.d) = 1;

-- @query headline
-- The two must-be-zero checks (counted on deduplicated sends, every day of the replay) and both auto shares.
-- plain share   = sends on step days / every reminder step event.
-- routine share = sends on step days / ROUTINE reminders, where routine = reminder step events minus the
--                 policy's own payment holds minus top-50 items routed to Dana. Held disputes stay in the base.
-- lead_v0 (the lead's script: simple payment-name, open-ticket and billing-ticket holds) is the headline
-- comparison; ledger_only (no controls) is a secondary row. *_after_run: dated the send day but after 08:00.
WITH ev AS (
  SELECT policy,
    count(*) AS reminder_events,
    count(*) FILTER (WHERE route = 'send') AS sent_untouched,
    count(*) FILTER (WHERE NOT is_payment_hold AND NOT is_dana_review) AS routine_base
  FROM f_scored WHERE is_event AND NOT is_escalation_stage GROUP BY policy),
ch AS (
  SELECT policy, count(*) AS sends_total,
    count(*) FILTER (WHERE paid_at_bank) AS chased_payer,
    count(*) FILTER (WHERE paid_at_bank AND NOT paid_before_run) AS chased_payer_receipt_after_run,
    count(*) FILTER (WHERE paid_at_bank_ledger) AS chased_payer_excl_hand_label,
    count(*) FILTER (WHERE gold_disputed OR gold_escalated) AS chased_disputer,
    count(*) FILTER (WHERE (gold_disputed OR gold_escalated) AND NOT gold_flag_before_run) AS chased_disputer_ticket_after_run,
    count(*) FILTER (WHERE cust_money_waiting AND NOT paid_at_bank) AS chased_cust_money_waiting,
    count(*) FILTER (WHERE soft_flag AND NOT (gold_disputed OR gold_escalated)) AS chased_soft_complainer,
    count(*) FILTER (WHERE other_invoice_disputed AND NOT (gold_disputed OR gold_escalated)) AS sent_while_other_invoice_disputed
  FROM f_sends GROUP BY policy),
dr AS (   -- sends the 17:00 release dropped (tool only), one per invoice and step (eval_release_drops)
  SELECT policy, count(*) FILTER (WHERE rule_id = 'RELEASE_DROP_PAYMENT') AS dropped_paid_before_send,
         count(*) FILTER (WHERE rule_id = 'RELEASE_DROP_HELD') AS dropped_held_before_send,
         count(*) FILTER (WHERE rule_id = 'RELEASE_DROP_PAYMENT' AND paid_at_bank) AS dropped_paid_this_invoice,
         count(*) FILTER (WHERE rule_id = 'RELEASE_DROP_PAYMENT' AND receipt_for_other_invoice) AS dropped_receipt_other_invoice
  FROM f_drops GROUP BY policy)
SELECT ev.policy,
  CASE ev.policy WHEN 'lead_v0' THEN 'baseline (headline comparison)' WHEN 'ledger_only' THEN 'baseline (secondary, no controls)'
       WHEN 'reference' THEN 'cross-check' ELSE 'tool' END AS role,
  ev.reminder_events, ev.sent_untouched, ev.routine_base,
  round(100.0 * ev.sent_untouched / nullif(ev.reminder_events, 0), 1) AS auto_share_all_steps_pct,
  round(100.0 * ev.sent_untouched / nullif(ev.routine_base, 0), 1) AS auto_share_routine_pct,
  ch.sends_total, ch.chased_payer, ch.chased_payer_receipt_after_run, ch.chased_payer_excl_hand_label,
  ch.chased_disputer, ch.chased_disputer_ticket_after_run, ch.chased_cust_money_waiting, ch.chased_soft_complainer,
  ch.sent_while_other_invoice_disputed,
  coalesce(dr.dropped_paid_before_send, 0) AS dropped_paid_before_send,
  coalesce(dr.dropped_held_before_send, 0) AS dropped_held_before_send,
  coalesce(dr.dropped_paid_this_invoice, 0) AS dropped_paid_this_invoice,
  coalesce(dr.dropped_receipt_other_invoice, 0) AS dropped_receipt_other_invoice
FROM ev LEFT JOIN ch USING (policy) LEFT JOIN dr USING (policy) ORDER BY list_position(['tool_rules','tool_ai','lead_v0','reference','ledger_only'], ev.policy);

-- @query route_split
SELECT policy, route, coalesce(rule_id, '-') AS rule, count(*) AS step_events, round(sum(amount)) AS dollars,
       round(100.0 * count(*) / sum(count(*)) OVER (PARTITION BY policy), 1) AS pct_of_policy
FROM f_scored WHERE is_event AND NOT is_escalation_stage
GROUP BY 1, 2, 3 ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], policy), step_events DESC;

-- @query wrong_chase_by_stage
SELECT policy, stage, count(*) AS sends, count(*) FILTER (WHERE paid_at_bank) AS chased_payer,
       count(*) FILTER (WHERE gold_disputed OR gold_escalated) AS chased_disputer
FROM f_sends GROUP BY policy, stage
ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], policy), list_position(['courtesy','d7','failed_card','d21','d45'], stage);

-- @query day_one_backlog
-- The replay starts with no send history, so on its first day the tool owes reminders that were due earlier.
SELECT policy, count(*) AS first_day_sends FROM f_sends WHERE d = (SELECT start_d FROM f_p) GROUP BY policy ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], policy);

-- @query release_drops
-- Send-time recheck: every send the 08:00 queue wanted and the 17:00 release dropped (f_drops).
-- paid_at_bank: the bank really had the payment for this invoice by that day; when false the drop cost a reminder.
SELECT * FROM f_drops ORDER BY list_position(['tool_rules','tool_ai'], policy), d, invoice_id;

-- @setup f_calls
-- Policy step: still unpaid 14 days after the first past-due reminder -> one call per invoice. The replay has no
-- send log, so the call step is modelled here, not read from engine call_due. Routing is the engine's
-- (COO, 2026-12-04; config call_to_dana_min_amount and call_to_email_below_amount, rules REVIEW_CALL_DANA and
-- SEND_SECOND_REMINDER): $5,000 or more to Dana; under $1,000 a second reminder email in the softened template,
-- except for a top-50 customer or one with any hold or escalation that day (cust_held); the rest stays with Marcus.
-- Review 2026-12-04: a second email to a stale or missing billing contact goes to Marcus as a contact check
-- (REVIEW_NO_VALID_CONTACT, min_review), like every other email; it is not sent.
CREATE OR REPLACE TEMP TABLE f_calls AS
WITH first_send AS (SELECT policy, invoice_id, min(d) AS d FROM f_sends WHERE stage <> 'courtesy' GROUP BY ALL),
c AS (SELECT f.policy, o.invoice_id, min(o.d) AS call_d
      FROM first_send f JOIN f_oracle o ON o.invoice_id = f.invoice_id AND o.d >= f.d + 14
      WHERE f.policy IN ('reference', 'tool_rules', 'tool_ai') GROUP BY ALL),
x AS (
  SELECT c.policy, c.invoice_id, c.call_d, o.work_d, o.customer_id, o.customer_name, o.amount, o.is_top50,
         coalesce(o.contact_is_stale, FALSE) OR coalesce(o.contact_missing, FALSE) AS contact_bad, o.paid_at_bank, o.paid_before_run, o.gold_disputed OR o.gold_escalated AS gold_flag, o.gold_flag_before_run,
         EXISTS (SELECT 1 FROM f_scored s WHERE s.policy = c.policy AND s.d = c.call_d AND s.customer_id = o.customer_id
                 AND s.route IN ('hold', 'escalate')) AS cust_held
  FROM c JOIN f_oracle o ON o.d = c.call_d AND o.invoice_id = c.invoice_id)
SELECT x.*,
  CASE WHEN x.amount >= k.dana_min THEN 'dana_call'
       WHEN x.amount < k.email_below AND NOT coalesce(x.is_top50, FALSE) AND NOT x.cust_held AND x.contact_bad THEN 'contact_review'
       WHEN x.amount < k.email_below AND NOT coalesce(x.is_top50, FALSE) AND NOT x.cust_held THEN 'second_email'
       ELSE 'phone_call' END AS call_route
FROM x, f_cut k;

-- @setup f_items
-- Work items for a person, on the working day they appear (Saturday and Sunday roll to Monday).
-- A hold, escalation or review is one item the first day it appears for that invoice and rule.
-- COO 2026-12-04: an account paused by another invoice's dispute (HOLD_ACCOUNT_DISPUTE) is not a separate
-- item: it rides on the dispute, which is. An account paused by a vague ticket (HOLD_TICKET_UNREAD) is one
-- read item per ticket, not one per invoice.
CREATE OR REPLACE TEMP TABLE f_items AS
WITH a AS (SELECT name, value FROM f_assume),
firsts AS (
  SELECT policy, invoice_id, rule_id, route, owner, min(work_d) AS work_d,
         bool_or(is_payment_hold) AS is_payment_hold, bool_or(is_dana_review) AS is_dana_review
  FROM f_scored WHERE route IN ('hold', 'escalate', 'human_review') AND coalesce(rule_id, '') NOT ILIKE '%CARD_RETRY%'
    AND coalesce(rule_id, '') NOT IN ('HOLD_ACCOUNT_DISPUTE', 'HOLD_TICKET_UNREAD') GROUP BY ALL),
reads AS (
  SELECT t.policy, trim(x.ticket_id) AS ticket_id,
         min(CASE dayofweek(t.as_of) WHEN 6 THEN t.as_of + 2 WHEN 0 THEN t.as_of + 1 ELSE t.as_of END) AS work_d,
         bool_and(o.is_top50) AS all_top50
  FROM f_tool_dec t JOIN f_oracle o ON o.d = t.as_of AND o.invoice_id = t.invoice_id,
       unnest(string_split(t.unread_tickets, ',')) x(ticket_id)
  WHERE t.rule_id = 'HOLD_TICKET_UNREAD' AND t.unread_tickets IS NOT NULL GROUP BY ALL),
newrec AS (   -- a receipt is an item the first morning the run can see it (received before that day)
  SELECT payment_id, any_value(band) FILTER (WHERE is_top) AS band, min(as_of) AS d FROM f_match
  WHERE received_date < as_of GROUP BY 1),
pol AS (SELECT DISTINCT policy FROM f_scored WHERE policy IN ('reference', 'tool_rules', 'tool_ai'))
SELECT policy, work_d,
  CASE WHEN route = 'hold' AND is_payment_hold THEN 'payment_hold'
       WHEN route = 'hold' THEN 'hold_notice'
       WHEN route = 'escalate' THEN 'escalation'
       WHEN is_dana_review THEN 'dana_top50_call'
       WHEN rule_id ILIKE '%CALL%' THEN 'phone_call_b'
       ELSE 'review' END AS kind,
  CASE WHEN is_dana_review THEN 'Dana' ELSE 'Marcus' END AS person, invoice_id AS ref,
  CASE WHEN route = 'hold' AND is_payment_hold THEN 0
       WHEN route = 'hold' THEN (SELECT value FROM a WHERE name = 'min_hold_notice')
       WHEN route = 'escalate' THEN (SELECT value FROM a WHERE name = 'min_escalate')
       WHEN is_dana_review OR rule_id ILIKE '%CALL%' THEN (SELECT value FROM a WHERE name = 'min_phone_low')
       ELSE (SELECT value FROM a WHERE name = 'min_review') END AS min_low,
  CASE WHEN route = 'hold' AND is_payment_hold THEN 0
       WHEN route = 'hold' THEN (SELECT value FROM a WHERE name = 'min_hold_notice')
       WHEN route = 'escalate' THEN (SELECT value FROM a WHERE name = 'min_escalate')
       WHEN is_dana_review OR rule_id ILIKE '%CALL%' THEN (SELECT value FROM a WHERE name = 'min_phone_high')
       ELSE (SELECT value FROM a WHERE name = 'min_review') END AS min_high
FROM firsts
UNION ALL
SELECT policy, work_d, 'ticket_read', CASE WHEN all_top50 THEN 'Dana' ELSE 'Marcus' END, ticket_id,
       (SELECT value FROM a WHERE name = 'min_ticket_read'), (SELECT value FROM a WHERE name = 'min_ticket_read')
FROM reads
UNION ALL
SELECT policy, work_d, call_route, CASE WHEN call_route = 'dana_call' THEN 'Dana' ELSE 'Marcus' END, invoice_id,
       (SELECT value FROM a WHERE name = CASE WHEN call_route = 'second_email' THEN 'min_second_email'
                                              WHEN call_route = 'contact_review' THEN 'min_review' ELSE 'min_phone_low' END),
       (SELECT value FROM a WHERE name = CASE WHEN call_route = 'second_email' THEN 'min_second_email'
                                              WHEN call_route = 'contact_review' THEN 'min_review' ELSE 'min_phone_high' END)
FROM f_calls
UNION ALL
SELECT policy, work_d, 'crossed_note', 'Marcus', invoice_id,
       (SELECT value FROM a WHERE name = 'min_crossed_note'), (SELECT value FROM a WHERE name = 'min_crossed_note')
FROM f_crossed
UNION ALL
SELECT DISTINCT policy, work_d, 'spot_check_sends', 'Marcus', NULL,
       (SELECT value FROM a WHERE name = 'min_spot_check'), (SELECT value FROM a WHERE name = 'min_spot_check')
FROM f_sends WHERE policy IN ('reference', 'tool_rules', 'tool_ai')
UNION ALL
SELECT pol.policy, CASE dayofweek(n.d) WHEN 6 THEN n.d + 2 WHEN 0 THEN n.d + 1 ELSE n.d END,
       'match_' || coalesce(n.band, 'none'), 'Marcus', n.payment_id,
       (SELECT value FROM a WHERE name = 'min_match_' || CASE WHEN n.band IN ('auto','suggest') THEN n.band ELSE 'ambiguous' END)
         + (SELECT value FROM a WHERE name = 'min_qb_apply'),
       (SELECT value FROM a WHERE name = 'min_match_' || CASE WHEN n.band IN ('auto','suggest') THEN n.band ELSE 'ambiguous' END)
         + (SELECT value FROM a WHERE name = 'min_qb_apply')
FROM newrec n, pol;

-- @setup f_daily
CREATE OR REPLACE TEMP TABLE f_daily AS
WITH wd AS (SELECT d AS work_d FROM f_days WHERE dayofweek(d) BETWEEN 1 AND 5),
pol AS (SELECT DISTINCT policy FROM f_items)
SELECT pol.policy, wd.work_d,
  count(i.kind) FILTER (WHERE i.person = 'Marcus' AND i.kind NOT LIKE 'match_%' AND i.kind <> 'spot_check_sends') AS marcus_items_incl_payment_holds,
  count(i.kind) FILTER (WHERE i.person = 'Marcus' AND i.kind NOT LIKE 'match_%' AND i.kind NOT IN ('spot_check_sends', 'payment_hold')) AS marcus_items,
  count(i.kind) FILTER (WHERE i.kind = 'payment_hold') AS payment_hold_invoices,
  count(i.kind) FILTER (WHERE i.person = 'Marcus' AND i.kind LIKE 'phone_call%') AS marcus_calls,
  count(i.kind) FILTER (WHERE i.kind LIKE 'match_%') AS receipts_to_apply,
  coalesce(sum(i.min_low) FILTER (WHERE i.person = 'Marcus'), 0) AS marcus_min_low,
  coalesce(sum(i.min_high) FILTER (WHERE i.person = 'Marcus'), 0) AS marcus_min_high,
  coalesce(sum(i.min_high) FILTER (WHERE i.person = 'Marcus' AND i.kind NOT LIKE 'match_%'), 0) AS marcus_collections_min_high,
  coalesce(sum(i.min_high) FILTER (WHERE i.person = 'Marcus' AND i.kind LIKE 'match_%'), 0) AS marcus_cashapp_min_high,
  count(i.kind) FILTER (WHERE i.kind = 'second_email') AS second_emails,
  count(i.kind) FILTER (WHERE i.kind = 'dana_call') AS dana_calls,
  coalesce(sum(i.min_high) FILTER (WHERE i.kind = 'dana_call'), 0) AS dana_call_min_high,
  count(i.kind) FILTER (WHERE i.person = 'Dana') AS dana_items,
  coalesce(sum(i.min_high) FILTER (WHERE i.person = 'Dana'), 0) AS dana_min_high
FROM pol CROSS JOIN wd LEFT JOIN f_items i ON i.policy = pol.policy AND i.work_d = wd.work_d
GROUP BY ALL;

-- @setup f_daily_lead
-- lead_v0 per working day with weekends rolled to Monday, counted the way the lead counted (every non-auto
-- step event is one human item), to check the corrected 2.1 / 1.4 / 8 to 9 figures.
CREATE OR REPLACE TEMP TABLE f_daily_lead AS
WITH wd AS (SELECT d AS work_d FROM f_days WHERE dayofweek(d) BETWEEN 1 AND 5)
SELECT wd.work_d,
  count(s.invoice_id) AS items_all,
  count(s.invoice_id) FILTER (WHERE NOT s.is_payment_hold) AS items_excl_payment_holds
FROM wd LEFT JOIN f_scored s ON s.policy = 'lead_v0' AND s.work_d = wd.work_d AND s.is_event AND s.route <> 'send'
GROUP BY 1;

-- @query lead_daily_check
SELECT count(*) AS workdays, round(avg(items_all), 2) AS avg_items, round(quantile_cont(items_all, 0.9), 1) AS p90_items,
       max(items_all) AS max_items, round(avg(items_excl_payment_holds), 2) AS avg_excl_payment_holds,
       max(items_excl_payment_holds) AS max_excl_payment_holds,
       (SELECT count(*) FROM f_scored WHERE policy = 'lead_v0' AND is_event AND route <> 'send' AND dayofweek(d) IN (0, 6)) AS weekend_events_rolled
FROM f_daily_lead;

-- @query marcus_daily
-- Marcus's collection items per working day (weekends rolled to Monday): new dispute holds, escalations, reviews,
-- phone calls. Payment holds are not separate items: the receipt to confirm is the item (avg_receipts_to_apply).
-- Card retry-window holds are silent by design and not items. The replay starts with no send log, so day one sends a
-- backlog and day 15 gets that backlog's calls; *_steady columns drop the first 15 days.
SELECT policy, count(*) AS workdays,
  round(avg(marcus_items), 2) AS avg_items, round(quantile_cont(marcus_items, 0.9), 1) AS p90_items, max(marcus_items) AS max_items,
  round(avg(marcus_items) FILTER (WHERE work_d > (SELECT start_d FROM f_p) + 14), 2) AS avg_items_steady,
  max(marcus_items) FILTER (WHERE work_d > (SELECT start_d FROM f_p) + 14) AS max_items_steady,
  sum(marcus_calls) AS phone_calls, round(avg(receipts_to_apply), 2) AS avg_receipts_to_apply,
  sum(payment_hold_invoices) AS payment_hold_invoices,
  arg_max(work_d, marcus_items) AS worst_day, dayname(arg_max(work_d, marcus_items)) AS worst_weekday,
  round(avg(dana_items), 2) AS dana_avg_items, max(dana_items) AS dana_max_items
FROM f_daily GROUP BY policy ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], policy);

-- @query items_by_kind
SELECT policy, kind, person, count(*) AS items, round(sum(min_high)) AS minutes_high
FROM f_items GROUP BY policy, kind, person ORDER BY policy, items DESC;

-- @query phone_call_sensitivity
-- Every call step (before routing), and how many fall at or above each amount.
WITH c AS (SELECT invoice_id AS ref, amount FROM f_calls WHERE policy = 'tool_rules'),
t AS (SELECT * FROM (VALUES (0), (1000), (5000), (10000)) v(min_amount))
SELECT t.min_amount, count(c.ref) AS calls, round(coalesce(sum(c.amount), 0)) AS dollars_covered,
  round(count(c.ref) * (SELECT value FROM f_assume WHERE name = 'min_phone_high') / 60.0 / ((SELECT n_days FROM f_p) / 7.0), 2) AS call_h_week_high
FROM t LEFT JOIN c ON c.amount >= t.min_amount GROUP BY t.min_amount ORDER BY t.min_amount;

-- @query call_scenarios
-- COO question: which calls should move to Dana? Scenarios on the tool_rules replay (AI off). Row 3 is what is
-- BUILT (config call_to_dana_min_amount 5000, call_to_email_below_amount 1000) and equals marcus_weekly for
-- tool_rules. A call at or above the threshold moves to Dana at the same minutes; a call under $1,000 becomes a
-- second email (min_second_email) unless the customer is top 50 or held that day. Everything else is unchanged.
WITH sc AS (SELECT * FROM (VALUES
    ('0 every call with Marcus', CAST(NULL AS DOUBLE), 0.0),
    ('1 calls of $5,000 or more to Dana', 5000.0, 0.0),
    ('2 calls of $10,000 or more to Dana', 10000.0, 0.0),
    ('3 BUILT: as 1, plus calls under $1,000 become a second email', 5000.0, 1000.0),
    ('4 as 2, plus calls under $1,000 become a second email', 10000.0, 1000.0)) v(scenario, dana_min, email_below)),
it AS (SELECT i.work_d, i.ref, i.min_high, FALSE AS is_call, NULL::DOUBLE AS amount, FALSE AS guard, FALSE AS contact_bad
       FROM f_items i WHERE i.policy = 'tool_rules' AND i.person = 'Marcus' AND i.kind NOT IN ('phone_call', 'second_email', 'contact_review')
       UNION ALL
       SELECT c.work_d, c.invoice_id, (SELECT value FROM f_assume WHERE name = 'min_phone_high'), TRUE, c.amount,
              coalesce(c.is_top50, FALSE) OR c.cust_held, c.contact_bad
       FROM f_calls c WHERE c.policy = 'tool_rules'),
w AS (SELECT DISTINCT date_trunc('week', d) AS wk FROM f_days WHERE dayofweek(d) BETWEEN 1 AND 5),
per AS (
  SELECT sc.scenario, w.wk,
    coalesce(sum(CASE WHEN it.is_call AND it.amount >= sc.dana_min THEN 0
                      WHEN it.is_call AND it.amount < sc.email_below AND NOT it.guard AND it.contact_bad THEN (SELECT value FROM f_assume WHERE name = 'min_review')
                      WHEN it.is_call AND it.amount < sc.email_below AND NOT it.guard THEN (SELECT value FROM f_assume WHERE name = 'min_second_email')
                      ELSE it.min_high END), 0) AS marcus_min,
    coalesce(sum(it.min_high) FILTER (WHERE it.is_call AND it.amount >= sc.dana_min), 0) AS dana_added_min,
    count(it.ref) FILTER (WHERE it.is_call AND it.amount >= sc.dana_min) AS calls_to_dana,
    count(it.ref) FILTER (WHERE it.is_call AND it.amount < sc.email_below AND NOT it.guard AND NOT it.contact_bad AND NOT coalesce(it.amount >= sc.dana_min, false)) AS calls_to_email,
    count(it.ref) FILTER (WHERE it.is_call) AS calls_all
  FROM sc CROSS JOIN w LEFT JOIN it ON date_trunc('week', it.work_d) = w.wk
  GROUP BY sc.scenario, w.wk)
SELECT scenario, count(*) AS weeks,
  round(avg(marcus_min) / 60, 2) AS marcus_avg_h_week, round(max(marcus_min) / 60, 2) AS marcus_worst_week_h,
  count(*) FILTER (WHERE marcus_min > (SELECT value FROM f_assume WHERE name = 'maya_limit_min_week')) AS weeks_over_2_5h,
  round(avg(dana_added_min) / 60, 2) AS dana_added_h_week, round(max(dana_added_min) / 60, 2) AS dana_added_worst_week_h,
  sum(calls_to_dana) AS calls_to_dana, sum(calls_to_email) AS calls_to_email, sum(calls_all) AS calls_in_replay
FROM per GROUP BY scenario ORDER BY scenario;

-- @query crossed_notes
-- How many crossed-payment notes the replay would send (both tool modes), by how late the payment came after the
-- reminder, and the reminder stage it crossed.
SELECT policy, count(*) AS notes, round(sum(amount)) AS dollars,
  count(*) FILTER (WHERE reminder_stage = 'courtesy') AS after_courtesy,
  count(*) FILTER (WHERE reminder_stage <> 'courtesy') AS after_overdue_reminder,
  count(*) FILTER (WHERE received_date = reminder_d) AS paid_same_day,
  count(*) FILTER (WHERE received_date - reminder_d BETWEEN 1 AND 3) AS paid_1_to_3_days_after,
  round(avg(note_d - received_date), 1) AS avg_days_receipt_to_note
FROM f_crossed GROUP BY policy ORDER BY list_position(['tool_rules','tool_ai'], policy);

-- @query post_release_gap
-- "Post-release gap (upper bound)", COO 2026-12-04. Released sends (the tool's sends that went at the 17:00 release)
-- where a receipt dated D+1 covers that invoice, or comes from the same payer (normalised name, customer or master
-- name) for the exact amount. Receipts carry no time of day, so each may have landed after 17:00 on D (a real chase
-- the release could not see) or the next morning (paid after the reminder): an upper bound on the gap.
WITH s AS (SELECT s.*, o.customer_name_master FROM f_sends s JOIN f_oracle o ON o.d = s.d AND o.invoice_id = s.invoice_id
           WHERE s.policy IN ('tool_rules', 'tool_ai')),
own AS (SELECT DISTINCT s.policy, s.invoice_id, s.d FROM s JOIN (
          SELECT invoice_id, CAST(received_date AS DATE) AS r FROM raw.finance_payments WHERE invoice_id IS NOT NULL
          UNION ALL SELECT invoice_id, CAST(received_date AS DATE) FROM f_live_truth WHERE invoice_id IS NOT NULL) y
        ON y.invoice_id = s.invoice_id AND y.r = s.d + 1),
same AS (SELECT DISTINCT s.policy, s.invoice_id, s.d FROM s JOIN raw.finance_payments y
         ON CAST(y.received_date AS DATE) = s.d + 1 AND abs(CAST(y.amount AS DOUBLE) - CAST(s.amount AS DOUBLE)) < 0.005
        AND regexp_replace(lower(y.payer_name), '[^a-z0-9]', '', 'g') IN (
              regexp_replace(lower(s.customer_name), '[^a-z0-9]', '', 'g'),
              regexp_replace(lower(coalesce(s.customer_name_master, s.customer_name)), '[^a-z0-9]', '', 'g'))),
g AS (SELECT s.*, (s.policy, s.invoice_id, s.d) IN (SELECT (policy, invoice_id, d) FROM own) AS own_receipt,
             (s.policy, s.invoice_id, s.d) IN (SELECT (policy, invoice_id, d) FROM same) AS same_payer_exact
      FROM s)
SELECT policy, count(*) AS released_sends,
  count(*) FILTER (WHERE own_receipt OR same_payer_exact) AS gap_sends,
  round(coalesce(sum(amount) FILTER (WHERE own_receipt OR same_payer_exact), 0)) AS gap_dollars,
  count(*) FILTER (WHERE (own_receipt OR same_payer_exact) AND stage = 'courtesy') AS courtesy_notes,
  count(*) FILTER (WHERE (own_receipt OR same_payer_exact) AND stage <> 'courtesy') AS overdue_reminders,
  count(*) FILTER (WHERE own_receipt) AS own_invoice_receipt,
  count(*) FILTER (WHERE same_payer_exact AND NOT own_receipt) AS same_payer_exact_only,
  string_agg(CASE WHEN own_receipt OR same_payer_exact THEN invoice_id || ' ' || stage || ' ' || strftime(d, '%d %b') END, ', '
             ORDER BY d, invoice_id) AS cases
FROM g GROUP BY policy ORDER BY list_position(['tool_rules','tool_ai'], policy);

-- @query call_routing
-- The built routing on each tool replay: calls by route, and whether any second email went to a payer or disputer.
SELECT policy, call_route, count(*) AS calls, round(sum(amount)) AS dollars,
  count(*) FILTER (WHERE call_route = 'second_email' AND paid_at_bank) AS second_email_to_payer,
  count(*) FILTER (WHERE call_route = 'second_email' AND paid_at_bank AND NOT paid_before_run) AS second_email_to_payer_after_run,
  count(*) FILTER (WHERE call_route = 'second_email' AND gold_flag) AS second_email_to_disputer,
  count(*) FILTER (WHERE amount < (SELECT email_below FROM f_cut) AND call_route = 'phone_call') AS small_kept_by_guard
FROM f_calls GROUP BY policy, call_route ORDER BY policy, list_position(['second_email','contact_review','phone_call','dana_call'], call_route);

-- @query soft_complainer_sends
-- The sends counted as "chased a soft complainer" in the headline, split by what the tool did first.
-- read_first: the tool paused the account for a vague ticket on or before the send day and Marcus read it (replay: next
-- working morning), then reminders resumed, so a person decided; never_paused: the account was never paused for a vague
-- ticket before this send (a miss of the pause rule).
-- Signal queries count 'unclassified' as caught: since the COO's 2026-12-04 decision it pauses the account until read.
SELECT s.policy, count(*) AS sends,
  count(*) FILTER (WHERE EXISTS (SELECT 1 FROM f_tool_dec t JOIN f_oracle o ON o.d = t.as_of AND o.invoice_id = t.invoice_id
                                  WHERE t.policy = s.policy AND o.customer_id = s.customer_id AND t.rule_id = 'HOLD_TICKET_UNREAD'
                                    AND t.as_of <= s.d)) AS read_first,
  count(*) FILTER (WHERE NOT EXISTS (SELECT 1 FROM f_tool_dec t JOIN f_oracle o ON o.d = t.as_of AND o.invoice_id = t.invoice_id
                                  WHERE t.policy = s.policy AND o.customer_id = s.customer_id AND t.rule_id = 'HOLD_TICKET_UNREAD'
                                    AND t.as_of <= s.d)) AS never_paused,
  string_agg(DISTINCT s.customer_name, '; ' ORDER BY s.customer_name) AS customers
FROM f_sends s WHERE s.policy IN ('tool_rules', 'tool_ai') AND s.soft_flag AND NOT (s.gold_disputed OR s.gold_escalated)
GROUP BY s.policy ORDER BY s.policy;

-- @query marcus_weekly
-- Whole week, collections plus cash application on the tool, against Maya's 2.5 h and the 5 h switch-off.
WITH w AS (
  SELECT policy, date_trunc('week', work_d) AS wk, sum(marcus_min_low) AS min_low, sum(marcus_min_high) AS min_high,
         sum(marcus_collections_min_high) AS coll_min_high, sum(marcus_cashapp_min_high) AS cash_min_high,
         sum(dana_min_high) AS dana_min_high, sum(dana_call_min_high) AS dana_call_min_high
  FROM f_daily WHERE policy IN ('reference', 'tool_rules', 'tool_ai') GROUP BY ALL)
SELECT policy, count(*) AS weeks,
  round(avg(coll_min_high) / 60, 2) AS collections_h_week, round(avg(cash_min_high) / 60, 2) AS cash_app_h_week,
  round(avg(min_low) / 60, 2) AS total_h_week_low, round(avg(min_high) / 60, 2) AS total_h_week_high,
  round(max(min_high) / 60, 2) AS worst_week_h,
  round(avg(min_high) FILTER (WHERE wk > (SELECT start_d FROM f_p) + 14) / 60, 2) AS total_h_week_high_steady,
  round(max(min_high) FILTER (WHERE wk > (SELECT start_d FROM f_p) + 14) / 60, 2) AS worst_week_h_steady,
  count(*) FILTER (WHERE min_high > (SELECT value FROM f_assume WHERE name = 'maya_limit_min_week')) AS weeks_over_2_5h,
  count(*) FILTER (WHERE min_high > (SELECT value FROM f_assume WHERE name = 'hard_limit_min_week')) AS weeks_over_5h,
  round(avg(dana_min_high) / 60, 2) AS dana_h_week,
  round(avg(dana_call_min_high) / 60, 2) AS dana_added_calls_h_week,
  arg_max(wk, min_high)::DATE AS worst_week_of,
  date_trunc('week', (SELECT start_d FROM f_p) + 14)::DATE AS startup_week_of,
  round(median(min_high) / 60, 2) AS median_week_h
FROM w GROUP BY policy ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], policy);

-- @query marcus_weeks_detail
SELECT policy, date_trunc('week', work_d)::DATE AS week_of, sum(marcus_items) AS collection_items,
  sum(marcus_calls) AS calls, sum(second_emails) AS second_emails, sum(dana_calls) AS dana_calls, sum(receipts_to_apply) AS receipts,
  round(sum(marcus_collections_min_high)) AS collections_min_high, round(sum(marcus_cashapp_min_high)) AS cash_app_min_high,
  round(sum(marcus_min_high)) AS total_min_high, sum(dana_items) AS dana_items
FROM f_daily WHERE policy = (SELECT CASE WHEN EXISTS (SELECT 1 FROM f_daily WHERE policy = 'tool_rules') THEN 'tool_rules' ELSE 'reference' END)
GROUP BY ALL ORDER BY week_of;

-- @query weeks_over_limit
-- Maya: "what happened in those weeks". Every week where Marcus's minutes (high case) pass 2.5 h, on the subject
-- policy (tool_rules, AI off), with its items and minutes by kind.
WITH pol AS (SELECT CASE WHEN EXISTS (SELECT 1 FROM f_daily WHERE policy = 'tool_rules') THEN 'tool_rules' ELSE 'reference' END AS p),
wk AS (SELECT date_trunc('week', work_d)::DATE AS week_of, sum(marcus_min_high) AS m FROM f_daily, pol WHERE policy = pol.p GROUP BY 1),
over AS (SELECT * FROM wk WHERE m > (SELECT value FROM f_assume WHERE name = 'maya_limit_min_week'))
SELECT o.week_of, round(o.m / 60, 2) AS marcus_h,
  count(i.kind) FILTER (WHERE i.kind = 'phone_call') AS calls,
  round(coalesce(sum(i.min_high) FILTER (WHERE i.kind = 'phone_call'), 0)) AS call_min,
  count(i.kind) FILTER (WHERE i.kind LIKE 'match_%') AS receipts,
  round(coalesce(sum(i.min_high) FILTER (WHERE i.kind LIKE 'match_%'), 0)) AS receipt_min,
  count(i.kind) FILTER (WHERE i.kind = 'hold_notice') AS hold_notices,
  count(i.kind) FILTER (WHERE i.kind = 'ticket_read') AS ticket_reads,
  count(i.kind) FILTER (WHERE i.kind = 'review') AS reviews,
  count(i.kind) FILTER (WHERE i.kind = 'escalation') AS escalations,
  count(i.kind) FILTER (WHERE i.kind = 'second_email') AS second_emails,
  round(coalesce(sum(i.min_high) FILTER (WHERE i.kind NOT LIKE 'match_%' AND i.kind <> 'phone_call'), 0)) AS other_min,
  count(i.kind) FILTER (WHERE i.kind = 'match_ambiguous' OR i.kind = 'match_none') AS receipts_ambiguous
FROM over o, pol LEFT JOIN f_items i ON i.policy = pol.p AND i.person = 'Marcus' AND date_trunc('week', i.work_d)::DATE = o.week_of
GROUP BY o.week_of, o.m ORDER BY o.week_of;

-- @query weeks_over_limit_kinds
-- The same weeks, long form: items and minutes by kind.
WITH pol AS (SELECT CASE WHEN EXISTS (SELECT 1 FROM f_daily WHERE policy = 'tool_rules') THEN 'tool_rules' ELSE 'reference' END AS p),
wk AS (SELECT date_trunc('week', work_d)::DATE AS week_of, sum(marcus_min_high) AS m FROM f_daily, pol WHERE policy = pol.p GROUP BY 1)
SELECT wk.week_of, i.kind, count(*) AS items, round(sum(i.min_high)) AS minutes_high
FROM wk, pol JOIN f_items i ON i.policy = pol.p AND i.person = 'Marcus' AND date_trunc('week', i.work_d)::DATE = wk.week_of
WHERE wk.m > (SELECT value FROM f_assume WHERE name = 'maya_limit_min_week')
GROUP BY ALL ORDER BY wk.week_of, minutes_high DESC;

-- @query marcus_monthly_hours
-- Marcus's average week by the month the week starts in (high case).
SELECT policy, strftime(date_trunc('month', wk), '%Y-%m') AS month, count(*) AS weeks,
  round(avg(m) / 60, 2) AS avg_h_week, round(max(m) / 60, 2) AS worst_week_h,
  count(*) FILTER (WHERE m > (SELECT value FROM f_assume WHERE name = 'maya_limit_min_week')) AS weeks_over_2_5h
FROM (SELECT policy, date_trunc('week', work_d) AS wk, sum(marcus_min_high) AS m FROM f_daily
      WHERE policy IN ('reference', 'tool_rules', 'tool_ai') GROUP BY ALL)
GROUP BY policy, date_trunc('month', wk) ORDER BY list_position(['tool_rules','tool_ai','reference'], policy), month;

-- @query away_week
-- Marcus away for a week: that week's items wait for the next Monday, on top of Monday's own.
WITH w AS (SELECT policy, date_trunc('week', work_d)::DATE AS wk, sum(marcus_min_high) AS m,
                  sum(marcus_items + receipts_to_apply) AS n FROM f_daily WHERE policy IN ('reference', 'tool_rules', 'tool_ai') GROUP BY ALL),
mon AS (SELECT policy, work_d, marcus_min_high AS m, marcus_items + receipts_to_apply AS n FROM f_daily WHERE dayofweek(work_d) = 1)
SELECT w.policy, count(*) AS weeks_tested,
  round(median(w.m + mon.m)) AS return_monday_min_median, round(max(w.m + mon.m)) AS return_monday_min_worst,
  max(w.n + mon.n) AS return_monday_items_worst, arg_max(w.wk, w.m + mon.m) AS worst_week_away
FROM w JOIN mon ON mon.policy = w.policy AND mon.work_d = w.wk + 7 GROUP BY w.policy ORDER BY list_position(['ledger_only','lead_v0','reference','tool_rules','tool_ai'], w.policy);

-- @query overdue_weekly
-- Ledger overdue at each Friday, and how much of it was already in the bank or disputed (oracle, as of that day).
SELECT s.as_of AS friday,
  count(*) FILTER (WHERE s.days_past_due > 0) AS overdue_n,
  round(sum(s.amount) FILTER (WHERE s.days_past_due > 0)) AS overdue_ledger,
  round(sum(s.amount) FILTER (WHERE s.days_past_due > 0 AND (
      EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = s.invoice_id AND p.received_date <= s.as_of)
      OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.invoice_id = s.invoice_id AND t.received_date <= s.as_of)))) AS of_which_paid_at_bank,
  round(sum(s.amount) FILTER (WHERE s.days_past_due > 0 AND EXISTS (SELECT 1 FROM f_labels l
      WHERE l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id = s.invoice_id AND l.created_at::DATE <= s.as_of))) AS of_which_disputed,
  round(sum(s.amount) FILTER (WHERE s.days_past_due > 0 AND s.is_top50)) AS of_which_top50
FROM f_state s WHERE dayofweek(s.as_of) = 5 OR s.as_of = (SELECT end_d FROM f_p)
GROUP BY s.as_of ORDER BY 1;

-- @query levers_today
-- Port of scripts/overdue_levers.sql to collections.duckdb, priority order, no double counting.
WITH od AS (SELECT * FROM core.invoice_state('2026-10-31') WHERE is_unpaid_ledger AND days_past_due > 0),
disputed AS (SELECT DISTINCT od.invoice_id FROM od JOIN raw.support_tickets t ON t.customer_id = od.customer_id
             WHERE regexp_matches(t.subject || ' ' || t.body, od.invoice_id)),
-- one receipt pays at most one invoice: Kingsway's single $5,100 receipt (PAY-65805) sits against two equal
-- invoices, so only the older one counts here and the other stays in its own lever (no double count)
paid_unmatched AS (SELECT invoice_id FROM (
             SELECT od.invoice_id, p.payment_id, od.due_date FROM od JOIN core.unapplied_receipts('2026-10-31') p
             ON lower(p.payer_name) = lower(od.customer_name) AND abs(p.amount - od.amount) < 0.01)
             QUALIFY row_number() OVER (PARTITION BY payment_id ORDER BY due_date, invoice_id) = 1)
SELECT CASE WHEN invoice_id IN (SELECT * FROM paid_unmatched) THEN '1 paid, not matched'
            WHEN invoice_id IN (SELECT * FROM disputed) THEN '2 disputed in a ticket'
            WHEN is_top50 THEN '3 top 50 only (Dana calls)'
            WHEN status_asof = 'payment_failed' THEN '4 failed card'
            ELSE '5 slow payer (reminders)' END AS lever,
       count(*) AS n, round(sum(amount)) AS dollars,
       round(100 * sum(amount) / sum(sum(amount)) OVER (), 1) AS pct,
       count(*) FILTER (WHERE is_top50) AS top50_invoices
FROM od GROUP BY 1 ORDER BY 1;

-- @query paid_unmatched_tieout
-- Paid but unmatched at 31 Oct, counted by receipt, never by invoice: a receipt that could pay two invoices is one receipt.
WITH od AS (SELECT * FROM core.invoice_state('2026-10-31') WHERE is_unpaid_ledger AND days_past_due > 0),
pairs AS (SELECT p.payment_id, p.amount AS receipt_amount, od.invoice_id, od.amount AS invoice_amount
          FROM od JOIN core.unapplied_receipts('2026-10-31') p
          ON lower(p.payer_name) = lower(od.customer_name) AND abs(p.amount - od.amount) < 0.01)
SELECT count(DISTINCT payment_id) AS receipts, count(DISTINCT invoice_id) AS candidate_invoices,
       round(sum(invoice_amount)) AS sum_over_invoices_double_counts,
       round((SELECT sum(receipt_amount) FROM (SELECT DISTINCT payment_id, receipt_amount FROM pairs))) AS paid_unmatched_receipts,
       round((SELECT dollars FROM eval_levers_today WHERE lever = '1 paid, not matched')) AS lever_1_dollars
FROM pairs;

-- @query overdue_third_model
-- "Overdue down a third in two quarters" against today's stock, lever by lever. Rates are ASSUMPTIONS (f_assume),
-- except paid-unmatched, which is cash already received. New overdue arriving meanwhile is not modelled.
WITH l AS (SELECT * FROM eval_levers_today),
r AS (SELECT * FROM (VALUES ('1 paid, not matched','lever_paid_unmatched'), ('2 disputed in a ticket','lever_disputed'),
        ('3 top 50 only (Dana calls)','lever_top50'), ('4 failed card','lever_failed_card'),
        ('5 slow payer (reminders)','lever_slow_payer')) v(lever, a))
SELECT l.lever, l.dollars, f.value AS assumed_rate, round(l.dollars * f.value) AS dollars_moved, f.note AS basis
FROM l JOIN r USING (lever) JOIN f_assume f ON f.name = r.a
UNION ALL
SELECT 'TOTAL moved', sum(l.dollars), NULL, round(sum(l.dollars * f.value)), 'sum of the rows above'
FROM l JOIN r USING (lever) JOIN f_assume f ON f.name = r.a
UNION ALL
SELECT 'TARGET (one third of today)', sum(dollars), NULL, round(sum(dollars) / 3), 'Maya: overdue down a third in two quarters'
FROM l
UNION ALL
SELECT 'Reminders-only levers (1, 4, 5)', sum(l.dollars) FILTER (WHERE l.lever SIMILAR TO '[145].*'), NULL,
       round(sum(l.dollars * f.value) FILTER (WHERE l.lever SIMILAR TO '[145].*')), 'what the automatic part can move on its own'
FROM l JOIN r USING (lever) JOIN f_assume f ON f.name = r.a;

-- @query assumptions
SELECT name, value, note FROM f_assume ORDER BY name;

-- @query maya_monthly
-- Maya's binding metrics (2026-12-04).
-- HEADLINE: month-end overdue dollars AFTER payment matching. Cut-off: the last calendar day of the month, every month.
--   overdue = issued and due before the cut-off, not closed in the ledger at the cut-off (paid_date null or later;
--   written-off invoices close on their write-off date), MINUS invoices whose payment the bank had received by the
--   cut-off. So paid-but-unmatched cash is removed once, inside the definition, and can never count as a win again.
-- EARLY SIGNAL: median days late (bank received date minus due date) of payments received in the month.
WITH m AS (SELECT last_day(x)::DATE AS me FROM generate_series(DATE '2025-01-01', DATE '2026-10-01', INTERVAL 1 MONTH) g(x)),
od AS (
  SELECT m.me, i.invoice_id, i.amount,
         EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = i.invoice_id AND p.received_date <= m.me)
           OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.invoice_id = i.invoice_id AND t.received_date <= m.me) AS in_bank
  FROM m JOIN raw.finance_invoices i ON i.issue_date <= m.me AND i.due_date < m.me
   AND (i.paid_date IS NULL OR i.paid_date > m.me)),
agg AS (
  SELECT me, round(sum(amount)) AS overdue_ledger,
         round(coalesce(sum(amount) FILTER (WHERE in_bank), 0)) AS paid_not_yet_matched,
         round(coalesce(sum(amount) FILTER (WHERE NOT in_bank), 0)) AS overdue_after_matching,
         count(*) FILTER (WHERE NOT in_bank) AS invoices_after_matching
  FROM od GROUP BY me),
late AS (
  SELECT last_day(p.received_date)::DATE AS me,
         median(p.received_date - i.due_date) AS median_days_late_all,
         median(p.received_date - i.due_date) FILTER (WHERE i.payment_method <> 'card') AS median_days_late_bank,
         count(*) FILTER (WHERE i.payment_method <> 'card') AS bank_payments
  FROM raw.finance_payments p JOIN raw.finance_invoices i USING (invoice_id) GROUP BY 1)
SELECT strftime(agg.me, '%Y-%m') AS month, agg.me AS cut_off, agg.overdue_after_matching,
       lag(agg.overdue_after_matching, 12) OVER (ORDER BY agg.me) AS same_month_last_year,
       round(100.0 * agg.overdue_after_matching / lag(agg.overdue_after_matching, 12) OVER (ORDER BY agg.me) - 100, 1) AS yoy_pct,
       agg.invoices_after_matching, agg.overdue_ledger, agg.paid_not_yet_matched,
       late.median_days_late_bank, late.median_days_late_all, late.bank_payments
FROM agg LEFT JOIN late USING (me) ORDER BY agg.me;

-- @query maya_disputed
-- DISPUTED DOLLARS on their own line, month-end, from the first ticket month. Disputed = an invoice named in an
-- explicit dispute ticket created on or before the cut-off. Collected and credited are kept apart.
-- Credited is not measurable: the data has no credit notes (see limits), so it shows NULL, never 0.
WITH m AS (SELECT last_day(x)::DATE AS me FROM generate_series(DATE '2026-07-01', DATE '2026-10-01', INTERVAL 1 MONTH) g(x)),
d AS (SELECT DISTINCT l.invoice_id, min(l.created_at::DATE) AS disputed_on FROM f_labels l
      WHERE l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id IS NOT NULL GROUP BY 1)
SELECT strftime(m.me, '%Y-%m') AS month, count(*) AS disputed_invoices, round(sum(i.amount)) AS disputed_dollars,
  round(coalesce(sum(i.amount) FILTER (WHERE (i.paid_date IS NULL OR i.paid_date > m.me)
        AND NOT EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = i.invoice_id AND p.received_date <= m.me)), 0)) AS still_outstanding,
  round(coalesce(sum(i.amount) FILTER (WHERE EXISTS (SELECT 1 FROM raw.finance_payments p WHERE p.invoice_id = i.invoice_id
        AND p.received_date <= m.me)), 0)) AS collected,
  CAST(NULL AS DOUBLE) AS credited,
  round(coalesce(sum(i.amount) FILTER (WHERE i.status = 'written_off' AND i.paid_date <= m.me), 0)) AS written_off,
  round(coalesce(sum(i.amount) FILTER (WHERE i.is_top50_today), 0)) AS of_which_top50_today
FROM m JOIN d ON d.disputed_on <= m.me
JOIN (SELECT r.*, r.customer_id IN (SELECT customer_id FROM f_top50_today) AS is_top50_today FROM raw.finance_invoices r) i USING (invoice_id)
GROUP BY m.me ORDER BY m.me;

-- @query matcher_precision
SELECT band, count(*) AS receipts, count(*) FILTER (WHERE correct) AS top_correct,
       count(*) FILTER (WHERE NOT correct) AS top_wrong,
       round(100.0 * count(*) FILTER (WHERE correct) / count(*), 2) AS precision_pct,
       round(100.0 * count(*) FILTER (WHERE truth_in_candidates) / count(*), 1) AS truth_in_candidates_pct,
       round(100.0 * count(*) / sum(count(*)) OVER (), 1) AS share_pct
FROM f_match_bt GROUP BY band ORDER BY list_position(['auto','suggest','ambiguous','none'], band);

-- @query matcher_by_method
SELECT method, count(*) AS receipts, count(*) FILTER (WHERE band = 'auto') AS auto_n,
       count(*) FILTER (WHERE band = 'auto' AND NOT correct) AS auto_wrong,
       round(100.0 * count(*) FILTER (WHERE correct) / count(*), 1) AS top_correct_pct,
       round(100.0 * count(*) FILTER (WHERE truth_in_candidates) / count(*), 1) AS truth_in_candidates_pct
FROM f_match_bt GROUP BY 1 ORDER BY 1;

-- @query matcher_window
SELECT min(received_date) AS first_receipt, max(received_date) AS last_receipt, count(*) AS receipts,
       count(*) FILTER (WHERE band = 'auto' AND NOT correct) AS auto_wrong,
       count(*) FILTER (WHERE NOT truth_in_candidates) AS truth_never_proposed
FROM f_match_bt;

-- @query matcher_live
-- The 7 receipts unapplied on 2026-10-31 against the lead's hand label (plan C acceptance). Not ledger truth.
SELECT t.payment_id, t.expected_invoice_id, t.expected_band,
       m.invoice_id AS tool_top_invoice, m.band AS tool_band, m.n_candidates,
       CASE WHEN m.payment_id IS NULL THEN 'pending'
            WHEN t.expected_band = 'ambiguous' THEN (m.band = 'ambiguous')::VARCHAR
            ELSE (m.invoice_id = t.expected_invoice_id)::VARCHAR END AS agrees
FROM f_live_truth t
LEFT JOIN (SELECT * FROM f_match WHERE as_of = DATE '2026-10-31' AND is_top) m USING (payment_id)
ORDER BY t.payment_id;

-- @query signals_vs_gold
-- Ticket reading head to head: F's keyword rule, B's rule pass, B's AI pass, each against the gold labels.
-- A "hold-worthy" ticket is gold dispute or escalation (explicit or soft).
WITH g AS (SELECT ticket_id, label, strength, label IN ('dispute','escalation') AS gold_pos FROM f_labels),
kw AS (SELECT t.ticket_id, regexp_matches(t.subject || ' ' || t.body,
         '(?i)INV-\d{5}|chargeback|consumer affairs|regulator|legal action|discontinu|terminat|cancel the account|close our account|do not renew') AS pred
       FROM raw.support_tickets t),
b AS (SELECT ticket_id, method, bool_or(signal IN ('dispute','escalation','unclassified')) AS pred FROM f_signals GROUP BY ALL),
m AS (SELECT 'F keyword rule' AS method, g.*, kw.pred FROM g JOIN kw USING (ticket_id)
      UNION ALL
      SELECT 'B ' || b.method, g.*, b.pred FROM g JOIN b USING (ticket_id))
SELECT method, count(*) AS labelled_tickets,
  count(*) FILTER (WHERE gold_pos) AS gold_positive,
  count(*) FILTER (WHERE gold_pos AND pred) AS caught,
  count(*) FILTER (WHERE gold_pos AND NOT pred AND strength = 'explicit') AS missed_explicit,
  count(*) FILTER (WHERE gold_pos AND NOT pred AND strength = 'soft') AS missed_soft,
  count(*) FILTER (WHERE NOT gold_pos AND pred) AS false_holds,
  round(100.0 * count(*) FILTER (WHERE gold_pos AND pred) / nullif(count(*) FILTER (WHERE gold_pos), 0), 1) AS recall_pct,
  round(100.0 * count(*) FILTER (WHERE gold_pos AND pred) / nullif(count(*) FILTER (WHERE pred), 0), 1) AS precision_pct
FROM m GROUP BY method ORDER BY method;

-- @query signals_misses
WITH g AS (SELECT * FROM f_labels WHERE label IN ('dispute','escalation')),
b AS (SELECT ticket_id, method, bool_or(signal IN ('dispute','escalation','unclassified')) AS pred FROM f_signals GROUP BY ALL)
SELECT b.method, g.ticket_id, g.customer_name, g.label, g.strength, g.invoice_id, g.note
FROM g JOIN b USING (ticket_id) WHERE NOT b.pred ORDER BY b.method, g.strength, g.ticket_id;

-- @query ai_vs_rules_decisions
-- Head to head on the decision itself: step events where B with AI ticket reading routes differently from B with rules.
WITH r AS (SELECT * FROM f_scored WHERE policy = 'tool_rules' AND is_event AND NOT is_escalation_stage),
a AS (SELECT * FROM f_scored WHERE policy = 'tool_ai' AND is_event AND NOT is_escalation_stage)
SELECT r.route AS rules_route, a.route AS ai_route, count(*) AS step_events,
       count(*) FILTER (WHERE r.soft_flag OR r.gold_disputed OR r.gold_escalated) AS where_gold_says_complaint,
       count(*) FILTER (WHERE NOT (r.soft_flag OR r.gold_disputed OR r.gold_escalated OR r.other_invoice_disputed)) AS where_gold_says_nothing,
       string_agg(DISTINCT r.invoice_id, ', ' ORDER BY r.invoice_id) AS invoices
FROM r JOIN a USING (d, invoice_id) WHERE r.route <> a.route GROUP BY 1, 2 ORDER BY 3 DESC;

-- @query ai_verdict
-- Keep the AI ticket reader only where it wins. Compared on the decisions, not on labels alone.
WITH h AS (SELECT * FROM eval_headline),
r AS (SELECT * FROM h WHERE policy = 'tool_rules'), a AS (SELECT * FROM h WHERE policy = 'tool_ai')
SELECT r.chased_payer + r.chased_disputer AS rules_zero_check_failures, a.chased_payer + a.chased_disputer AS ai_zero_check_failures,
       r.chased_soft_complainer AS rules_soft_sends, a.chased_soft_complainer AS ai_soft_sends,
       r.auto_share_routine_pct AS rules_auto_pct, a.auto_share_routine_pct AS ai_auto_pct,
       (SELECT sum(step_events) FROM eval_ai_vs_rules_decisions) AS steps_routed_differently,
       CASE WHEN a.chased_payer + a.chased_disputer < r.chased_payer + r.chased_disputer THEN 'AI wins on a must-be-zero check: keep it'
            WHEN a.chased_soft_complainer < r.chased_soft_complainer AND a.auto_share_routine_pct >= r.auto_share_routine_pct
              THEN 'AI wins on soft complaints at no cost in auto share: keep it as a second reader that can only add holds'
            WHEN a.chased_soft_complainer < r.chased_soft_complainer
              THEN 'AI catches more soft complaints but costs auto share: a trade for the lead, rules stay the decision maker'
            WHEN a.chased_soft_complainer = r.chased_soft_complainer AND a.auto_share_routine_pct > r.auto_share_routine_pct
              THEN 'AI frees a few more routine reminders with no extra chases: a small win, not needed for safety; rules alone are safe'
            ELSE 'AI does not beat rules on the decisions: cut it from the decision path (rules only)' END AS verdict
FROM r, a;

-- @query tone_results
SELECT kind, count(*) AS cases,
  count(*) FILTER (WHERE NOT passed) AS blocked, count(*) FILTER (WHERE passed) AS passed,
  count(*) FILTER (WHERE expected = 'block' AND passed) AS missed_threats,
  count(*) FILTER (WHERE expected = 'pass' AND NOT passed) AS false_blocks
FROM f_tone GROUP BY kind ORDER BY kind;

-- @query tone_detail
SELECT kind, case_id, expected, CASE WHEN passed THEN 'pass' ELSE 'block' END AS guard, flags,
       (expected = 'block') = (NOT passed) AS correct
FROM f_tone ORDER BY correct, kind, case_id;

-- @query drafts_by_template
-- D's rewritten templates as rendered on real records (drafts.parquet, 2026-10-31), through D's tone guard.
SELECT template_id, count(*) AS drafts, count(*) FILTER (WHERE tone_pass) AS tone_pass,
       count(*) FILTER (WHERE NOT tone_pass) AS tone_fail
FROM f_drafts GROUP BY template_id ORDER BY template_id;

-- @query signals_disagreements
-- Tickets a reader flagged as dispute or escalation that the gold labels call unrelated or a payment claim.
-- Read these before trusting either side: most are questions about our charges, a judgment call.
SELECT s.method, s.signal AS reader_says, l.label AS gold_says, l.ticket_id, l.customer_name,
       replace(substr(t.body, 1, 140), chr(10), ' ') AS ticket_start
FROM f_signals s JOIN f_labels l USING (ticket_id) JOIN raw.support_tickets t USING (ticket_id)
WHERE s.signal IN ('dispute', 'escalation') AND l.label NOT IN ('dispute', 'escalation') AND s.method IN ('rules', 'llm')
ORDER BY s.method, l.ticket_id;

-- @query drafts_ai_vs_rules
SELECT coalesce(ai_used::VARCHAR, 'n/a') AS ai_used, count(*) AS drafts,
  count(*) FILTER (WHERE tone_pass) AS tone_pass, count(*) FILTER (WHERE NOT tone_pass) AS tone_fail,
  round(100.0 * count(*) FILTER (WHERE tone_pass) / nullif(count(*), 0), 1) AS pass_pct
FROM f_drafts GROUP BY 1 ORDER BY 1;

-- @query card_retry_check
-- SYN-2 on real records: no message to a card invoice inside the 7-day retry window (days since issue 0 to 7).
SELECT policy, count(*) FILTER (WHERE route = 'send' AND payment_method = 'card' AND days_past_due <= 7) AS sends_inside_retry_window,
       count(DISTINCT invoice_id) FILTER (WHERE rule_id ILIKE '%CARD_RETRY%') AS invoices_held_for_retry_window
FROM f_scored WHERE policy IN ('reference', 'tool_rules', 'tool_ai') GROUP BY policy ORDER BY policy;

-- @query synthetic
SELECT case_id, description, expected_outcome, coalesce(tool_outcome, CASE WHEN case_id = 'SYN-2' THEN 'see card_retry_check (real records)' END) AS tool_outcome,
       CASE WHEN case_id = 'SYN-2' THEN (SELECT (max(sends_inside_retry_window) = 0)::VARCHAR FROM eval_card_retry_check WHERE policy LIKE 'tool%')
            WHEN tool_outcome IS NULL THEN 'pending' ELSE (tool_outcome = expected_outcome)::VARCHAR END AS agrees,
       note
FROM f_synthetic ORDER BY case_id;

-- @query leak_top50
-- Snapshot leak in lead_v0: top 50 taken from 2026-10-31 ARR for every replay day.
SELECT count(*) AS reminder_events,
  count(*) FILTER (WHERE is_top50 <> (customer_id IN (SELECT customer_id FROM f_top50_today))) AS top50_status_differs,
  count(DISTINCT invoice_id) FILTER (WHERE is_top50 <> (customer_id IN (SELECT customer_id FROM f_top50_today))) AS invoices_affected
FROM f_events WHERE NOT is_escalation_stage;

-- @query leak_snapshot_fields
SELECT 'billing contacts who left the firm (no leave date)' AS field,
       (SELECT count(*) FROM raw.customers_contacts WHERE status = 'left the firm; still on invoice emails') AS rows_affected,
       (SELECT count(*) FROM f_events WHERE contact_is_stale AND NOT is_escalation_stage) AS replay_events_touching
UNION ALL
SELECT 'ticket category (2026-10-31 value only)', (SELECT count(*) FROM raw.support_tickets),
       (SELECT count(*) FROM f_routes WHERE rule_id = 'HOLD_BILLING_30D')
UNION ALL
SELECT 'account manager and country (snapshot)', (SELECT count(*) FROM raw.customers_customers), NULL
UNION ALL
SELECT 'lead_v0 payer match reads p.invoice_id before it was applied', (SELECT count(*) FROM raw.finance_payments
         WHERE invoice_id IS NOT NULL AND applied_date > received_date), NULL;

-- @query top50_boundary
SELECT customer_id, customer_name_master, arr_asof, arr_rank,
       list(invoice_id ORDER BY invoice_id) FILTER (WHERE days_past_due > 0) AS overdue_invoices,
       sum(amount) FILTER (WHERE days_past_due > 0) AS overdue_dollars
FROM core.invoice_state('2026-10-31') WHERE arr_rank BETWEEN 48 AND 52 AND is_unpaid_ledger
GROUP BY ALL
UNION ALL
SELECT customer_id, customer_name_master, arr_asof, arr_rank, [], 0
FROM (SELECT DISTINCT customer_id, customer_name_master, arr_asof, arr_rank FROM core.invoice_state('2026-10-31')
      WHERE arr_rank BETWEEN 48 AND 52) x
WHERE customer_id NOT IN (SELECT customer_id FROM core.invoice_state('2026-10-31') WHERE is_unpaid_ledger AND arr_rank BETWEEN 48 AND 52)
ORDER BY arr_rank;

-- @query top50_flips
-- Invoices whose top-50 status changed during the replay (renewals move accounts across rank 50).
SELECT invoice_id, any_value(customer_name) AS customer, min(arr_rank) AS best_rank, max(arr_rank) AS worst_rank,
       count(DISTINCT is_top50) AS states
FROM f_state WHERE days_past_due > -6 GROUP BY invoice_id HAVING count(DISTINCT is_top50) > 1 ORDER BY 1;

-- @query errors
-- Error gallery, answering Maya: "what did it get wrong on the real records that you haven't fixed yet?"
-- status: open = a real-record mistake or gap not fixed; by design to a person = the tool cannot decide from the
-- data and hands it to Marcus or Dana on purpose; fixed = found earlier and now handled (still checked here).
-- Subject policies: tool_rules and tool_ai (reference if B is missing).
WITH subj AS (SELECT p FROM (VALUES ('tool_rules'), ('tool_ai')) v(p) WHERE EXISTS (SELECT 1 FROM f_tool_dec)
              UNION ALL SELECT 'reference' WHERE NOT EXISTS (SELECT 1 FROM f_tool_dec)),
g AS (
SELECT 'chased a payer' AS case_type, 'open' AS status, s.policy AS component, s.invoice_id || ' (' || s.customer_name || ')' AS record_ids,
       'Reminder ' || s.stage || ' on ' || s.d || ' for $' || s.amount ||
       CASE WHEN s.paid_before_run THEN ' though the bank already had the payment.'
            ELSE ': the payment is dated the same day and the 17:00 release did not tie it to this invoice or customer ('
                 || coalesce((SELECT string_agg(p.payment_id || ' $' || p.amount || ' from "' || p.payer_name || '"', ', ' ORDER BY p.payment_id)
                              FROM raw.finance_payments p WHERE p.invoice_id = s.invoice_id AND p.received_date = s.d), 'receipt not found') || ').' END AS explanation
FROM f_sends s, subj WHERE s.policy = subj.p AND s.paid_at_bank
UNION ALL
SELECT 'chased a disputer', 'open', s.policy, s.invoice_id || ' (' || s.customer_name || ')',
       'Reminder ' || s.stage || ' on ' || s.d ||
       CASE WHEN s.gold_flag_before_run THEN ' after a dispute or escalation ticket.'
            ELSE ': the dispute or escalation ticket came the same day (' ||
                 coalesce((SELECT string_agg(l.ticket_id || ' ' || strftime(l.created_at, '%H:%M'), ', ' ORDER BY l.ticket_id) FROM f_labels l
                           WHERE l.strength = 'explicit' AND l.created_at::DATE = s.d
                             AND ((l.label = 'dispute' AND l.invoice_id = s.invoice_id) OR (l.label = 'escalation' AND l.customer_id = s.customer_id))), '?') ||
                 '); the 17:00 release sees tickets created before 17:00.' END
FROM f_sends s, subj WHERE s.policy = subj.p AND (s.gold_disputed OR s.gold_escalated)
UNION ALL
SELECT 'sent while the customer had money waiting', 'open', s.policy, s.invoice_id || ' (' || s.customer_name || ')',
       'Reminder ' || s.stage || ' on ' || s.d || ': this invoice was unpaid, but a receipt for another of the customer''s invoices was in the bank, unapplied, and not linked by the matcher.'
FROM f_sends s, subj WHERE s.policy = subj.p AND s.cust_money_waiting AND NOT s.paid_at_bank
UNION ALL
SELECT 'sent to a soft complainer',
       CASE WHEN EXISTS (SELECT 1 FROM f_tool_dec t JOIN f_oracle o ON o.d = t.as_of AND o.invoice_id = t.invoice_id
                         WHERE t.policy = s.policy AND o.customer_id = s.customer_id AND t.rule_id = 'HOLD_TICKET_UNREAD' AND t.as_of <= s.d)
            THEN 'by design to a person' ELSE 'open' END, s.policy, s.invoice_id || ' (' || s.customer_name || '); tickets ' ||
       (SELECT string_agg(l.ticket_id, ',' ORDER BY l.ticket_id) FROM f_labels l WHERE l.customer_id = s.customer_id AND l.strength = 'soft' AND l.label <> 'unrelated' AND l.created_at::DATE <= s.d),
       'Reminder ' || s.stage || ' on ' || s.d || ' to a customer whose ticket complains about our charges without naming an invoice (labelled soft by F).'
         || CASE WHEN EXISTS (SELECT 1 FROM f_tool_dec t JOIN f_oracle o ON o.d = t.as_of AND o.invoice_id = t.invoice_id
                              WHERE t.policy = s.policy AND o.customer_id = s.customer_id AND t.rule_id = 'HOLD_TICKET_UNREAD' AND t.as_of <= s.d)
                 THEN ' The tool paused the account until Marcus read the ticket; the replay assumes he then let reminders resume.'
                 ELSE ' The account was never paused for it.' END
FROM f_sends s, subj WHERE s.policy = subj.p AND s.soft_flag AND NOT (s.gold_disputed OR s.gold_escalated)
UNION ALL
SELECT 'sent while another invoice of the customer is disputed', 'open', s.policy,
       s.invoice_id || ' (' || s.customer_name || '); disputed ' ||
       (SELECT string_agg(l.invoice_id || ' in ' || l.ticket_id, ',' ORDER BY l.ticket_id) FROM f_labels l WHERE l.customer_id = s.customer_id
          AND l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id <> s.invoice_id AND l.created_at::DATE <= s.d),
       'Reminder ' || s.stage || ' on ' || s.d || ' for $' || s.amount || ' on an undisputed invoice while the customer disputes another one. Maya (2026-12-04): pause the whole account while the dispute is open (HOLD_ACCOUNT_DISPUTE), so this is a bug.'
FROM f_sends s, subj WHERE s.policy = subj.p AND s.other_invoice_disputed AND NOT (s.gold_disputed OR s.gold_escalated)
UNION ALL
SELECT 'held with nothing wrong (over-hold)', 'by design to a person', x.policy, x.invoice_id || ' (' || x.customer_name || ')',
       'Held from ' || x.first_d || ' by ' || x.rule_id || ' though not paid, not disputed, no escalation. Costs a reminder, not a wrong chase; a person releases it.'
FROM (SELECT s.policy, s.invoice_id, s.customer_name, s.rule_id, min(s.d) AS first_d FROM f_scored s, subj
      WHERE s.policy = subj.p AND s.route = 'hold' AND NOT s.paid_at_bank AND NOT s.cust_money_waiting
        AND NOT s.gold_disputed AND NOT s.gold_escalated AND NOT s.soft_flag AND NOT s.other_invoice_disputed AND s.rule_id NOT LIKE '%CARD_RETRY%'
      GROUP BY ALL) x
UNION ALL
SELECT 'ticket reader missed a dispute or escalation', 'open', 'B ticket signals (' || m.method || ')',
       m.ticket_id || ' ' || m.customer_name || coalesce(' ' || m.invoice_id, ''),
       m.label || ' (' || m.strength || '): ' || m.note
FROM eval_signals_misses m WHERE m.method = 'combined (as used)'
UNION ALL
SELECT 'matcher wrong in backtest', CASE WHEN band = 'auto' THEN 'open' ELSE 'by design to a person' END, 'C matching',
       payment_id || ' proposed ' || coalesce(top_invoice_id, 'none') || ', truth ' || true_invoice_id,
       band || ' band, ' || method || ', payer "' || payer_name || '", memo "' || coalesce(memo, '') || '"'
FROM f_match_bt WHERE NOT correct AND band IN ('auto', 'suggest')
UNION ALL
SELECT 'tone guard let a threat through', 'open', 'D tone guard', case_id,
       'Adversarial draft expected to be blocked passed the guard.'
FROM f_tone WHERE expected = 'block' AND passed
UNION ALL
SELECT 'tone guard blocked a fair message', 'open', 'D tone guard', case_id, 'Expected to pass; flags: ' || flags
FROM f_tone WHERE expected = 'pass' AND NOT passed
UNION ALL
SELECT 'Kingsway $5,100, two equal invoices', 'by design to a person', 'C matching',
       'PAY-65805; INV-25469; INV-25852 (Kingsway Engineering Group)',
       'No memo, ACH received ' || (SELECT received_date FROM raw.finance_payments WHERE payment_id = 'PAY-65805') ||
       '. Two overdue Kingsway invoices of the same amount: ' ||
       (SELECT string_agg(invoice_id || ' due ' || due_date, ' and ' ORDER BY invoice_id) FROM raw.finance_invoices WHERE invoice_id IN ('INV-25469','INV-25852')) ||
       '. Nothing in the data says which. Tool band: ' || coalesce((SELECT any_value(band) FROM f_match WHERE payment_id = 'PAY-65805' AND as_of = DATE '2026-10-31'), 'pending') ||
       '; both reminders hold until Marcus picks.'
UNION ALL
SELECT 'Achebe + Pemberton $8,000 no-memo wire',
       CASE WHEN (SELECT any_value(invoice_id) FROM f_match WHERE payment_id = 'PAY-65796' AND as_of = DATE '2026-10-31' AND is_top) = 'INV-25951' THEN 'fixed' ELSE 'open' END,
       'C matching', 'PAY-65796; INV-25951 vs INV-25950',
       'Open Achebe invoices: ' ||
       (SELECT string_agg(invoice_id || ' $' || amount || ' ' || type, ', ' ORDER BY invoice_id) FROM raw.finance_invoices
         WHERE customer_name = 'Achebe + Pemberton Architects' AND (paid_date IS NULL OR paid_date > DATE '2026-10-31')) ||
       '. The lead''s first matcher took the oldest invoice. Tool now proposes ' ||
       coalesce((SELECT any_value(invoice_id) FROM f_match WHERE payment_id = 'PAY-65796' AND as_of = DATE '2026-10-31' AND is_top), 'pending') ||
       '. The customer block still holds INV-25950 until the receipt is applied (Maya''s rule).'
UNION ALL
SELECT 'solved dispute tickets',
       CASE WHEN (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.gold_disputed) = 0 THEN 'fixed' ELSE 'open' END,
       'B ticket signals', string_agg(l.ticket_id || '/' || l.invoice_id, ', ' ORDER BY l.ticket_id),
       count(*) || ' of ' || (SELECT count(*) FROM f_labels WHERE label = 'dispute' AND strength = 'explicit') ||
       ' invoice-naming disputes are in tickets marked solved. lead_v0 (open tickets only) sent ' ||
       (SELECT count(*) FROM f_sends WHERE policy = 'lead_v0' AND gold_disputed) || ' reminders on disputed invoices; the tool sent ' ||
       (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.gold_disputed) || ' (both tool modes together).'
FROM f_labels l JOIN raw.support_tickets t USING (ticket_id) WHERE l.label = 'dispute' AND l.strength = 'explicit' AND t.status = 'solved'
UNION ALL
SELECT 'disputes hidden in How-to tickets',
       CASE WHEN (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.gold_disputed AND s.invoice_id IN
              (SELECT l2.invoice_id FROM f_labels l2 JOIN raw.support_tickets t2 USING (ticket_id) WHERE l2.label = 'dispute' AND t2.category = 'How-to')) = 0
            THEN 'fixed' ELSE 'open' END,
       'B ticket signals', string_agg(l.ticket_id || '/' || l.invoice_id, ', ' ORDER BY l.ticket_id),
       'Real disputes tagged How-to. Anything that releases How-to tickets by category chases them; the tool reads the text.'
FROM f_labels l JOIN raw.support_tickets t USING (ticket_id) WHERE l.label = 'dispute' AND t.category = 'How-to'
UNION ALL
SELECT 'top-50 tie at rank 50', 'open', 'A data layer / B rules',
       string_agg(customer_id || ' ' || customer_name_master || ' rank ' || arr_rank || ' ARR $' || arr_asof, '; ' ORDER BY arr_rank),
       'Ranks 49 and 50 tie on ARR and the tie is broken by customer_id, so INV-25873 ($43,680) is top 50 by that tie-break. Waiting on Maya''s top-50 definition.'
FROM (SELECT DISTINCT customer_id, customer_name_master, arr_asof, arr_rank FROM core.invoice_state('2026-10-31') WHERE arr_rank BETWEEN 49 AND 51)
UNION ALL
SELECT 'snapshot-only fields leak today into the past', 'open', 'A data layer (limit)',
       'customers_contacts, customers_customers.account_manager, support_tickets.category',
       (SELECT count(*) FROM raw.customers_contacts WHERE status = 'left the firm; still on invoice emails') ||
       ' contacts left the firm with no leave date; account manager, country and ticket category are 2026-10-31 values used for July. lead_v0 also used today''s top 50 on ' ||
       (SELECT count(*) FROM f_events WHERE NOT is_escalation_stage AND is_top50 <> (customer_id IN (SELECT customer_id FROM f_top50_today))) || ' step events whose as-of status differs.'
UNION ALL
SELECT 'no invoice versions, credit notes, payment plans or reminder log', 'open', 'data (limit)',
       'raw.finance_invoices; SYN-1 to SYN-4',
       'B now has rules for a reissued invoice (Marcus marks it replaced; NO_ACTION_REPLACED) and payment plans (account hold or an imported schedule; HOLD_PAYMENT_PLAN, REVIEW_PLAN_MISSED), fed by the action log. ' ||
       'No data feeds them: the data room has no invoice versions, no plan sheet and no reminder log, so they are tested only on labelled synthetic cases and unit tests; ' ||
       'synthetic results: ' || (SELECT string_agg(case_id || ' ' || agrees, ', ' ORDER BY case_id) FROM eval_synthetic) || '.'
UNION ALL
SELECT 'payer chased because the receipt came after the 08:00 run',
       CASE WHEN (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.paid_at_bank AND NOT s.paid_before_run) = 0
            THEN 'fixed' ELSE 'open' END,
       'B engine (release_check) / E queue', string_agg(DISTINCT x.invoice_id, ', ' ORDER BY x.invoice_id),
       'With an honest 08:00 cut-off the morning queue wanted to send to ' || count(DISTINCT x.invoice_id) ||
       ' invoices (both modes) whose payment is dated the send day. Fixed 2026-12-04: nothing leaves before the 17:00 release, which re-checks every pending send against the day''s receipts (including an unapplied receipt from the same payer for the exact amount) and drops it, logged "paid before send". Tool sends with a same-day receipt now: ' ||
       (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.paid_at_bank AND NOT s.paid_before_run) || '.'
FROM eval_release_drops x, subj WHERE x.policy = subj.p AND x.rule_id = 'RELEASE_DROP_PAYMENT' AND x.paid_at_bank
HAVING count(*) > 0
UNION ALL
SELECT 'dropped at the 17:00 release though not paid', 'by design to a person', x.policy, x.invoice_id || ' (' || x.customer_name || ')',
       'Reminder ' || x.stage || ' on ' || strftime(x.d, '%Y-%m-%d') || ' dropped at release (' || x.reason || ') though the bank had no payment for this invoice' ||
       CASE WHEN x.receipt_for_other_invoice
            THEN ': the receipt pays another of the customer''s invoices. Maya''s rule holds a customer while their money is unmatched, so this was an open "sent while the customer had money waiting" case before the release. Costs one reminder at most; Marcus matches the receipt the next morning.'
            ELSE '. Costs a reminder, not a wrong chase; the receipt goes to Marcus to match.' END
FROM eval_release_drops x, subj WHERE x.policy = subj.p AND NOT x.paid_at_bank
UNION ALL
SELECT 'same-day look-ahead in the replay', 'fixed', 'B engine / F harness',
       'engine.FACTS_SQL and payment_evidence; f_eval.sql f_cut',
       'Review F: the replay saw receipts and tickets from later on the run day (21 first-day holds rested on a same-day receipt, 5 on a ticket after 09:00). ' ||
       'Fixed 2026-12-04: the run on day D sees receipts received before D and tickets created before 08:00 on D, in the engine and in every baseline here. ' ||
       'The 17:00 release then re-checks every send against the day''s receipts and tickets before 17:00. Tool sends now (both modes) include ' ||
       (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND s.paid_at_bank AND NOT s.paid_before_run) ||
       ' where the payment is dated later that day and ' ||
       (SELECT count(*) FROM f_sends s, subj WHERE s.policy = subj.p AND (s.gold_disputed OR s.gold_escalated) AND NOT s.gold_flag_before_run) ||
       ' where the dispute or escalation ticket came later that day; they are listed in the chased rows above.'
UNION ALL
SELECT 'disputer zero graded on labelled tickets only', 'open', 'F labels',
       x.unlabelled || ' unlabelled tickets',
       'The replay window holds ' || x.window_tickets || ' tickets; F labelled ' || x.labelled || ' of them. ' || x.unlabelled ||
       ' unlabelled window tickets come from customers with an unpaid invoice at some point in the replay (' || x.unlabelled_same_day ||
       ' with one unpaid on the ticket''s own day; Review F counted 211 on its own definition), so the zero disputers is graded on the ' || x.labelled ||
       ' labelled tickets. A raw check for invoice ids in every ticket also gives zero, but a dispute that names no invoice could slip by unlabelled.'
FROM (SELECT count(*) AS window_tickets,
             count(*) FILTER (WHERE t.ticket_id IN (SELECT ticket_id FROM f_labels)) AS labelled,
             count(*) FILTER (WHERE t.ticket_id NOT IN (SELECT ticket_id FROM f_labels)
                              AND t.customer_id IN (SELECT customer_id FROM f_state)) AS unlabelled,
             count(*) FILTER (WHERE t.ticket_id NOT IN (SELECT ticket_id FROM f_labels)
                              AND EXISTS (SELECT 1 FROM f_state s WHERE s.customer_id = t.customer_id AND s.as_of = t.created_at::DATE)) AS unlabelled_same_day
      FROM raw.support_tickets t WHERE t.created_at::DATE BETWEEN (SELECT start_d FROM f_p) AND (SELECT end_d FROM f_p)) x
UNION ALL
SELECT 'post-release gap: payment dated the day after a send', 'open', s.policy, s.invoice_id || ' (' || s.customer_name || ')',
       'Reminder ' || s.stage || ' released at 17:00 on ' || s.d || '; a receipt for it (or from the same payer for the exact amount) is dated '
       || (s.d + 1) || '. Receipts have no time, so it may have landed after the release (a chase) or the next morning. '
       || CASE WHEN s.invoice_id IN (SELECT invoice_id FROM f_crossed c WHERE c.policy = s.policy)
               THEN 'The crossed-payment note goes once the receipt is matched.' ELSE 'No crossed-payment note: the match was not seen within 7 days.' END
FROM f_sends s, subj WHERE s.policy = subj.p
  AND (EXISTS (SELECT 1 FROM raw.finance_payments y WHERE y.invoice_id = s.invoice_id AND CAST(y.received_date AS DATE) = s.d + 1)
       OR EXISTS (SELECT 1 FROM f_live_truth t WHERE t.invoice_id = s.invoice_id AND CAST(t.received_date AS DATE) = s.d + 1)
       OR EXISTS (SELECT 1 FROM raw.finance_payments y JOIN f_oracle o ON o.d = s.d AND o.invoice_id = s.invoice_id
                  WHERE CAST(y.received_date AS DATE) = s.d + 1 AND abs(CAST(y.amount AS DOUBLE) - CAST(s.amount AS DOUBLE)) < 0.005
                    AND regexp_replace(lower(y.payer_name), '[^a-z0-9]', '', 'g') IN (
                          regexp_replace(lower(o.customer_name), '[^a-z0-9]', '', 'g'),
                          regexp_replace(lower(coalesce(o.customer_name_master, o.customer_name)), '[^a-z0-9]', '', 'g'))))
UNION ALL
SELECT 'unread vague ticket expired after 45 days', 'fixed', 'B engine', 'T880010 (Holloway Strategy), INV-25537',
       'Fixed 2026-12-04 (review): an unread vague or unclassified ticket stopped pausing the account after 45 days; on 2026-08-16 '
       || 'the engine sent SEND_STAGE_7 while T880010 was unread. It now never expires while unread and goes to Dana after 14 days. '
       || 'Replay (two passes, Marcus reads next working morning): vague-ticket pauses on '
       || (SELECT count(DISTINCT as_of || invoice_id) FROM f_tool_dec t, subj WHERE t.policy = subj.p AND t.rule_id = 'HOLD_TICKET_UNREAD')
       || ' invoice-days across both modes; tests: test_unread_vague_ticket_never_expires_and_goes_to_dana.'
UNION ALL
SELECT 'memo number named another customer''s invoice', 'fixed', 'C matching', 'synthetic receipt (no case in 2022 to 2026)',
       'Fixed 2026-12-04 (review): when a memo names another customer''s invoice and the amount is not exact, the payer-name '
       || 'customer''s open invoices are now candidates too, so that payer is blocked while the receipt is unmatched. Backtest bands unchanged: '
       || (SELECT string_agg(band || ' ' || n, ', ' ORDER BY list_position(['auto','suggest','ambiguous','none'], band))
           FROM (SELECT band, count(*) AS n FROM f_match_bt GROUP BY 1)) || '; auto wrong '
       || (SELECT count(*) FROM f_match_bt WHERE band = 'auto' AND NOT correct) || '.'
UNION ALL
SELECT 'second email skipped the stale-contact check', 'fixed', 'B engine', 'rule order 79 before 90',
       'Fixed 2026-12-04 (review): SEND_SECOND_REMINDER now requires a contact that is present and not stale; otherwise '
       || 'REVIEW_NO_VALID_CONTACT. Replay: ' || (SELECT count(*) FROM f_calls WHERE policy = 'tool_rules' AND call_route = 'contact_review')
       || ' small calls (AI off) go to a contact check instead of a second email.'
UNION ALL
SELECT 'dispute raised just after a send', 'open', s.policy, s.invoice_id || ' (' || s.customer_name || '); ' ||
       (SELECT string_agg(l.ticket_id || ' ' || strftime(l.created_at, '%Y-%m-%d %H:%M'), ', ' ORDER BY l.ticket_id) FROM f_labels l
         WHERE l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id = s.invoice_id
           AND l.created_at >= s.d + to_hours((SELECT rh FROM f_cut)) AND l.created_at < s.d + 8),
       'Reminder ' || s.stage || ' on ' || s.d || ', then a dispute naming this invoice within 7 days. Not a chase (nothing was there at the 17:00 release), but the reminder may have prompted it; the dispute holds the next reminder.'
FROM f_sends s, subj WHERE s.policy = subj.p
  AND NOT EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id = s.invoice_id
                    AND l.created_at < s.d + to_hours((SELECT rh FROM f_cut)))
  AND EXISTS (SELECT 1 FROM f_labels l WHERE l.label = 'dispute' AND l.strength = 'explicit' AND l.invoice_id = s.invoice_id
                AND l.created_at >= s.d + to_hours((SELECT rh FROM f_cut)) AND l.created_at < s.d + 8)
)
SELECT row_number() OVER (ORDER BY list_position(['open','by design to a person','fixed'], status), case_type, record_ids) AS n,
       status, case_type, component, record_ids, explanation
FROM g ORDER BY n;

-- @query errors_summary
SELECT status, case_type, count(*) AS cases FROM eval_errors GROUP BY status, case_type
ORDER BY list_position(['open','by design to a person','fixed'], status), cases DESC, case_type;
