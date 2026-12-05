# REVIEW H: diff 682c67f..3877752 (review G fixes, one queued email per customer group)

Scope: correctness only, Monday's supervised path (Marcus clicks every send, release at 17:00). Line numbers are the
working tree at 3877752. `tests/test_group_send.py tests/test_review_g.py tests/test_coo_followups.py`: 76 passed
(278 s). The findings below are gaps the tests do not cover; each marked "run" was reproduced with a scratch action
log and outbox (scripts in /tmp/rh, nothing under tool/state or tool/outbox touched).

Summary: one HIGH (an edit is silently overwritten), two MEDIUM, three LOW. Nothing found that sends over $25,000,
a day 21, day 45 or second reminder, or anything while the off switch is on, without a click in supervised mode.

## Ranked findings

### 1. HIGH. A plain Send on a sibling silently overwrites Marcus's edited text (no warning, no log note)
- File: `collections/queue_data.py:679-682` and `:699-712` (`replaced_edit` is set only in the template-rebuild
  branch, line 700; the UPDATE at :706-710 always writes the new subject and body).
- Failing scenario (run), C1504 on 31 Oct, INV-25906 $16,320 + INV-25907 $2,500, one morning draft naming both:
  1. Marcus edits the draft for INV-25906: removes INV-25907's line and the Total line, adds "PS: please call me about
     this one.", presses Send. Accepted (`text_source = 'edit'`, names exactly INV-25906).
  2. He presses Send on INV-25907 (plain). The click carries the unchanged morning draft, which names both invoices,
     so `named == set(ids)` is true (:679) and the code takes the `text_source = "draft"` branch. `replaced_edit`
     stays False, so `app.py:239` shows no warning. The UPDATE replaces the edited body with the morning draft.
  3. Result: the queued row has `text_source = 'draft'`, no "PS: please call", `queue_data.release` sends the plain draft.
     The action log still says `edited_and_approved` for INV-25906 at the release.
- Why it matters: this is the exact case the new code claims to warn about ("a plain approval joining an edited email
  rebuilds the text and says so"). It does only when the sibling's click happens to need a rebuild; for a two-invoice
  group, where the morning draft names both, it never warns.
- Fix: when joining a queued row whose `text_source == 'edit'` and the incoming approval is not an edit, never take the
  incoming text. Either (a) keep the queued edited text if it already names exactly the new invoice set (it cannot,
  so) or (b) always rebuild from the template and set `replaced_edit = True`, or (c) refuse with "this email was
  edited; edit it again to include INV-xxxx". Set `replaced_edit = bool(ex) and ex.text_source == 'edit'` after
  the branch, not inside it. Write the replacement into the log note in all cases.

### 2. MEDIUM. At 17:00, a dropped sibling silently replaces an edited email with the template
- File: `collections/queue_data.py:820-850` (rewrite for `ok` members, `text_source = 'template'`, no edit check).
- Failing scenario (run): INV-25907 queued plain, INV-25906 queued as `edited_and_approved` with "PS custom note"
  (edit naming both, so accepted). At release INV-25907 is paid. The release drops it, rewrites the email for INV-25906
  from the template: the .eml has no "PS custom note". The log for INV-25906 says `edited_and_approved ... released
  17:00 without INV-25907`, which reads as if the edit went out. No screen shows it (Marcus has left by 17:00).
- Fix: if the row's `text_source == 'edit'` and any member is dropped, do not rewrite and send. Cancel the email
  (`auto_cancelled`-style, reopening the remaining invoices on Marcus's list with the reason "your edit named
  INV-25907, which was paid; edit again") or at minimum log "edited text replaced by the template" on each remaining
  invoice. Cancelling is safer: the edit may have been a correction.

### 3. MEDIUM. A second email to the same customer and template on the same day after the release has run
- File: `collections/queue_data.py:667-673` (the join only looks at `status = 'queued'` rows); the "Run the 17:00
  release now" button (`app.py:292`) or any approval after 17:00.
- Failing scenario (run): Marcus clicks INV-25906 only (INV-25907 stays on his list, correct). `release(AS_OF)` sends
  the INV-25906 email. INV-25907 is still a Send line; he clicks it: a new row, a second .eml (`INV-25907.eml`) to the
  same contact with the same template and date. The one-email-per-group rule holds only inside one release.
- Fix: in `queue_click`, also look at today's `sent` rows for the same (customer, template). If one exists, refuse
  with "INV-25906 already went to this customer today in this template; this goes out tomorrow", or let the invoice wait
  until the next morning's draft (which will name only what is still unpaid). Same check for the auto path.

### 4. MEDIUM (pre-existing, but it now sits next to the grouping). An approval after the release has run is cleared and never sent
- File: `collections/queue_data.py:733-747` (`release` reads only `pending_sends(as_of, "queued")`),
  `cleared` (:508, `as_of <= today`), `collections/release.py:26`.
- Scenario (code read, not run): the cron release runs at 17:00 for today's date. A click at 17:20 queues a row
  for today and logs `queued_for_release`, which clears the item for good. The next release run is for tomorrow's
  date, so the row stays `queued` forever, and the invoice is not on Marcus's list tomorrow either (cleared). The
  UI still shows it under "Queued for 17:00 release".
- Fix: `release` should take every `queued` row with `as_of <= today`, or `queue_*` should refuse once the release
  hour has passed ("the release has run, this goes at tomorrow's release") and not log `queued_for_release`.

### 5. LOW. An edit is dropped silently when the invoice is already in a queued email
- File: `collections/queue_data.py:667-670` returns `already_queued`; `app.py:231-242` ignores it.
- Scenario: Marcus (or Ravi in a stale tab) approves INV-25906 plain; a second person opens an older page and edits
  and sends it. The edit returns `already_queued`, nothing changes, no message. Fix: in `try_send`, if
  `already_queued` and the action was an edit, show "already queued; your edit was not used".

### 6. LOW. An edited group text can keep a stale Total or invoice count
- File: `collections/queue_data.py:679` checks only which invoice ids the text names, not the amounts.
- Scenario: Marcus removes INV-25907's line from the two-invoice draft but leaves "Total: $18,820.00". It names exactly
  INV-25906, is accepted, and goes out claiming $18,820 total on a $16,320 invoice. Fix: for an edit, also require
  that the group total of the approved invoices appears if the text shows a total, or show the "Total" line
  warning in the UI.

### 7. LOW. The queue table and the .eml header show only the first approver
- File: `app.py:290` ("Approved by": `waiting.user`) and `write_eml(... r.action)` (:790).
- With Marcus and Ravi both approving in one group, the screen and `X-Collections-Desk` show the first person's name
  and action. The action log is correct per invoice (checked: `members` gives each invoice its own action and user).
  Fix: show the distinct names from `members`.

## Questions answered

- Two emails for one group the same day: not within one release (clicks, batch, Held-release Send, auto after click,
  click after auto all join or no-op, checked). Yes after the release has run (finding 3).
- A skipped, held, disputed, paid or top-50 invoice riding along in a sibling's email: no for the click path. The text
  names exactly the approved invoices (`group_text` rebuild, 31 Oct and 15 Oct: every Send line rebuilds alone with a
  passing tone check; no draft names a non-click sibling; no customer mixes top-50 and non-top-50 invoices).
  Paid or newly held at 17:00: dropped and logged, the rest rebuilt for the survivors with correct amounts and
  invoice list (run, .eml checked). Exception: the rewrite discards an edit (finding 2).
- Edited email lost or stale without a warning: yes (findings 1, 2, 5, 6).
- Off switch: yes still stops everything. `queue_send` checks `sending_paused` before dispatch to `queue_click`,
  `run_auto_sends` returns 0, `release` returns waiting, `write_eml` raises.
- Over $25,000, day 21, day 45, second reminder without a click: not in supervised mode. No template is graduated
  Monday, and `auto_allowed` intersects graduation with `eligible_templates` (NEVER removed) in both modes. A click is a
  person's approval, so the cap does not apply to it, as designed. In desk-wide automatic mode crossed-payment thank-you
  notes still go without a click and without the cap (`run_auto_sends`, last block); not a reminder, noted only.
- Sent log per invoice: yes. `sent_log` reads one action per invoice; one .eml per group is named after the lead
  invoice (or the first survivor).
- Action log names the real user: yes. Each member keeps its own action and approver at the release, a backup's
  `covering_for` is set (release button passes the signed-in user), `dropped_at_release` names the release actor. The
  one wrong label: after finding 1 or 2 the log says `edited_and_approved` for text that was not the edit.

## Fixed in
Commit "Review H fixes: edited group emails never overwritten or rewritten, late approvals go to the next working day, stale Total refused, every approver shown" (follows 3877752). Tests in `tests/test_review_h.py`, on INV-25906 / INV-25907 (C1504, 31 Oct), each failing on 3877752.
1. Fixed in that commit (option c, refuse): `queue_click` refuses a plain approval whose group's queued email holds an edit (`text_source = 'edit'`): "the email queued for INV-25906 holds your edited text, so INV-25907 was not added to it; to add INV-25907, press Edit on INV-25907 and write the email for INV-25906, INV-25907, or leave INV-25907 for the next working day (it stays on your list)". Nothing is logged, the edit stays, the sibling stays open. A plain approval can no longer replace an edit by any path, so `replaced_edit` is always False. `batch_send` queues the rest of the group and names each refusal.
2. Fixed in that commit: at the release, an edited email with a paid or held invoice is neither rewritten nor sent. The paid or held one is logged `dropped_at_release`; each remaining one is logged `auto_cancelled` ("your edited email also named INV-25907, paid or held since you edited it (...); the edited text was not sent and not rewritten; please re-check"), so it is back on Marcus's list that day and the next working day. Un-edited emails keep the rewrite.
3. Fixed in that commit: `queue_click` looks at today's sent emails for the same customer and template; if one went, the approval is queued for the next working day's release (`release_on`), its text built for that day ("9 days past due" on Mon 2 Nov), with the reason on screen (flash) and in the `queued_for_release` note.
4. Fixed in that commit: `release` records each run (table `releases`, not while sending is paused); after it, any approval (click, batch, crossed note, auto) is queued for the next working day's release, never for one that will not run. `pending_sends(day)` returns that day's release (rows queued earlier for it too), `later_sends` the waiting ones; the queue table shows them with "queued for 17:00 release on Mon 2 Nov".
5. Fixed in that commit: an edit of an invoice already in a queued email raises "your edit was not used: INV-25906 is already in the email queued for the 17:00 release (...), approved by ...; nothing changed", shown on screen.
6. Fixed in that commit: an edited text that shows a Total must show the total of the invoices it covers, else it is refused ("shows a total of $18,820.00, but INV-25906 comes to $16,320.00; correct or remove the Total line").
7. Fixed in that commit: the queue table's "Approved by" lists every approver ("Ravi Quill and Marcus Bell"); the .eml has `X-Collections-Approved-By` with each invoice, its approval kind and approver.
