# Review K: disputes handoff, re-watch, and the REVIEW_J fixes (5959c0c to f3e6a6b)

Adversarial review of `git diff 5959c0c f3e6a6b`: 3e2539e (Disputes to fix, re-watch when the desk owner returns),
83b2770 (REVIEW_J fixes: bar bypasses B1 to B3, M1 to M4, Jules out, referring partner, go-live 14 Dec) and f3e6a6b
(app screens for disputes and re-watch). Checked against reviews/REVIEW_J.md, part3/SAL1_SPEC.md, MAYA_LOG.md (08:46
to 08:56, 11:09 to 11:14) and docs/monday_brief_detail.md, 4 Dec 2026.

No code was edited. Everything ran in a fresh clone at /tmp/revk/tool (with `../dataroom.duckdb` and `../.venv`
symlinked, `part2/` and `part3/` copied so the replays never write to the real case folder) and a second, bare clone
at /tmp/revk2/tool (no data room file, no venv next to it). The real `tool/state` was never touched. Probe scripts:
/tmp/revk/probes/ (`probe_leads.py`, `probe_disputes.py`, `probe_rewatch.py`, `indep_disputes.sql`,
`fresh_clone.sh`, `fresh_screens.py`, `ui_fix_as_jules.py`).

**Verdict: CONDITIONAL.** The REVIEW_J blockers are closed: I could not approve a link with the bar off, after a
re-enable, with an untyped not-fit, with Sending off or with Jules out, through either the tab or `marks.py`. The
dispute replay reproduces the part3 numbers exactly from my own SQL. But the dispute handoff does not do the one thing
Maya asked it to end with: **reminders do not restart on the corrected invoice** (on either path), and **anyone can
mark a dispute fixed**, including a sales user, a top 50 item they cannot see and an off-list promise Maya and Renata
said they decide. The re-watch has two holes (a later edit reverts a template long after the re-watch; desk-wide
automatic mode has no re-watch at all). Fix the seven majors before the dispute screen and the re-watch are called
done; the Lead Desk can go to Renata's session on 14 Dec as is.

## Test run

`<case>/.venv/bin/python -I -m pytest -q` from the clone: **1 failed, 543 passed,
1 skipped** (32 min; slower than the usual 14 because the probes ran alongside). The failure is
`tests/test_ai_toggle.py::test_app_replay_view_renders_and_the_switch_is_greyed` ("Thackeray Media" not on the AI
replay screen). It fails alone too (24 s), and the cause is the clone, not this diff: the screen reads
`build/out/eval_*.parquet` only if present (app.py:1100), the real tool has 54 of them, a fresh clone has 0, and
`run.sh` never builds them (MINOR 13). The REVIEW_J order-dependent failure (`test_first_run_batch_one_click_per_template`)
did not recur. All new tests (test_disputes, test_rewatch, test_leads_tab, leads/) passed.

## 1. REVIEW_J blockers: closed (probes, /tmp/revk/probes/probe_leads.py)

| item | probe | result |
|---|---|---|
| B1 stale link after a next-day trip | queue for 30 Oct read at 31 Oct 08:00, student mark 09:00, approve the stale dict at 09:31 | refused: "not in the link lane now (hold_for_jules)". Calling `marks.approve_link` directly with `lane="link"` (lying) is refused by the bar check |
| B2 call booked before Renata's "on", student marked after | REVIEW_J P4 replayed | links OFF from 5 Nov 11:00, reason zero tolerance; panel shows not_fit 4, zero 1, unmarked 3 next to OFF (they now agree) |
| B3 untyped not-fit | one not-fit, no type | links OFF; re-typing it "other" leaves links off until Renata (correct) |
| M2 Sending off | `approve(paused=True)` | refused, server-side |
| Jules out | `jules_out_until = 2026-12-28`, approve at 21 Dec through the tab and through `marks.approve_link` | both refused; allowed again on 28 Dec (her first day back) |
| cover AE | Nick Ferraro approves | refused: only Jules approves |
| M1 price words | company is no longer in the reply; first name is NFKC, Cf stripped, Latin letters only | closed structurally |
| M3 demo clock | meeting booked from the click time | closed |
| M4 bad config | the sidebar wraps `lead_tab.people()`; the tab shows its own error | closed |

New bypass attempts that did **not** work: approving while Jules is out with a stale dict; double approval; approval
from the cover AE; a re-mark after a trip. New ones that did work are in MAJOR 6 and MINOR 1 to 3.

## 2. Dispute numbers reproduce (/tmp/revk/probes/indep_disputes.sql, `duckdb -readonly dataroom.duckdb`)

My SQL reads only `finance.invoices`, `finance.payments` and `support.tickets` (unpaid on 31 Oct = no paid_date or
paid after it; a dispute = a ticket of the same customer whose subject or body contains the invoice id; unchanged =
no payment applied by 31 Oct).

| figure | MAYA_LOG / README | tool (`collections/disputes.py --as-of 2026-10-31`) | reviewer SQL |
|---|---|---|---|
| disputed, whole export | 14, $309,000 | 14, $309,000 | 14, $309,000 (all 14 overdue) |
| solved, invoice unchanged | 11, $233,760 | 11, $233,760 | 11, $233,760 |
| median days since ticket / to solve | 37 / within a day | 37 / 1 | 37 / 1 |
| 08:00 run on 31 Oct | 13 / 10 | 13 $267,432 / 10 $192,192 | 13 $267,432 / 10 $192,192 |
| the one the 08:00 run misses | INV-25834 | INV-25834, T881039 opened 31 Oct 09:04, solved 2 Nov, arrives Tue 3 Nov | same |
| Ana's share | 11 of 14 | n/a | 11 of 14 assigned to Ana Duarte |

On 3 Nov the tool shows all 11. The clock is `dispute_clock_days: 14`, day 1 = the first working morning after the
first solve, calendar days after that: that matches "the next morning with a 14-day clock" (Maya 08:47). Escalating to
Dana past day 14 is a builder addition (Maya only sent top 50 to Dana); see MAJOR 3.

Pausing works: 12 of the 13 disputed invoices the engine sees on 31 Oct are `HOLD_DISPUTE`; INV-25718 is
`ESCALATE_LEGAL_CHARGEBACK_CANCEL` (stronger). Restarting does not (MAJOR 1).

## 3. Re-watch (probe_rewatch.py)

- Sign-off: only Dana. Priya, Marcus, Ravi and Renata are refused server-side (`is_dana`); "dana" alone passes (the
  same first-name rule as every other Dana check). Sign-off before the window ends is refused.
- Auto-send stays off until sign-off in supervised mode: `courtesy` is on the click on the return day, day 5 and the
  Monday after (waiting for Dana), and `auto_allowed` excludes it each day; the 17:00 release re-checks
  `auto_allowed`, so a queued auto send is dropped too.
- An edit during the re-watch keeps the template on the click and the next morning logs `auto_reverted` (fresh count).
  But the edit test is not limited to the re-watch (MAJOR 4), and desk-wide automatic mode has no re-watch (MAJOR 5).
- A return on 21 Dec starts counting on 4 Jan (holiday weeks do not count) and stays on the click through the holidays:
  correct per Maya 08:52.
- The shipped config has no return date (commented out), so nothing is on re-watch today. Correct, and said in README.

## 4. Jules out, partner field, holiday cover (Maya 11:09 to 11:11)

- Acknowledgement names her real return date ("someone from our team will reply on Monday 28 December 2026"). Config
  refuses `jules_out = true` without a date and a cover AE who is not an AE.
- The cover AE's list has no booking link or click (checked the file text), and the cover AE cannot approve.
- Referring partner: Jules only, never blank or "not recorded", partner referrals only; a held referral cannot be
  rejected without it; pipeline by partner is a DuckDB query with "not recorded" last.
- Go-live 14 Dec is in config (`mode.go_live`, `bar.launch_date`), the tab header, README, brief and one-pager.
- Gaps: MAJOR 7 and MINOR 5 to 8.

## 5. Fresh clone

`/tmp/revk/probes/fresh_clone.sh`: a bare clone with `DATA_ROOM=... PYTHON=... PORT=8599 sh run.sh` builds
`build/collections.duckdb` (18 checks pass, R19 warn), the renewals and leads parquets, and serves HTTP 200 in 15 s.
AppTest in that clone renders Disputes (Dana: 10 items; Marcus: 7, top 50 as a count), Lead Desk and Marcus's screen
with no exception, using the `build/` fallback for the leads data. The diff adds **no** `/Users/...` path. Pre-existing
ones remain: `run.sh`, `Makefile` and `collections/build.py` default `DATA_ROOM` to `<case>/...`
(documented in README; works when `DATA_ROOM` is set), and `tests/tone_cases.py:23` and `eval/run_eval.py:46`
hard-code the data room's templates folder and ignore `DATA_ROOM` (MINOR 11). The pip install step was not exercised
(PYTHON was given).

---

## BLOCKER

None. REVIEW_J's B1 to B3 are closed.

## MAJOR

### M1. Reminders never restart on the corrected invoice, by either path (Maya 08:47, "reminders restart on the corrected invoice")
- `dispute_fixed` is read only by `disputes.py`. The engine never reads it (`grep dispute_fixed collections/engine.py`:
  nothing). Probe D2: after "credit note issued" on INV-25787, INV-25765, INV-25662, INV-25757 each stays
  `HOLD_DISPUTE` the same morning. "Invoice stands, customer told" is the same: the invoice the customer now owes is
  never reminded.
- A reissue moves the dispute hold onto the new invoice (engine.py `s` CTE: "a dispute naming a replaced invoice moves to
  its replacement"). Probe D3: INV-25539 replaced by INV-25927 gives `NO_ACTION_REPLACED` on the old one and
  **`HOLD_DISPUTE` on the corrected one**. `tests/test_plans_reissue_calls.py::test_replaced_invoice_stops_and_its_dispute_moves`
  asserts exactly this.
- So the screen's policy line ("Reminders stay paused on a disputed invoice and restart on the corrected one") and the
  Fixed button's help ("mark the old invoice replaced by so reminders restart on the new one") are false. Only a
  separate `hold_released` (the AM screen's "corrected or accepted? Yes") restarts them, and nothing on the dispute
  screen says so. It fails safe (no wrong chase), but the board's measure is cash from these disputes (Maya 08:56), and
  a corrected $60,576 invoice that is never reminded is the slow money the handoff was meant to stop.
- No test covers the restart.
- Fix: `fix_dispute` also logs `hold_released` for the invoice (and the replacement on a reissue), or the engine treats
  `dispute_fixed` as a release dated at the fix; add a test that the corrected invoice gets a stage decision.

### M2. Anyone can mark a dispute fixed, including items they cannot see and off-list promises
- `queue_data.fix_dispute` checks only the fix kind and that the item is "to fix". No user check. The Fixed button is
  enabled for every user. Probe D1 (server): Nick Ferraro, Jules Tan, "Someone" and Ana Duarte each closed one, three of
  them top 50. UI probe (`ui_fix_as_jules.py`, throwaway clone): signed in as Jules Tan and as Nick Ferraro, the Disputes
  screen showed 7 and 6 enabled Fixed buttons, and the click logged `dispute_fixed` under their names.
- README says the screen is for "the desk owner, Dana". Marcus and Ravi see top 50 items only as a count, but the server
  lets them close one by id.
- Off-list promises: Maya 08:48 "flag them to both of us rather than issuing an automatic credit". Any user can log
  "credit note issued" on INV-25765 (a 50%-off promise, top 50) and it leaves the queue and Dana's view. Nothing records
  that Maya and Renata decided.
- Fix: server-side, only the desk owner on that day (or Marcus/Ravi as the AR desk), and Dana; top 50 only by those who
  can see top 50; an off-list item needs a logged decision by `people.coo` or `people.head_of_sales` first. Same pattern
  as `require_vp_finance`.

### M3. On go-live every backlog dispute is already "past day 14, with Dana"
- The clock runs from the historical first solve. Probe D5 (whole export, as of Mon 7 Dec): all 11 are "to fix" on
  clock days 35 to 106, all `past_clock`, all to Dana. On 31 Oct all 10 are past day 14 (README says so).
- Maya 08:48 to 08:51: Priya clears the 14 before March as her job done the new way, and "Dana's time should stay on the
  top-50 calls". Sending the whole backlog to Dana on day one contradicts both, and the past-day-14 rule is a builder
  addition (Maya's 14-day clock has no stated escalation).
- Fix: for items solved before go-live, start day 1 at go-live (or flag them "backlog, Priya before March" and keep them
  off Dana's list unless top 50); write the escalation down as a proposal for Dana.

### M4. A re-watch "edit" is any edit after the return, so a template is reverted weeks after its re-watch ended
- `rewatch.windows` counts edits from the return day to today, with no end. Probe R1: return 7 Jun, unchanged send 8 Jun,
  Dana signs off 14 Jun (state "done"). An `edited_and_approved` courtesy send on 20 Jul (a send over the $25,000 cap
  always waits for a click, so this happens) flips the state to "edited"; `reverts_due` returns `courtesy`, the next
  morning logs `auto_reverted` "edited during Priya's re-watch", and the banner comes back. The template loses its
  4-week and 30-send count for an edit outside the re-watch.
- Fix: count edits only up to the window's end (`ends`) or the sign-off.

### M5. Desk-wide automatic mode has no re-watch
- `windows` takes the graduated templates from per-template `auto_on` rows. With Dana's desk-wide switch off
  (`supervised = False`), `auto_allowed` returns every eligible template and no per-template `auto_on` exists. Probe R5:
  on the return day `rewatch_on_click` is empty and `auto_allowed(supervised=False)` is `['courtesy', 'day7',
  'failed_card']`. Priya returns to a desk sending everything on its own, which is what Maya 08:53 says must not happen.
- Fix: in desk-wide automatic mode, treat every eligible template as graduated for the re-watch.

### M6. AE marks before the meeting count as decided and toward "proven"
- `marks.mark` accepts a mark at any time after booking; the tab lists a call with Fit and Not fit buttons as soon as it
  is booked. Probe K7: 20 calls booked on 14 Dec 09:00 for a 21 Dec meeting, all marked fit at 09:01: `proven` is
  `{'proven': True, 'marked': 20}` at 09:05 on launch day, and with `mode.supervised = false` the desk runs unsupervised,
  a week before any meeting happened. The same early fit marks also dilute the 1-in-10 window.
- Maya 11:10 to 11:12: the proof is the AEs' own judgement of 20 calls; a mark before the call is not one.
- Fix: refuse a mark before `meeting_at` (server-side) and count only marks at or after the meeting.

### M7. While Jules is out, existing customers get the sales acknowledgement
- `desk.run_day` writes an ack for every inbound form in `link`, `hold_for_jules` and `route_to_account_manager`.
  Probe K4: all 4 account-manager leads on 30 Oct got "someone from our team will reply on Monday 28 December 2026".
- Decision 5: existing customers never get a sales reply; they go to their account manager or support, who will not wait
  for Jules's return. The promised date is wrong for them.
- Fix: acknowledge only `link` and `hold_for_jules`; the AM lane keeps its handoff note.

## MINOR

1. **Renata's "on" while links are already on resets the window** (K5). `owner_on` does not check that links are off.
   With 2 not-fit of 20, an "on" at 12:05 makes the next not-fit the first of a new window: links stay on where they
   would have tripped. That is loosening in month one. The tab only shows the button when links are off, so the UI path
   is safe; refuse it server-side.
2. **The server-side "on" does not evaluate the bar first** (K6). Three unmarked Friday calls pass their deadline on
   Sunday; nobody loads the page; `owner_on` at Monday 09:00 puts the deadlines before `since`, and `state` says
   links ON. The tab calls `bar_status` before the button, so the UI path is safe. Call `state(at)` inside `owner_on`.
3. **`marks.approve_link` trusts the caller's `lane`.** `lead_tab.approve` recomputes it, and the bar check still
   catches K1, but a direct call with `lane="link"` on a held or rejected lead passes the lane check.
4. **Instant mode ignores the Sending switch.** `desk.run_day` writes "approved" link drafts and the Jules-out acks with
   no `sending_paused` check (K8). Only reachable after `proven` and `supervised = false`.
5. **The cover list is keyed by the lead's day, not the run day** (`cover_ae(cfg, day)`): weekend leads worked on Monday
   go to the previous week's cover AE or to `cover_UNASSIGNED.md`. And only the `desk.py` CLI writes the list; the app
   never does and nothing schedules it, so "a daily list" depends on someone running the CLI each day.
6. **The return date is not checked for a working day.** `jules_out_until = 2026-12-26` gives "reply on Saturday 26
   December 2026".
7. **Referring partner** accepts "-" as a name, and "required" is enforced only before a rejection; nothing asks for it
   when the referral arrives or is worked.
8. **Partner pipeline and backlog-by-partner** are all "not recorded" today (no data); fine and said on screen.
9. **Re-watch counts anyone's sends and edits as hers** (R2: Marcus's edit during her watch counts). Maya's rule is
   about what she has seen and edited. Probably acceptable; say so in the banner.
10. **"Invoice stands, customer told"** is a fix kind Maya never named (she named a fix, credit or reissue). It needs
    the same decision record as M2 when the ticket is a promise.
11. **Absolute paths (pre-existing):** `tests/tone_cases.py:23` and `eval/run_eval.py:46` hard-code
    `<case>/ledgerline-data-room/docs/templates` and ignore `DATA_ROOM`; the run.sh,
    Makefile and build.py defaults point to the same folder (documented).
12. **Tests that test the wrong thing or nothing:** no test checks that reminders restart after a fix (M1), and
    `test_replaced_invoice_stops_and_its_dispute_moves` asserts the opposite of the dispute policy line; no test for who
    may call `fix_dispute` (M2); no test that a mark before the meeting is refused (M6); the Jules-out tests do not
    check which lanes get an acknowledgement (M7).

13. **A fresh clone fails one test and shows an empty AI replay panel.** `run.sh` does not build
    `build/out/eval_*.parquet` (`eval/run_eval.py`), so the AI replay screen silently drops the Thackeray Media case and
    `test_app_replay_view_renders_and_the_switch_is_greyed` fails. Build them in `run.sh`, or say on the screen that
    they are missing (pre-existing).

## What to fix first

M1 and M2 together (one change in `fix_dispute` plus a permission check), then M3 before Priya's first morning, then
M4 to M6. M7 is a one-line lane filter.
