# Lead Desk (SAL-1)

Every inbound form lead is put in one of five lanes (outcomes, listed below) within seconds of arriving, by rules only. Jules Tan is the sales rep who answers these leads today. A lead that passes every rule gets an instant booking link with the right account executive; anything doubtful waits for a quick Jules check; existing customers go to their account manager; junk is rejected with a written reason. Nothing is sent: links are drafts in `outbox/leads/`, and in supervised mode (the default) Jules clicks each one before it goes. The AI reader on form text runs in shadow only, and a test proves it never changes a lane.

**Go-live: Monday 14 December 2026, after Renata's session** (Maya 11:09; config `mode.go_live`, also `bar.launch_date`, which starts month one). Collections goes live Monday 7 December.

Spec: `working/part3/SAL1_SPEC.md` (in the hand-in zip: `handin/working/part3/`). Rules: `leads/config.toml` (Renata signs it before launch). Reads `dataroom.duckdb` read-only.

Run from the repo root:

```
.venv/bin/python -I leads/desk.py --day 2026-10-30     # one day's lanes; drafts in outbox/leads/2026-10-30/
.venv/bin/python -I leads/replay.py                    # pressure tests 1 to 7, writes `working/part3/EVAL_SAL1.md` (in the hand-in zip: `handin/working/part3/`)
.venv/bin/python -I leads/partners.py                  # pipeline by referring partner
.venv/bin/python -I -m pytest -q leads                 # 68 tests (plus 12 in tests/test_leads_tab.py)
```

## Lanes (first match wins)

| Lane | When | What happens |
|---|---|---|
| `route_to_account_manager` | exact contact email of a current customer, then their (non-freemail) domain or subdomain, then company name | internal handoff note to their account manager (`am_<lead>.md`); never a sales reply |
| `repeat` | same email in the previous 30 days | no second link; stays with Jules's existing thread |
| `reject_with_reason` | throwaway inbox, academic domain, competitor, seller title, student title, size reported below the floor | no reply; the reason is always written (decision 6) |
| `hold_for_jules` | not an inbound form, personal email, no size, no title, founder-type title on a domain we have not seen, links paused by the bar, a reply that would carry price words typed into the form, no AE free | Jules checks it (1 to 15 min) and answers herself |
| `link` | everything else | booking-link draft (`link_<lead>.md`) with an AE: under 200 staff round robin Nick Ferraro / Leila Haddad, 200+ Owen Castellano / Grace Mbeki, skipping anyone in `routing.out` |

Replies never mention price, cost or discount and contain no em or en dashes. The only form field in a reply is the first name, cut to one word of Latin letters (NFKC, zero-width removed); the company is never in the reply. The check still runs on the final rendered draft, and a reply that fails it is held for Jules (`drafts.check_reply`, `desk.finalize`).

**Jules out** (config `[jules] jules_out`, `jules_out_until`, Maya 11:11): links pause (none approved or sent), every new inbound form gets an acknowledgement draft (`ack_<lead>.md`) naming her return date as the reply date, and the week's cover AE (config `[cover_ae]`, week Monday = AE, named by Renata) gets a daily list `cover_<AE>.md` of the leads that passed every check, with no booking click.

**Referring partner** (Maya 11:09): required on every partner_referral lead (`partners.py`, table `referring_partners`). The data room has no partner names, so historic referrals read "not recorded", their own group. Jules cannot reject a held referral until its partner is recorded. The tab shows the backlog's referrals by partner and pipeline by partner.

## Modules

- `rules.py`: the lane SQL (DuckDB), config loader, month-one guard on the bar.
- `drafts.py`: link replies and account-manager notes, written to `outbox/leads/<day>/`.
- `bar.py`: the pull-the-link bar. More than 2 not-fit in the last 20 auto-booked calls, or one not-fit typed student, vendor or existing customer, or one not-fit with no type yet (fail-safe), switches links off at that moment; an unmarked call counts as not-fit 2 days after the meeting; after Renata's "on" every call decided from then counts, whenever it was booked; `unmarked_list` is Renata's daily chase list; `proven` needs 20 marked calls (never calendar time) before the click can come off.
- `marks.py`: the AEs' one-click marks and the link switch in `state/leads_marks.db`. The desk reads it every run, and every mark evaluates the bar; links stay off until Renata Kowalczyk turns them on (logged). `approve_link` re-checks at the click: link lane now, sending on app-wide, Jules in, bar on, not approved before. While links are off, supervised links still waiting for the click are held. Jules's own rejections need a reason.
- `partners.py`: referring partner per partner referral, and pipeline by partner.
- `shadow.py`: AI labels from a build-time cache only (none exists yet); cannot change lane, reason or assignee.
- `fixtures.py`: 22 adversarial leads and 6 bar scenarios, shared by tests and replay.
- `desk.py`, `replay.py`: CLI and replay.

## Replay headline (`working/part3/EVAL_SAL1.md` (in the hand-in zip: `handin/working/part3/`))

Jan to Aug 2026 inbound forms, supervised mode (the default):

- First response on leads the desk answers: median 1.0 h, p90 43.8 h while Jules clicks each link, vs 16.9 h / 56.2 h today for the same leads. Later stage, instant links: median 0 h, p90 12.1 h.
- Bad links: 0 of the six known bad types out of 559 links, **on this synthetic data**: every spam, student and competitor lead has a blank size and vendors use four titles. 85 links (15.2%) went to leads disqualified with no reason given, so the honest range is 0 to 15.2%. Real leads will be messier; that is what the AE marks and the bar are for.
- Real-lead coverage: 474 of 527 (89.9%) get a link, 99.4% a link or a Jules check; 3 lost to the floor of 20.
- Jules's week, supervised: 1.0 / 1.3 / 2.2 h at 1 / 5 / 15 min per check (plus 1.3 h of non-form leads), against 22 h today. With the spec's gate only (without rules I added after seeing the data) holds are 524 instead of 183 and the week is 2.0 h at 5 min.
- Size floor sweep: floor 10 adds 3 real leads and 194 "too small" links; floor 50 silently rejects 178 real leads. Bad links 0 at every floor.

