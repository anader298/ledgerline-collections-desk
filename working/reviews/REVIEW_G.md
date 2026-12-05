# REVIEW G: commit 682c67f (courtesy thank-you, backup user, graduation tracker)

Scope: correctness only. `tests/test_coo_followups.py`: 28 passed (80 s). The tests pass; the findings below are
gaps they do not cover. Line numbers are the working tree at 682c67f.

## Ranked findings

### 1. HIGH. The $25,000 cap is checked per invoice, but one email covers a whole customer group
- File: `collections/queue_data.py:629-630` (`AND s.amount <= ?`), grouping in `collections/drafting.py:190-195, 393, 441`.
- Drafts are built per (customer, template). One email lists every invoice in the group and shows the group total
  (`invoice_block(rows, g.total_amount, ...)`, drafting.py:264). Each invoice still gets its own draft row with the same
  body, and `run_auto_sends` compares `s.amount` (that one invoice) to the cap.
- Failing scenario: courtesy graduated, customer has INV-A $14,000 and INV-B $14,000, both due. Each is
  <= $25,000, so both are auto-queued and released at 17:00 with no click. The email says "total $28,000" and the
  tracker never sees a cap breach. Worse: INV-A $30,000 (waits for Marcus) plus INV-B $1,000 (auto-queued) sends the
  same $31,000 email, so the $30,000 reminder goes out without his click. Real data already has two-invoice groups
  (INV-25906 + INV-25907 day7, $16,320 + $2,500, same body).
- Side effect: each invoice is queued separately (`pending_sends` PK is as_of+invoice_id), so a group sends the
  identical email once per invoice. Duplicate reminders.
- Fix: in `run_auto_sends`, compare the group total, not the row amount. Use `sum(amount) OVER (PARTITION BY
  customer_id, template_id)` (or the draft's `group_invoice_ids`), and skip the whole group if the total is above the
  cap. Apply the same group total to the `u.amount > cap` test in `marcus_items` (queue_data.py:~847) so the click
  list matches. Also queue one send per group, not per invoice.

### 2. HIGH. Ineligible templates (day 21, day 45, second reminder) auto-send in desk-wide automatic mode
- File: `collections/queue_data.py:629` (`NOT ?` is true when `supervised` is off, so the template filter is skipped);
  toggle at `app.py:92-103`.
- Failing scenario: Dana turns off "Supervised mode" (one toggle, no evidence check). Next page load queues every
  tone-passed send of every template. A day 45 email that promises Dana's call, a day 21 email, and second
  reminders go out with no click. This contradicts "day 21, day 45, second reminders, calls never eligible"
  (graduation.py `NEVER`, config comment). The tracker UI says "never eligible. Always supervised." while the global
  switch ignores that.
- Fix: in global mode still restrict to `graduation_templates`, or at least exclude `NEVER` templates:
  `list_contains(?, s.template_id)` with `eligible` in both modes. If Dana really wants global mode to override, say
  so on the toggle and in the doc, and log it.

### 3. HIGH. Auto path skips the review flags that batch approval and the draft builder enforce
- File: `collections/queue_data.py:629-634` (only `s.tone_pass`), vs `batch_groups` at `queue_data.py:~752-758`
  (excludes `contact_is_stale`, `contact_is_fallback`) and drafting.py:~423-465 (`review_required`, `auto_send`,
  `review_reason`: disputed ticket, stale bank contact, inactive contact, "decision says human review").
- Failing scenario: INV-25834 (day 21, $41,568) already shows `review_required` = true, reason "invoice named in a
  support ticket", with `tone_pass` true. Same pattern for a courtesy or day7 invoice under $25,000: if its contact
  is stale or inactive, or the invoice is named in a ticket, a graduated template sends it anyway. A person had
  to click before.
- Fix: add `AND s.auto_send` (or `NOT review_required`) plus `NOT contact_is_stale AND NOT contact_is_fallback`
  to the `todo` query. `send_rows` does not carry those columns; join `drf.auto_send`, `drf.review_required`, `u.contact_is_*`.

### 4. MEDIUM. Turning a template off or reverting it does not cancel what is already queued
- File: `collections/queue_data.py:544-612` (`release` never re-reads graduation state or the cap),
  `stop_auto` at :706, `check_auto_reverts` at :713.
- Failing scenario: the page loads at 08:05 and queues 12 `auto_sent` courtesy reminders. At 10:00 Dana clicks "Back
  to supervised" (or an earlier day's queue was never released and a revert lands today). At 17:00 `release` sends
  all 12 anyway.
- Fix: in `release`, for `action = 'auto_sent'` rows re-check that the template is still in
  `graduation.auto_templates(as_of, actions())` (or supervised is off) and that the group total is under the cap;
  otherwise mark `dropped` with "template no longer on auto". Better, `stop_auto` and a revert also drop queued
  `auto_sent` rows for that template.

### 5. MEDIUM. Eligibility ignores the current week, so Dana can approve on the morning a problem is known
- File: `collections/graduation.py:183` (`s.week < p.this_week`), :191-199 (`until_week = this_week`).
- Failing scenario: 4 clean weeks done. On Wednesday Marcus skips a send, a payer is chased on Tuesday, or a draft
  fails the tone check. Edits, skips, chases and tone failures this week are all excluded, so `can_approve` stays
  true and the click is accepted (`approve_auto`, queue_data.py:690).
- Fix: in the tracker, also check the current partial week (from `this_week` through `d`) for edit, skip, chase and
  tone failure, and block `can_approve` if any exists. Weeks without sends also do not break the run
  (graduation.py:185 HAVING), so "4 clean weeks" can span months with gaps; require consecutive calendar weeks if
  that is the intent.

### 6. MEDIUM. Revert looks back to the whole day auto went on, so a manual send earlier that day can revert it
- File: `collections/graduation.py:304` (`w.d >= st.last_d`), `WRONG_SQL` `sent` takes every `SENT` action, clicks
  included.
- Failing scenario: Marcus clicks a courtesy send at 09:00 that later proves to be a chase; Dana approves auto at
  14:00 the same day. Next morning the template reverts for a send that happened before auto was on. The doc says
  "sent on or after the day auto went on", so day granularity matches the doc, but the cause is not an auto send.
  Opposite risk is zero (it only over-reverts). Decide the intent; to count only auto sends add
  `a.action = 'auto_sent'` or `a.ts >= auto_on ts`.

### 7. LOW. Backup's release-button actions lose `covering_for`; Ravi's name is only recorded as free text
- File: `app.py:279` `q.release(as_of, f"{user} (release button)")` then `queue_data.py:~610`
  `log_action(..., "dropped_at_release", user, ...)`. `backup_of("Ravi Quill (release button)")` is None, so
  `covering_for` is NULL on every drop logged from the button, while his clicks are recorded correctly.
- Also `app.py:831-837`: the Held screen's "Released by" box is free text (`who`), not the signed-in user, so a backup's release is logged under whatever is typed and `covering_for` follows that text. Prefill it with `user`.
- Fix: pass the plain user and a separate `via` note, or strip the "(release button)" suffix inside `backup_of`.

### 8. LOW. Dana-only checks are UI or substring checks, not identity checks
- `set_setting("supervised")` (queue_data.py:281) has no server-side guard; only the toggle's `disabled` (app.py:92)
  protects it. `approve_auto`, `stop_auto`, `approve_plan` use `acting_as(user).lower().startswith("dana")` (:692, :708,
  :994); app.py:92 and `sees_top50` (:355) use `"dana" in ...`. Inconsistent, and "Danaher Smith" or any typed name
  starting with "Dana" passes. Ravi through the normal switch cannot do a Dana-only action (his `acting_as` is
  "Marcus Bell", all four guarded paths refuse; checked), but anyone can type "Dana Ruiz" under "Someone else" or in `?user=`
  (honor system, as before).
- Fix: one helper `is_dana(user)` that compares `acting_as(user)` to `people.vp_finance` with `_same_person`, used
  everywhere, and call it inside `set_setting` for `supervised`.

### 9. LOW. A hardcoded user name is still written
- `collections/plans.py:193` `--user` defaults to `"Marcus Bell"`: a CLI import without `--user` is logged as
  `plans_imported` by Marcus, even when Ravi runs it. Fix: make `--user` required.
- Display-only fallbacks, not written as the actor: `collections/crossed.py:68` (`coalesce(a."user", 'Marcus')`),
  `queue_data.py:331, :373, :406-408` (config defaults).

### 10. LOW. The "over 90 days" label is hardcoded while the threshold is configurable
- `collections/plans.py:43` `APPROVAL_LABEL` and `collections/engine.py:400` literal "over 90 days". If
  `plan_vp_max_days` changes (config.yaml:65), the label is wrong. Fix: build the label from `$plan_vp_max` / `max_days`.

## Questions answered
- Send over $25,000 without Marcus's click: not for a single invoice, yes through a grouped email (finding 1).
- Ineligible template without a click: yes in desk-wide automatic mode (finding 2); not through a graduation click
  (`approve_auto` refuses non-eligible templates, but `run_auto_sends` does not re-check that an `auto_on` row is for an
  eligible template; add `graduation.config(cfg)[0]` to the filter as defence in depth).
- Ravi doing a Dana-only action through the app: no (finding 8 explains the weak spots).
- Auto-revert fires and persists: yes. `check_auto_reverts` runs before `run_auto_sends` (app.py:116-118), logs
  `auto_reverted` to `action_log`, state is read back from the log, so it persists and is not re-logged. It does not
  cancel already-queued sends (finding 4).
- Clean weeks and sends from the sent log: skips, edits, and tone failures break or block correctly; `auto_sent`
  rows are never counted clean; click is de-duplicated across queue and release rows. Gaps: findings 5 and 6, and a
  send dropped at the release still counts as clean (stated in the code comment, harmless).

## Fixed in
Commit "Review G fixes: one auto email per customer group, never-eligible templates, auto gates, cancel and recheck, current week, revert timing, signed-in users" (follows 682c67f). Tests in `tests/test_review_g.py`, each failing on 682c67f.
1. Fixed in that commit: `queue_data.auto_groups` judges one email per (customer, template) with the group total against the cap; any invoice needing a person keeps the whole email; one pending row and one .eml per group; `marcus_items` uses the same result.
2. Fixed in that commit: `graduation.eligible_templates` (config list minus NEVER) limits both modes; day 21, day 45, second reminders and calls never auto-send, even with an `auto_on` row in the log.
3. Fixed in that commit: auto path checks `auto_send`, `review_required`, tone, stale and fallback contact, top 50 and synthetic, and holds or escalations on the customer.
4. Fixed in that commit: `cancel_auto` on "Back to supervised", auto-revert and supervised back on; `release` rechecks template and cap for every `auto_sent` row and logs `auto_cancelled` with the reason.
5. Fixed in that commit: edits, skips, chases and tone failures this week block the click; two or more empty weeks in a row end the run (config `graduation_max_empty_weeks`, documented in `docs/rules.md`).
6. Fixed in that commit: revert compares the send's approval time with the `auto_on` time; an earlier manual click that day does not revert.
7. Fixed in that commit: release button passes the signed-in user (`via="release button"`), so `covering_for` is set; Held "Released by" is the signed-in user.
8. Fixed in that commit: one `is_dana` helper everywhere; `set_setting("supervised")` refuses anyone but Dana server-side.
9. Fixed in that commit: `plans.py --user` defaults to `COLLECTIONS_USER` or config `cli_user`, else the import is refused.
10. Fixed in that commit: `plans.approval_label()`, the engine hold reason and Dana's heading read `plan_vp_max_days`.
