# Review I: commit 82409b7 (AI reader switch, Renewals pilot tab, holiday weeks, config signer)

Adversarial review of `git diff 8438709 82409b7` (34 files). No code was edited. Probes were run read-only:
`/tmp/revI/ai_probe.py` (AI overlay vs rules), `/tmp/revI/auto_probe.py` (config-default reader vs rules),
`/tmp/revI/renew.sql` (independent recompute of the renewals signal on `dataroom.duckdb`, opened `-readonly`).

**Verdict: FAIL.** The Holds-live overlay is add-only, but a second AI route that was already in the code is still
live. It ignores `ai_legal_cleared` and Dana's switch, and it turns rules pauses into sends. Several headline claims
(Dana-only, one-click release by Marcus, reply-to inbox, 365-day deletion) are not what the code does.

Suite: see the end of this file.

---

## BLOCKER

### B1. The old AI route bypasses Legal and the switch, and can turn a hold into a send
- `config.yaml:24` `ticket_reader: auto`. `ticket_signals.pick_reader` (`ticket_signals.py:258-266`) picks the
  **saved Claude labels** (CachedReader) by default. It picks a **live** ClaudeReader when `ANTHROPIC_API_KEY` and
  `LLM_PROVIDER_DPA_CONFIRMED=1` are set. Neither check looks at `ai_legal_cleared`, and `ticket_signals()` lets the
  LLM label win over the rules label (`src = "llm"` branch, `:307-309`).
- This path is reached by every `engine.decide` / `release_check` call that passes neither `signals` nor
  `ticket_mode`:
  - `engine.main` (`engine.py:907`, which writes `decisions.parquet`)
  - `engine.decisions_for` (`:894`)
  - `queue_data.load` and `queue_data.release` whenever `COLLECTIONS_AI != off` (`queue_data.py:205-208`,
    `:1194-1196`). `run.sh:9-12` documents that env switch.
- Evidence (`auto_probe.py`, Legal false, switch Off, empty action log). Config-default decisions compared with
  rules-only decisions:
  - 2026-10-31: `HOLD_TICKET_UNREAD` becomes `SEND_STAGE_7` (1) and `SEND_FAILED_CARD` (2); 5 more become no_action.
  - 2026-09-15: 2 become sends and 6 become no_action.
  - 3 to 6 holds are lost on each of 7 sampled mornings.
- So the AI can do more than add a hold, through a supported code path. That contradicts these claims:
  - `config.yaml` ("no live model call is made even with an API key set")
  - `ai_reader.py:26` ("AI never releases, sends or removes anything")
  - `rules.md` ("nobody can change it")
- Fix: route every reader choice through `ai_reader.mode()`. Make `rules` the hard default, and refuse `auto` or
  live unless `ai_legal_cleared` is true and Dana's mode is not off.

## MAJOR

### M1. "Dana-only" is a self-asserted name, not a server-side identity
- `app.py:80-86`: "Signed in as" is a dropdown that lists Dana, and `?user=` presets it. The README itself documents
  `?user=Dana%20Ruiz&screen=renewals`.
- `is_dana` (`queue_data.py:377-381`) only compares that string. `_same_person` (`:350-352`) also accepts the bare
  first name "dana" in any case.
- `set_ai_mode`, `delete_judgment` and `renewals_tab_visible` do check on the server, but they check an
  unauthenticated label. The docstring admits "Honor system".
- The Legal gate is real, because it needs a config edit. The Dana gate is not.

### M2. `ai_reader=None` makes the evaluation follow Dana's switch, and the switch has two stores
- `engine.decide(ai_reader=None)` reads `state/ai_reader.json` (`engine.py:616-620`). The docstring says "False (the
  evaluation...)", but these callers never pass `ai_reader=False`:
  - `eval/run_eval.py:224`, `:228` and `:408-440`
  - `reader_compare.py:47`, `:48` and `:127`
  - `engine.main`
- Once Dana picks Holds live, the "rules" replay and the baselines silently include AI holds.
- The mode is stored twice: the `settings` row (`queue_data.ai_mode`) and the JSON file (`ai_reader.mode`).
  - `set_ai_mode` writes the hard-coded `STATE/"ai_reader.json"`.
  - The engine reads `TOOL/cfg["ai_reader_switch_file"]`.
  - If the config path changes, or a test redirects `STATE`, the two disagree.
- If Legal later revokes and then re-clears, the old "live" comes back without Dana acting.

### M3. AI holds come from old solved tickets, never expire, and skip Marcus's lane
- `OVERLAY_SQL` (`ai_reader.py:271-287`) never looks at ticket status or age. Every label created before the cutoff
  counts until a person releases it.
- The rules treat a dispute that names no invoice as live only while its ticket is open (comment in
  `renewals/risk.py` `collections_context`).
- Evidence (`ai_probe.py`, tickets assumed read): every AI hold on the sampled mornings comes from a **solved**
  ticket.

| Morning | Invoices held | Solved tickets behind them | Oldest ticket | Escalated to Dana on day 1 |
|---|---|---|---|---|
| 2026-10-31 | 2 | 2 | 75 days | 2 |
| 2026-08-14 | 4 | 3 | 29 days | 3 |

- The two holds behind the test's `ADDED` dict:
  - T880413 was created 17 Aug and resolved 18 Aug. It holds INV-26023 (issued 19 Oct, due 18 Nov, rules:
    `NO_ACTION_NOT_DUE`).
  - T880675 was created 15 Sep and resolved 16 Sep. It holds INV-26053 (issued 27 Oct).
- `overlay` sets `hold_since = r.since`, the ticket date (`ai_reader.py:373`). `_hold_worklist` then escalates the
  hold to Dana at once (`engine.py:729-743`). `ai_hold_items(lane="marcus")` excludes escalated holds, so Marcus's
  "one-click Release" never shows for any AI hold in the data.
- The tests admit this: `test_ai_toggle.py:353` and `:401` ("August tickets: older than 14 days, so the holds sit in
  Dana's lane").
- It also holds every invoice of the customer, even when the label names one invoice.

### M4. With the switch Off, opening a page still triggers live model calls (once Legal clears)
- `labels()` calls the live reader whenever `live_allowed(cfg)` is true (API key + Legal), whatever the mode
  (`ai_reader.py:194-205`).
- `screen_ai_replay` is open to anyone. It calls `q.ai_label_table` and `ai_effect`, and `ai_effect` calls
  `decide(ai_reader=True)`, which calls `overlay` and then `labels` (`app.py` `screen_ai_replay`,
  `queue_data.py:679-680`).
- So after Legal signs, any user opening the replay sends uncached ticket text to Claude with Dana's switch on Off.

### M5. The shared AR inbox reply-to is not implemented
- MAYA_LOG:184 records it as DECIDED: "Signer = desk owner, with a shared AR inbox as reply-to".
- `docs/monday_brief.md:69` (added in this commit) says emails go out "with a shared AR inbox as the reply-to".
- But `write_eml` (`queue_data.py:820-831`) writes `From: Ledgerline Finance <finance@ledgerline.example>` and no
  `Reply-To` header. The template footers say `billing@ledgerline.com`.
- No config key, no header and no test exists for it. The signer half is right: `drafting.signer` gives Priya
  before 1 Mar 2027 and Marcus from 1 Mar, and `test_signer.py` covers it.

### M6. Holiday weeks also erase edits and skips, which goes beyond Maya's decision
- In `graduation.py`, the `w` CTE drops holiday-week rows (`AND s.week NOT IN (SELECT week FROM hol)`) before
  `n_edit` and `n_skip` are counted. An edited or skipped send in 21 or 28 Dec therefore can never break the run.
- `test_review_g.py::test_sends_in_a_holiday_week_do_not_count_and_an_edit_there_does_not_break` asserts this, and
  asserts `can_approve`.
- Maya (MAYA_LOG:175, 177) said only that a clean holiday fortnight "shouldn't count towards" graduation. She did not
  say that a bad send in it should be forgotten.
- The arithmetic itself holds:
  - `gap_days` subtracts 7 days for each holiday week strictly between two send weeks.
  - Dec 14 to Jan 4 = 21 - 14 = 7 days, which counts as consecutive. Dec 14 to Jan 11 uses the one empty-week
    allowance.
  - Both weeks that hold the holidays (Fri 25 Dec, Fri 1 Jan) are covered by their Mondays.
  - The 30-send count simply leaves holiday sends out.
- Only the edit and skip handling is a loosening.

### M7. Renewals "15 reds, 15 churned, 0 false alarms": no leakage, but an in-sample overclaim
I recomputed it independently on `dataroom.duckdb` (`/tmp/revI/renew.sql`): 380 renewals, 35 churned, 69 red, 28 red
churned, 43 reds with 3-month history, **15 fell 10+ points, and all 15 churned**. The number reproduces.

**Leakage check: none found.**
- The feature uses the last complete usage month before `as_of` and the month three months earlier.
- Churn enters only through the outcome label.
- In all 15 cases churn came 62 to 87 days after scoring (always term_end + 1).
- Customers already churned on `as_of` are excluded.

**Why it is still an overclaim:**
- The 10-point rule was picked from 15 candidate rules in `part2/sql/r10_false_alarms.sql`, tested on these same 69
  reds. That makes it in-sample.
- 26 of the 69 reds have no 3-month history (the first three mornings), and 3 reds churned without the fall.
- Outside red, the same flag is weak, and the Desk table shows "Fell 10+ points: yes" for every band:

| Band | Flagged (fell 10+ points) | Churned |
|---|---|---|
| Red | 15 | 15 |
| Amber | 22 | 7 |
| Green | 10 | 0 |

- WORKLOG states "0 false alarms" with no caveat. The app puts "chosen on this same history" only in a tooltip
  (`app.py:1205-1207`).

### M8. The 365-day / export deletion leaves the judgment in other stores
- `purge_judgments` and `delete_judgment` delete only the sqlite row. The other fields survive with no expiry:
  - In `state/actions.db`: `ai_shadow_judged` (item `aishadow:<ticket>`, note "real complaint"/"false alarm"),
    `ai_hold_released` and `ai_hold_confirmed`, with user and timestamp. That is 4 of the 5 fields.
  - The deletion log line itself, which repeats the ticket id.
  - Quotes in `build/out/ai_reader_ignored.jsonl` (`_log_ignored`, no expiry).
- The purge runs inside `queue_data.load`, which `app.py` caches with `st.cache_data`. It runs only when the app
  loads on a cache miss. There is no "morning run" job.
- Failures are only printed (`queue_data.py:211-214`).
- Deletion rows are logged with the demo `as_of` as `ts` (`log_action` builds `f"{as_of}T..."`), not the real date.
- What is right:
  - The table has exactly the 5 fields.
  - The quote is cut to one sentence.
  - The retention compare uses the real clock.
  - Both deletion paths log.

### M9. The shadow quarter never judges top-50 accounts, and "Dana checks his calls" is not built
- `shadow_section` filters `NOT coalesce(is_top50, false)` and is shown only on Marcus's screen. Dana's screen has no
  shadow list.
- So the go-live bar is measured without top-50 accounts, which Maya says hold two thirds of disputed dollars.
- `ai_shadow_bar.checked_by` is a string only: there is no check action, field or count. The weekly Support review
  has no screen either.

## MINOR
- **Shadow changes Marcus's queue.** `marcus_items` adds `ai_check` items ("AI read failed check", with minutes)
  whenever the mode is not off (`queue_data.py` `marcus_items`, `ai_check_failures`). That contradicts "nothing
  changes".
- **The retry fakes the earlier answer.** It sends the model's earlier answer as `"{}"` instead of the real label
  (`ticket_signals.py` `_claude_retry`). It also retries failed `unrelated` labels, which wastes calls but can only
  add a hold.
- **The checker only proves a substring.** Any innocuous verbatim sentence passes, the quote is not checked against
  the label, and a quote may span the subject and body (`ai_reader.py:113-119`).
- **First-sentence cut.** The cut in `record_judgment` stops at abbreviations ("Inv."). A ticket under 300
  characters with no full stop is stored whole.
- **Signer date.**
  - The signer is fixed when the draft is built (`as_of`), not when it is sent. A draft approved late on Fri 26 Feb
    2027 and released Mon 1 Mar is signed Priya.
  - `crossed.draft` falls back to the payment's `received_date`.
  - `signer()` re-reads config.yaml for every email.
- **Brief vs config.** The brief says emails are signed by "whoever runs the desk that week", but Marcus runs the
  queue from the holidays to February while the config signs Priya until 1 Mar. That matches Maya's literal "Priya
  now, Marcus from March", but the brief wording is wrong.
- **Holiday config.** `graduation_excluded_weeks` is hard-coded to 2026, so next December nothing is excluded and
  nothing warns. The "Holiday week, not counted" note shows even for templates with no run.
- **Renewals writes.** The `desk_tab` docstring says "Nothing here writes", but `ensure()` writes two parquets and
  `brief.main` writes one brief per account manager into `outbox/renewals/`, which `run.sh` runs on every fresh
  clone. A tab that is "held back from account managers" leaves AM-named briefs in the outbox.
- **Rounding at the threshold.** `fell_10pt` compares the unrounded `util3` with the rounded `util`
  (`risk.py` RENEWALS_SQL), so the result at exactly the threshold depends on rounding.

## Tests that pass trivially or encode the bug
- **Source-text greps that prove no behaviour:**
  - `test_the_app_shows_holiday_week_not_counted` greps app.py.
  - `test_the_reader_prompt_is_fixed` checks `"PROMPT =" not in src`.
  - `test_failed_read_...` greps "AI read failed check" in app.py.
  - `test_judgments_..._never_read_by_the_reader` greps `sqlite3`/`STATE` in the source.
- **`test_fell_10pt_on_the_replay` checks the file against itself.** It reads the committed
  `build/out/renewals_replay.parquet` when present and hard-codes (15, 15, 0).
- **The AI tests bake in M3:**
  - `test_holds_live_adds_holds_and_never_releases` and the `ADDED` dict expect the holds from stale solved tickets.
  - `test_app_holds_live_...` passes only because the holds land in Dana's lane (`screen = "dana"`).
- **Missing tests:**
  - the `ticket_reader: auto` path and `COLLECTIONS_AI` (B1)
  - Reply-To (M5)
  - `release_check(ai_reader=True)`
  - impersonating Dana (M1)
  - action-log remnants after purge (M8)
  - an edit in a holiday week being treated as a break (M6)
  - the shadow quarter covering top-50 accounts (M9)

## What holds up
- The overlay touches only `send`/`no_action` rows (not `NO_ACTION_REPLACED`). `rules_care_removed` was 0 and new
  sends were 0 on every morning sampled with `ai_reader=True`.
- Shadow leaves the decisions unchanged.
- A failed check never holds. The retry is limited to one, and live labels and the retry need Legal plus a key
  inside `ai_reader`.
- The judgments table has exactly 5 columns, and its deletions are logged.
- The signer dates are correct at the 1 Mar 2027 boundary.
- The holiday gap arithmetic is correct, including the weeks that hold Christmas and New Year.
- The renewals feature has no look-ahead and does not use churn.

## Suite
`../.venv/bin/python -I -m pytest -q` from tool/: **465 passed in 839.76s (0:13:59)**, 0 failed. All of them passing
does not show these findings are absent. No test covers B1, M1, M5, M6 (edits), M8 or M9, and the AI tests expect the
M3 behaviour.
