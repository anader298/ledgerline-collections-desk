# Review: SAL-1 Lead Desk (tool/leads/) and part3/EVAL_SAL1.md

Adversarial review against part3/SAL1_SPEC.md, 4 Dec 2026. No code was edited. All SQL ran against
dataroom.duckdb opened read-only; reviewer scripts are in /tmp/sal1review/ (lanes.sql builds the lanes again from the
config values, separately from rules.py; q1 to q8 are the probes).

**Verdict: CONDITIONAL.** The numbers reproduce exactly and nothing leaks from a lead's own outcome. Safe to run
**supervised only** (Jules clicks every link). Two things block taking the click off: the bar is not connected to
the desk, and its zero-tolerance trip needs a mark type the spec never provides. The "0 bad links" headline holds
mostly because of how the synthetic data was generated, not because the rules are robust, and the eval says more
about out-of-sample independence than the data supports.

## What reproduces (independent SQL, /tmp/sal1review/q1.sql, q5.sql)

| claim | eval | reviewer |
|---|---|---|
| OOS links / bad links / no-reason links | 559 / 0 / 85 | 559 / 0 / 85 |
| in-sample links / bad / no-reason | 137 / 0 / 21 | 137 / 0 / 21 |
| real leads linked OOS | 474 of 527; 524 linked or held | 474 of 527; 524 |
| sweep OOS floor 10/20/50: links, too-small links, real linked, real lost | 756,194,477,0 / 559,0,474,3 / 369,0,314,178 | identical |
| first response OOS, instant / supervised / today | 0.0, 12.1 / 1.0, 43.8 / 16.9, 56.2 | identical |
| today all leads since Jan | 16.9 / 55.5, 742 never | identical |
| Jules: holds/wk, hours at 1/5/15 min | 5.3; 0.2 / 0.6 / 1.4 | 5.27; 0.21 / 0.56 / 1.44 |
| tests | 42 pass | 42 pass (`.venv/bin/python -I -m pytest -q tool/leads`) |

Leakage check passed: CLASSIFY_SQL (rules.py 72-164) reads only email, company, job_title, company_size_reported,
source_form and created_at from the candidate. It never reads the lead's own status, owner, first_response_at,
disqualified_reason or opportunity_id. Repeats and known domains use earlier leads only (lines 101, 105-106). An
opportunity counts only if `created_date` is before the lead. A customer counts only between signup and churn (95-96).
The "contacts are today's list" worry does not matter here: all 301 existing-customer leads match on website or name
alone (q6.sql), so the contacts table adds no hits from the future.

---

## BLOCKER

### B1. The bar cannot switch links off. It is not wired to the desk, and an untyped not-fit mark never trips zero tolerance
- `desk.run_day` (desk.py 20-33) never calls `bar`. The only off switch is the manual `mode.links_enabled` (rules.py 181,
  config.toml 61). No code stores AE marks, reads them, persists a tripped state or flips `links_enabled`. Pressure
  test 4 ("confirm links switch off the same day") is tested only on `bar.daily()` output, never on the desk.
- Zero tolerance needs `mark_type` in ('student','vendor','existing_customer') (bar.py 39). Spec decision 7 is a
  one-click fit or not-fit. With a one-click not-fit, a booked student does **not** trip the bar:
  `bar.off_since([('S1','2026-11-03 10:00','not_fit','2026-11-03 15:00',None)], ...)` returns `None`.
  WORKLOG item 11 admits this assumption, but the eval reports "one student switches off immediately" with no caveat.
- Fix before the click comes off: a typed not-fit reason in the mark, a call or mark store, and the desk reading the
  bar each run, with `links_on = False` stored until Renata resets it.

## MAJOR

### M1. "Out-of-sample" is not clean: the builder looked at Jan to Aug and added rules from it
- EVAL line 21 says "the size floor and seller-title list were fitted on Sep to Oct only". But WORKLOG line 9 describes
  the whole year: "All spam, student and competitor leads **since January** have no reported size ... Vendors never
  report 50+ staff; their titles are Business Development, Partnerships, Account Executive or Founder". config.toml line
  19 justifies the disposable list with "every one in the data **since January**". Student titles, CEO and owner as
  founder titles, the `universit`/`college`/`students.` regexes, the disposable list and the switch to matching
  freemail on the first label (WORKLOG 7) are all builder additions, not in the spec gate.
- Effect: these additions carry no weight for the bad-link count. A gate built only from the spec also gives 0 OOS
  bad links (q2.sql, the "spec-only gate" query). They carry all the weight for Jules's hours: under the spec-only gate
  OOS holds are **524 instead of 183** (q8.sql). The Jules-hours headline therefore rests on rules that are not out of
  sample. The lists do also appear in Sep to Oct (q8.sql: mailinator 27, tempmail 26, student titles 36 in-sample), so
  they could have been fitted in-sample. Still, the claim as written cannot be checked and the worklog contradicts it.

### M2. "0 bad links" comes from the data generator, not from rule strength
q2.sql, OOS bad outcomes and the signals they carry:
- Spam 360: **360 have NULL size and NULL title**, 240 on mailinator or tempmail, 120 on gmail.
- Students 192: **all NULL size, all on university domains**.
- Competitors 41: **all NULL size, all freemail**. The competitor-name rule fires **0 times** in 10 months.
- Vendors 182: titles are exactly 4 strings (Business Development 53, Partnerships 50, Account Executive 41,
  Founder 38), and none is 50+ staff (q7.sql).
- "Too small" is exactly the 1-9 and 10-19 bands (428 of 428). Floor 20 separates them perfectly by construction.

Every student, spam and competitor lead is held simply because size is missing. Jan to Aug comes from the same
generator with the same vocabulary, so it does not test new vendor titles or spam that fills the form in. The eval
should say "0 on this data set" and name the NULL-size dependence. It should not present the result as robustness.

### M3. The 85 "disqualified, no reason" links are a 0-to-15% bad-link range, and the bar could trip on them
- 85 of 559 OOS links (15.2%) go to leads Jules disqualified with no reason. All have status Disqualified, owner set,
  a first response and no opportunity (q3.sql). By size and title they cannot be told apart from real leads (q3.sql
  sample of 12: Managing Partner, COO, Billing Manager, 20-199 staff). The 21 in-sample ones have buyer-like messages.
  One of them ("Would appreciate a proposal") would also need a price-free reply.
- They are not a Sep+ effect. They run at 6 to 17 a month from January (q3.sql), unlike the spec's framing that
  rejections from 23 Sep on had no reason.
- The bar trips above 10% not-fit. If more than about two thirds of these leads were not-fit in practice, links would
  come off in month one. The headline puts "0" in bold and the 85 in a trailing sentence (EVAL line 13, README line
  40). Both should state the range: 0 to 85 of 559.

### M4. The "unmarked after 2 days" clock starts at booking, not at the call
bar.py line 28 counts `booked_at + 2 days`. A prospect who books a meeting for next week is counted as not-fit before
the meeting happens: three bookings made on 2 Nov for meetings the following week turn links off on **4 Nov**. Spec
09:13 says "unmarked call after 2 days", which means after the call. The input has no `meeting_at` field.

### M5. One freemail address on a customer contact sends every freemail lead to that account manager
The `cust` CTE takes every contact's email domain as a customer domain (rules.py 82, 92, 97). The data has no freemail
contacts today, but a real CRM will. Reviewer test: I added one contact `kim.doe@gmail.example` to an active customer
in an in-memory overlay and reran Jan to Oct. **184 leads moved to route_to_account_manager** (111 from hold, 73 from
repeat), each with the reason "existing customer: Quill + Ingram Architects (matched by email domain)". This fails
safe (no bad link), but every gmail buyer would get an AM note instead of a Jules check. Freemail and disposable
domains should be excluded from the domain match.

### M6. Drafts can carry price wording through form fields
`check_reply` blanks the first name, company and AE name before scanning (drafts.py 30-33, 52). Those fields are typed
by the person filling in the form. Reviewer run:
- company `50% Discount Pricing Ltd` gives a draft line ending "walk you through it for 50% Discount Pricing Ltd";
- company `Cheap Quotes $99 per seat` passes the check as well;
- first name `Our price is $5` produces "Hi Our price is $5,".

None of these strings appears in today's data (q: 0 company names with price words). The spec rule is "no price talk
in any reply", and the test that should catch this, `test_every_link_reply_has_no_price_and_no_dashes`
(test_leads.py 226-230), strips the same fields before checking, so it cannot fail. Fix: drop the company from the
body, or block or hold the lead when a form field itself contains price words.

### M7. Adversarial fixtures pass on easy versions
- FX08 "spam with a real-looking domain" passes only because its size is NULL (fixtures.py 60-61). The realistic
  version, with size and title filled in, gets a **link**. `test_known_gap_plausible_spam_gets_link`
  (test_leads.py 76-84) asserts that link, so the test locks in the gap instead of guarding against it. Report 3 marks
  FX08 "pass".
- FX01 "student at a company domain" passes because the fixture's title is "MBA candidate". A student with an
  ordinary title at a company domain gets a link.

## MINOR

1. **The month-one guard can be bypassed** (rules.py 47-60). It accepts `window=40, max_not_fit=4`. With that setting,
   3 not-fit calls in the last 20 do not trip the bar, where the baseline trips on 2026-11-03. It also accepts
   `window=21`. Setting `month_one = false` turns the guard off with no date check (`max_not_fit=10` is accepted).
2. **Bar is evaluated at end of day** (bar.py 7-12). Links that go out between a student mark at 10:00 and midnight
   still go. That is "same day" literally, not immediately.
3. **Round robin**: a single `rr_offset` is shared by both teams (rules.py 153), so carrying one integer between runs
   cannot keep both teams' positions. Held leads that Jules later approves are outside the rotation. The "out" flag
   works (test passes), but it is a config-file edit, not a per-day flag.
4. **Below the floor is silent rejection**: no reply goes out (drafts.py 74-75). At floor 50, 178 real OOS leads get
   nothing. The spec says some of the best firms are under the floor, so a hold may fit better. Flagged in the
   worklog but not in the sweep reading.
5. **Repeat at 31 days gets a second link** (FX05) even if the first link booked an AE. Consider routing it to the
   earlier AE. No such leads exist in the data (q4.sql: 0 links with the same email 30 to 45 days earlier), so this is
   untested on real data.
6. **Churned customers get a sales link** by design (WORKLOG 16). 112 customers have churned, none has a later lead,
   and there is no fixture for this case. Renata should decide.
7. **Decision 6 is only half built**: the desk always writes a reason for its own lanes, but nothing makes Jules
   record a reason when she rejects a held lead, which is where the no-reason pattern came from.
8. **Account-manager note is not checked** (drafts.py 56-61): a reason or customer name containing an em dash goes
   straight through (`am_note(... reason='Foo, Bar')` keeps the dash). None exist in the data today.
9. **Headline framing**: README and EVAL lead with 0 h median and 0.2 h a week (instant links, 1 min per check). The
   default config is supervised, which gives 1.0 h / **43.8 h p90** against 56.2 today. The realistic check time is
   5 to 15 min (Maya 09:13), giving 0.6 to 1.4 h. The 6.2 repeats a week assigned to Jules are not counted in her
   minutes.
10. **Shadow (pressure test 5) is barely exercised**: no cache exists, so 0 of 630 leads are labelled. Nothing in the
    code reads `shadow_*` columns, so shadow cannot move a lane anywhere (confirmed by grep). The forced-label test is
    therefore true by construction.

## Tests that pass trivially or test the wrong thing
- `test_shadow_never_changes_a_lane`: `attach` only merges four label columns, so the test cannot fail.
- `test_every_link_reply_has_no_price_and_no_dashes`: strips the very fields an attacker controls (M6).
- `test_known_gap_plausible_spam_gets_link`: asserts the bad behaviour (M7).
- `test_bar_*`: test `bar.py` on its own; no test covers the desk switching off (B1). There are no cases for an
  untyped not-fit, a meeting more than 2 days out, or `window=40`.
- `test_out_of_sample_no_...` and `test_existing_customers_never_get_a_link`: pass because of the data shape (M2;
  every existing customer matches on website).
- `test_drafts_are_supervised...`: asserts a config value (`supervised is True`).
- `_ids()` (test_leads.py 63-64) opens a DB connection at collection time and never closes it.
