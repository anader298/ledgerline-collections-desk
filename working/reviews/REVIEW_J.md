# Review J: commit 66015e6, Lead Desk (SAL-1) module and app tab

Adversarial review of `git diff 79561f8 66015e6` against part3/SAL1_SPEC.md and tool/reviews/REVIEW_SAL1.md,
4 Dec 2026. No code was edited. The SQL ran against dataroom.duckdb opened read-only. The reviewer's scripts are
in /tmp/revj/: indep.sql reproduces the numbers, probe.py and probe_nextday.py are the adversarial probes, and
fresh.py checks whether the replay parquet is stale.

**Verdict: FAIL** for taking the click off, and for any claim that the bar works. Supervised use is fine as a demo.
The numbers reproduce exactly and the identity checks are server-side. But the bar, which is the spec's only
backstop now that the eval admits the rules alone are weak, can be bypassed by three different paths: the
previous day's pending links, calls booked before Renata turns links back on, and a not-fit mark with no type.

## Test run

`../.venv/bin/python -I -m pytest -q leads tests` from tool/: **1 failed, 484 passed** (15 min). The failure is
`tests/test_queue_ui.py::test_first_run_batch_one_click_per_template` (`assert 6 == 7` on queued sends). It passes
alone, in its own file (11 passed) and in `leads tests/test_leads_tab.py tests/test_queue_ui.py` (75 passed), so it
depends on test order. The cause was not isolated, and nothing ties it to this commit, but the suite is not green
as run. Minor, but it needs an owner. See "Tests that pass trivially" below.

## Numbers reproduce (question 6)

Independent DuckDB SQL (/tmp/revj/indep.sql) with its own spec-only gate, customer-domain match and sweep macro:

| figure | EVAL_SAL1 / replay box | reviewer |
|---|---|---|
| today, all leads since Jan: median / p90 / never answered | 16.9 / 55.5 / 742 | 16.9 / 55.5 / 742 |
| Jan to Aug links / known bad / no-reason / high % | 559 / 0 / 85 / 15.2 | 559 / 0 / 85 / 15.2 |
| real leads / real linked | 527 / 474 | 527 / 474 |
| link set of the desk vs the reviewer's spec-only gate | identical | 0 differ either way |
| desk holds Jan to Aug | 183 | 183 |
| first response supervised (742 leads): median / p90 | 1.0 / 43.8 | 1.0 / 43.8 |
| links instant: median / p90 | 0.0 / 12.1 | 0.0 / 12.1 |
| today, same leads: median / p90 | 16.9 / 56.2 | 16.9 / 56.2 |
| backlog: event scans / partner referrals / total | 128 / 71 / 199 | 128 / 71 / 199 |

build/out/leads_replay.parquet matches a fresh classify under today's config (2,555 rows, 0 lane or reason
differences; fresh.py).

## Prior review (REVIEW_SAL1) blockers and majors: status

| item | claim | verified | status |
|---|---|---|---|
| B1 bar not wired, untyped not-fit never trips | wired, typed marks | Wired: `desk.run_day` calls `marks.state`. The trip is logged and Renata-only restore works. But an untyped not-fit still does not trip zero tolerance (probe P5), and three bypasses remain (B1 to B3 below) | **partly fixed** |
| M1 out-of-sample not clean | EVAL rewritten | EVAL section 1 and table 1e say so plainly | fixed |
| M2 "0 bad links" is the generator | EVAL rewritten | Headline and table 1d say so | fixed |
| M3 85 no-reason links, 0 to 15.2% | stated | Headline, 1f and the replay box show the range | fixed |
| M4 unmarked clock from booking | meeting_at | bar.py counts from meeting_at; the test covers a meeting a week out | fixed (see M3 below for the demo clock) |
| M5 one freemail contact captures every gmail lead | excluded | `custk.free_dom`; the test adds a gmail contact and checks that no lane changes | fixed |
| M6 price wording through form fields | full rendered reply checked | The check now runs on the rendered text, but a fixed word list misses many price phrases (M1 below) | **partly fixed** |
| M7 fixtures pass on easy versions | renamed, stated | The gap is honest in EVAL section 3 and in a test | fixed (as disclosure) |

---

## BLOCKER

### B1. A tripped bar does not pull links that are still waiting for Jules's click from an earlier day, and approval has no bar check (question 1; also the coordinator's 30 Oct item)
- `lead_tab.queue(day)` calls `desk.run_day`, which evaluates the bar at `day 23:59:59`, the end of the **lead's**
  day (desk.py 43). The app's queue for any earlier day therefore never sees a trip that happened later. It keeps
  showing those leads in the link lane with an enabled "Approve link" button.
- `lead_tab.approve` / `marks.approve_link` check only that the user is Jules. They check neither the bar nor the
  lead's lane. Each approval writes a "Status: ready to send" draft and books an AE call.
- Reproduced with consistent dates, not the wall clock (/tmp/revj/probe_nextday.py): a student mark at 31 Oct 09:00
  sets `bar_status('2026-10-31 09:30').links_on = False`. The 30 Oct queue still reports `links_on True`, with
  L114575 in the link lane. Jules approves it at 09:31, which writes "ready to send" and books a second call.
- **The coordinator's question: this is a real defect, not a replay-date artifact.** The replay dates only make it
  easier to see. In production, supervised mode means every link waits for Jules's next working hour, and 49.5% of
  inbound forms arrive out of hours (spec, s06). So the normal case is a lead from last evening or the weekend,
  waiting in yesterday's queue, when a morning mark trips the bar. The spec says a trip "puts links back behind
  Jules the same day". Unclicked links are not sent yet, so they must become holds. The test
  `test_desk_mark_after_the_lead_does_not_pull_a_link_already_sent` encodes instant-mode logic ("already sent")
  even though supervised mode is the default, and that is how the gap got in.
- Severity: **blocker**. It is the exact failure the bar exists to stop, through the default UI path.
- Fix: evaluate the bar at the time of the click (`now`), not at the lead's day end. Refuse `approve_link`
  server-side when `marks.state(now)` is off or the lead is not in the link lane.

### B2. After Renata turns links back on, calls booked before her "on" disappear from the bar for good, including a later student mark
- `marks.state` reads `calls_df(con, since=last_on)`, which filters on `booked_at >= since` (marks.py, `state` and
  `calls_df`). Meetings are booked days ahead, so every call booked before the reset but held or marked after it is
  invisible to the bar.
- Probe P4: a vendor mark trips the bar, and then a call booked 3 Nov 08:00 for a 5 Nov meeting is marked
  **not-fit/student** on 5 Nov 11:00, after Renata's "on" at 3 Nov 09:00. Three further calls booked before the "on"
  are never marked. Result: `links_on = True`. The tab shows at the same moment "not_fit 5, zero_tolerance 2,
  unmarked 3" next to **Links are ON**, because `bar_status` counts every call while the bar counts only those
  booked since the "on".
- This breaks decision 8 ("any single student ... booked") and the unmarked-counts-as-not-fit rule. Fix: reset the
  window by mark or deadline time, not booking time, and never exclude a zero-tolerance mark made after the reset.

### B3. A booked student marked "Not fit" with no type does not switch links off
- The one-click mark has an optional type ("Type (optional)" selectbox, app.py; marks.py `mark`). Zero tolerance
  fires only on a typed mark (bar.py `z` CTE). Probe P5: a single untyped not-fit gives `links_on True`.
- The AE only gets a muted "N not-fit mark(s) need a type" line. Spec decision 8 has no such exception, and B1 of
  REVIEW_SAL1 asked for a typed reason in the mark. Fix: require a type whenever the mark is not-fit (still one click
  with a type button per reason), or treat an untyped not-fit as zero tolerance until a type is given.

## MAJOR

### M1. The price check is a short word list; plenty of price wording passes through form fields (question 4)
Probe P7: `drafts.link_reply` accepts each of these company names. The text then goes into the reply as
"...walk you through it for <company>":
`Half Off Books`, `Ten Percent Partners`, `Low Fee Advisors`, `Rate Card LLC`, `USD 99 a month Ltd`,
`Save 30 Now Co`, `Bargain Ledger`, `Promo Code Inc`, `Free Setup Accounting`, `Twenty Off Annual Plans`,
`Rebate Group`, fullwidth `＄ 99 Seats`, `Pri<zero-width space>cing Partners`, and `Prіcing Partners` with a
Cyrillic i. Only `Cheapest Books` was blocked. `_clean` collapses whitespace but leaves zero-width and lookalike
characters alone. The first name goes through the same path. The spec says "no price talk in any reply", and the
safe fix is structural: drop the company from the body (it adds nothing), and normalise first names to letters,
spaces, hyphens and apostrophes. None of these strings are in today's data, so this is a future risk, not a replay
error.

### M2. The app-wide "Sending on" off switch does not stop Lead Desk approvals
The sidebar says: "The global off switch. Anyone can use it. Off stops every message, clicked or automatic."
`screen_leads` and `lead_tab.approve` never read `q.setting("sending_paused")`. With sending off, Jules's approval
still writes a "ready to send" draft and books a call. That makes a promise the app has already made to its users
false. Fix: check the switch in `lead_tab.approve`, or say in the tab that it does not apply.

### M3. In the demo, every approved link trips the bar whatever the AEs mark
`lead_tab.approve` books the meeting at the next weekday 10:00 after the **lead's** `created_at` (Oct 2026). The UI
stamps approvals and marks with the wall clock `pd.Timestamp.now()` (Dec 2026). Every demo call therefore passes
its 2-day unmarked deadline in October, before any mark exists. Probe P2: 4 links approved and all four marked
**fit** at once still give "LINKS OFF since 2026-10-30 10:00, more than 2 not-fit in the last 20 calls". Shown to
Renata, this makes the bar look broken or makes the AEs look negligent. Fix: drive `now` from the demo's as-of date
(or book the meeting from the approval time).

### M4. The Lead Desk config can take down every Collections tab (question 5)
app.py's sidebar runs `import lead_tab` and `lead_tab.people()` on every screen. `people()` calls
`rules.load_config()`, and `check_bar` raises `ValueError` for any month-one change it considers loosening,
including a different window. A TOML typo raises too. One bad edit to leads/config.toml, which Renata is invited to
edit, raises in the sidebar and stops Marcus's, Dana's and the AM screens. Fix: wrap the people lookup and fall back
to the names alone, or read the names without validating the bar.

## MINOR

1. **Undoing a zero-tolerance mark** (probe P3): the latest mark per call wins and `marks.mark` does not evaluate
   the bar. A student mark at 11:00 re-marked "fit" at 11:05 leaves `links_on True` if nothing called `state()` in
   between. In the UI the rerun after a mark calls `bar_status(now)`, which logs the trip, so this is reachable only
   off the UI path (the desk CLI). Evaluate the bar inside `mark`.
2. **Unmarked rule (question 3)** counts from the meeting time (bar.py `meeting_at + unmarked_days`) and an unmarked
   call counts as not-fit toward the 1 in 10 (`not_fit_unmarked`). Both are correct. It uses calendar days: three
   unmarked Friday 16:00 to 17:00 meetings trip the bar Sunday 17:00 (probe P6). Renata should confirm calendar or
   working days.
3. **Renata's daily unmarked list is never shown.** `bar_status` returns `unmarked` (the list), but the tab shows
   only a count. The spec says "Renata gets the list of unmarked calls daily".
4. **The bar panel and the bar disagree** after a reset: the panel uses all calls, the bar only those since the "on"
   (see B2). The panel's window also drops calls marked before their meeting (`meeting_at <= $at`), which the bar
   counts.
5. **Double approval** (probe P9): a second approval of the same lead (two sessions, or a double click before the
   rerun) logs a second `link_approvals` row, then raises an uncaught `sqlite3.IntegrityError` on the call insert.
   The UI catches only `PermissionError`. The queue join then duplicates the row.
6. **Server-side approval of a non-link lead** (probe P10): `lead_tab.approve` on a below-floor reject logs an
   approval and books call C-L114573. No UI path reaches it today, but the "server-side" checks cover identity only.
7. **Identity (question 2)**: the checks are server-side and correct. Only the call's AE marks (`marks.mark` against
   `calls.ae`), only Renata turns links on (`owner_on`), only Jules approves or rejects. As designed, "Someone else"
   plus a typed "renata kowalczyk" passes (`same_person` ignores case and spacing). Anyone who can edit config.toml
   can also change `bar.owner`, or set a past `launch_date` to lift the month-one guard. `marks.jules_reject`
   skips the name check when `cfg` is None (the desk CLI path).
8. **The Collections cache key now includes the leads replay.** app.py's `load()` stamp globs
   `build/out/*.parquet`, and `leads_replay.parquet` lives there. Rebuilding the leads replay forces a Collections
   rebuild. That costs time but changes no numbers. Widget keys (`lead_day`, `bar_note`, `ap_`, `rj_`, `mt_`, `mk_`)
   do not collide with the Collections keys. The `replay.py` name clash with renewals is handled
   (`leads_replay` via importlib; leads/ appended to sys.path, not prepended). The tab writes only
   `state/leads_marks.db` and `outbox/leads/`. Apart from M2 and M4, no shared state was found.
9. **The approved draft says "ready to send"** while the tab banner says nothing is sent. It is a local file, but the
   wording should match Collections' outbox wording.

## Tests that pass trivially or test the wrong thing (question 7)
- `test_desk_mark_after_the_lead_does_not_pull_a_link_already_sent` asserts B1's defect as correct behaviour under
  supervised mode, where nothing has been sent.
- `test_untyped_not_fit_counts_toward_one_in_ten_and_is_asked_for_a_type` asserts B3's gap as correct.
- `test_only_renata_turns_links_back_on_and_it_is_logged` and the tab test reset the bar with no calls booked
  before the "on", so B2 cannot show.
- `test_every_link_reply_has_no_price_and_no_dashes` checks the real data, which has no price words, with the same
  `drafts.BANNED` regex the code uses. It is circular and cannot fail.
- `test_price_words_in_form_fields_block_the_draft_and_hold_the_lead` uses 4 inputs, all built from words already
  on the list. It has no near misses (M1).
- `test_shadow_never_changes_a_lane` is still true by construction (now disclosed in EVAL).
- `test_replay_box_matches_eval_headline` compares against hard-coded numbers, not EVAL_SAL1.md. `ensure()` builds
  the parquet only if it is missing, so a stale parquet would still pass. It is fresh today (fresh.py).
- `test_app_lead_desk_tab_renders` only renders. No AppTest clicks Approve, Not fit or "Turn links back on", and
  none renders with the bar off, so the UI paths in B1, M2 and M3 are untested. Its "no draft written" check is true
  because the queue runs with `write=False`. `test_replay_box_matches_eval_headline` also creates the real
  `tool/state/leads_marks.db` through `ensure()`. It is empty today.
- `test_drafts_are_supervised_and_customers_get_no_sales_reply` still partly asserts a config value
  (`supervised` read from config).
