# Collections Desk

> **This is v2, made on 10 December 2026 after the reviewer's feedback.** The version handed in on 4 December is unchanged at tag [`submitted-2026-12-04`](https://github.com/anader298/ledgerline-collections-desk/tree/submitted-2026-12-04) (and on `main`). What changed is listed under [What changed in v2](#what-changed-in-v2).

## Try it in one click

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/anader298/ledgerline-collections-desk?ref=v2&quickstart=1)

Press the button, then **Create codespace**. GitHub builds a machine in the browser, loads the case data and starts the desk; it opens in a new tab after about 2 to 4 minutes (if it does not, open the **Ports** tab and click the globe beside 8501). Sign in with any name; in this demo every password is `ledgerline-demo`. It needs a GitHub account and runs on the free Codespaces hours every account has. The fictional Ledgerline data room ships in `demo-data/` (its README: "Use any of it, in any way, to build your tool").

Then try this (two minutes): sign in as Marcus Bell, scroll to Ready to send, click Send on Whitlock Design Partnership (INV-25933), then Send on Delacroix, Jessop & Co (INV-25834). Click "Run the 17:00 release now" and open Sent log: Whitlock is written to the outbox; Delacroix is dropped for the dispute in ticket T881039.

On your own machine: `sh run.sh` and open http://localhost:8501 (Python 3.12 or newer; the data room in `demo-data/` is used by default).

## What changed in v2

| Reviewer's point | What v2 does |
|---|---|
| Nobody ran it: the link was a repo, not a running tool | One-click Codespaces button above; the data room is bundled, so nothing has to be downloaded or placed beside the repo |
| No sign-in: Dana's controls depended on a name picked from a dropdown | Sign-in with name and password (`collections/auth.py`, salted PBKDF2 hashes in `state/users.json`). Rights follow the signed-in name; only Dana Ruiz changes supervised mode or the AI switch. Demo mode lets anyone without a stored password use the shared demo password; `DESK_DEMO_LOGIN=0` turns it off |
| Data limit: saved labels show ticket text went to Claude before the Legal gate | Said plainly on the AI replay screen: the labels were made during the build, by the coding session reading the case's fictional tickets, ahead of the gate the desk asks for. The tool's own gate is tightened: the live ticket reader now needs Legal's sign-off in config **and** the provider agreement flag, whatever the caller passes. `tests/test_v2_data_gate.py` pins that no ticket text can leave while `ai_legal_cleared` is false |
| Lead Desk: "630 real" versus "synthetic", never answered | One line on the Lead Desk screen: the 630 are every form since 1 September in the case data room, so real records of that data room; the company is fictional, so the numbers are measured on synthetic data. 15.2% in plain words: of 559 booking links, none went to a known bad type, 85 went to leads turned down without a reason, so up to about 1 in 7 could have been wrong |
| Hours rest on assumed minutes per item | A Start/Stop timer in the sidebar logs real sessions (`collections/timing.py`, `state/time_log.jsonl`) and shows measured minutes per item beside the estimate. The 1.62 h a week stays an estimate until there are real sessions |
| Scope spread: Lead Desk, Renewals and FIN-6 added late | The Lead Desk and Renewals sit behind a "Show extras" switch; collections (FIN-1, FIN-2) is what opens. Lead Desk users still see their own screen |
| Automation: every send needs a click and a manual Gmail send; Marcus keys receipts into QuickBooks | Not changed. Supervised sending is deliberate until each template earns its graduation; sending through the mail API and a QuickBooks import file are next, after the company's sign-in |

The rest of this README is the hand-in README, with the run instructions and limits updated for v2.


Each morning it checks Ledgerline's bank, ledger and support tickets for every unpaid invoice and shows Marcus Bell, the staff accountant, only what needs him that day, with the reason. Anyone who paid or is disputing is held.

It never sends email (messages go to a local outbox folder for a person to send) and never writes to QuickBooks or the data room.

Replayed on every morning from 1 July to 31 October 2026 with AI off, it chased 0 customers who had paid and 0 who were disputing, in 341 reminder sends.

- Demo video (7:27, no voice: the on-screen captions are the narration): [deliverables/Ledgerline_demo.mp4](deliverables/Ledgerline_demo.mp4)
- Deck: [PDF](deliverables/Ledgerline_AI_Operator.pdf) or [pptx](deliverables/Ledgerline_AI_Operator.pptx)
- One page: [PDF](deliverables/one_pager.pdf) or [markdown](deliverables/one_pager.md)
- Monday brief for Maya: [PDF](deliverables/monday_brief.pdf) or [markdown](deliverables/monday_brief.md)
- Evidence, and where it gets things wrong: [docs/EVALUATION.md](docs/EVALUATION.md)
- Where each number and rule comes from: [docs/TRACE.md](docs/TRACE.md)
- How I worked, dead ends included: [working/HOW_I_WORKED.md](working/HOW_I_WORKED.md)

![Marcus's queue, morning of 31 October 2026](docs/screens/marcus_top.png)

The first morning carries the backlog: 50 things, about 72 minutes. Across the replay Marcus averages 2.09 items a working day. 31 October 2026 is a Saturday; it is shown because it is the last day in the data.

## Run it

You need Python 3.12 or newer. **v2 bundles the data room** in `demo-data/ledgerline-data-room` and uses it by default; the hand-in version did not include it, and the instructions below for pointing `DATA_ROOM` at your own copy still work.

From GitHub:
```
git clone https://github.com/anader298/ledgerline-collections-desk ledgerline && cd ledgerline
DATA_ROOM=/path/to/ledgerline-data-room sh run.sh     # then open http://localhost:8501
DATA_ROOM=/path/to/ledgerline-data-room make test     # builds what the tests read, then runs them
```
From the hand-in zip: unpack it and work in the `ledgerline/` folder it creates, with the same two commands.
`DATA_ROOM` defaults to `../ledgerline-data-room` (a folder beside `ledgerline/`).

The app is ready in about 2 to 5 minutes the first time, depending on the machine (it creates `.venv`, installs `requirements.txt` and builds `build/collections.duckdb`); later runs start in seconds. It also builds the AI replay files in the background (about 5 minutes on an idle machine, up to 14 under load; log in `build/eval_build.log`); until then those panels say they are being built. If `DATA_ROOM` is wrong, the build stops and names the path it looked at. Other settings: `PORT` (default 8501), `PYTHON`.

Try this first (two minutes): on Marcus: today, scroll to Ready to send. Click Send on Whitlock Design Partnership (INV-25933), wait for the page to settle, then Send on Delacroix, Jessop & Co (INV-25834). Click "Run the 17:00 release now", then open Sent log. Whitlock is written to `outbox/2026-10-31/`; Delacroix is dropped for the dispute in ticket T881039.

## Why this desk

The process is collections and payment reminders (FIN-1 in the case's process list), with the payment matching it depends on (FIN-2). Overdue after matching, meaning unpaid invoices once payments already at the bank are counted, was $559,997 at October end, up 15.8% on a year. Paidly, a collections tool that ran for six weeks in 2025, was switched off for chasing customers who had paid.

Priya Nair, the AR specialist, runs the desk from 7 December with Marcus alongside, and hands it over across twelve weeks. From March, while she is on leave, Marcus runs it alone in the 30 minutes a day he has. The screens are named for Marcus because he is the long-term user.

## How a day works

| Time | What happens |
|---|---|
| 08:00 | The queue is built from bank receipts before today and tickets before 08:00. Marcus works his list; a Send click queues the reminder, nothing is sent. |
| 17:00 | Every queued send is rechecked against the day's receipts and tickets. A covered one is dropped ("paid before send"); the rest go to `outbox/`, and whoever runs the queue sends them by hand from Gmail. A person starts the release with the "Run the 17:00 release now" button; if nobody does, nothing leaves. |

## What AI does and does not do

Rules decide every send, hold and match; every number here is with AI off. The AI ticket reader is built and off: its gate is Legal's written sign-off on the provider's data agreement (`ai_legal_cleared`), then Dana Ruiz's switch, then a shadow quarter in which it labels tickets beside the rules and changes nothing. Once live, it may only add a hold, quoting the ticket verbatim; it never sends, releases or removes one. In supervised mode, which is how Monday starts, every send waits for a click until its template earns 4 clean weeks and 30 clean sends with Dana's sign-off. Dana alone can also switch the whole desk to automatic; that sends the three routine templates (courtesy, day 7, failed card) without a click and does not check the tracker, so it stays off until they have graduated. Day 21, day 45, second reminders and anything over $25,000 always wait for a click.

## The screens

| View | For | What it shows |
|---|---|---|
| Marcus: today | Marcus Bell | Matches to confirm, reminders to approve, tickets to read, calls, plan misses; never a top-50 reminder, call or dispute |
| Dana: calls and old holds | Dana Ruiz | Top-50 calls, large calls, old holds, plans over 90 days, the auto-send tracker |
| Account managers | AMs | One yes or no per disputed invoice: corrected or accepted? |
| Held | anyone | Every hold the signed-in person may see, with owner, age and how it gets released (top-50 holds show for Dana and account managers only) |
| Sent log | anyone | What the release sent, what it dropped and why; every click, by name |
| AI replay | anyone | Claude's saved labels beside the rules, July to October; changes nothing |

The sidebar is titled Ledgerline Desk because the same app also holds the secondary tabs listed further down.

## Evidence (every morning, 1 July to 31 October 2026, AI off)

- In 341 sends it chased **0** customers who had paid and **0** who were disputing. A first-pass script on the same days chased 11 payers and 8 disputers.
- The disputer zero is graded on 240 of the 1,041 tickets in the window, each read and labelled by an AI evaluation agent, not by Ledgerline staff.
- The replay runs every calendar day. On working days only, with card reminders sent once, it is about 308 sends (341 less 20 repeated card reminders and 13 weekend sends), still 0 and 0.
- The 17:00 recheck dropped 15 sends to customers whose payment arrived that day; without it, 11 of them would have been chased for an invoice they had just paid. With no controls, sending on ledger status alone would have chased 62 payers and 27 disputers.
- In the replay the recheck dropped 0 sends for a same-day dispute. The Delacroix drop in the video (ticket T881039, 09:04 on 31 October) is the real ticket on a first-run queue, where that reminder had not yet gone.
- Where it is wrong: 8 of the 341 sends went to 4 customers whose ticket complained about charges without naming an invoice. The desk paused each account until the ticket was read; the replay assumes Marcus then let reminders resume, the worst case. 2 of 15 hostile test drafts passed the tone guard. Up to 10 of 341 sends may have crossed a payment after 17:00 (4 of them on Saturdays, when nobody is at the desk to click; the code itself does not block a weekend). The rules reader knows the dispute wording in the data; a plain variant it has not seen, such as "we refuse to pay", is read as unrelated, so the disputer zero is in-sample. That is what the AI reader's shadow quarter is for. The rules also over-hold: 64 holds in the replay had nothing wrong, which costs Marcus a read, not a customer.
- Method, every table and the queries: [docs/EVALUATION.md](docs/EVALUATION.md). Rule list: [docs/rules.md](docs/rules.md). Where each number comes from: [docs/TRACE.md](docs/TRACE.md).

## Also in the repo, secondary

The collections desk is the hand-in. The tabs below were built after it was working and are not needed to judge it.

- Disputes to fix (`?user=Dana%20Ruiz&screen=disputes`): 14 disputed invoices, $309,000. On 31 Oct, 10 of them ($192,192) had a ticket marked solved and an unchanged invoice; an 11th was solved on 2 Nov. Each goes on a 14-day clock.
- Lead Desk, for inbound sales leads (SAL-1 in the case's list) (`?user=Jules%20Tan&screen=leads`): median first reply falls from 16.9 h to 1.0 h, with Jules Tan clicking every booking link. The data is synthetic, so the 0 bad links measured could be up to 15.2% on real leads.
- Renewals pilot (`?user=Dana%20Ruiz&screen=renewals`): flags 28 of 35 churned renewals. The rule was chosen on the same data it is scored on, so the score flatters it.

## Known limits

- v2 has its own sign-in (demo password on by default). Before real use it should sit behind the company's sign-in (SSO).
- No reminder history exists, so the effect of reminders on payment speed cannot be measured yet.
- No invoice versions, credit notes or payment plans in the data; those rules are tested on made-up cases only.
- Contacts, account managers and ticket categories are 31 October snapshots.
- Marcus's hours (an estimated 1.62 a week) come from assumed minutes per item. v2 adds a timer that measures real sessions; there are none yet.
- The repo runs on the data-room snapshot of 31 October 2026. On a live day someone loads that morning's bank, ledger and ticket exports, starts the 17:00 release and sends the outbox from Gmail by hand; those steps are not in the hours estimate.
- The 08:00 day-two check in the Monday brief is a written procedure read from the Sent log, not a screen of its own.

## Repo map

| Path | What it is |
|---|---|
| `run.sh`, `Makefile` | set up and start; test, eval, data and screens targets |
| `app.py` | the Streamlit screens |
| `collections/` | build, engine and `rules.yaml`, matching, drafting and tone guard, release, AI reader, graduation, disputes |
| `templates/` | reminder templates |
| `eval/`, `sql/` | the evaluation replay and its saved DuckDB queries |
| `tests/` | the test suite |
| `leads/`, `renewals/` | the secondary Lead Desk and Renewals pilot |
| `docs/` | evaluation and known gaps, where each number comes from (`TRACE.md`), rules list, the COO's decisions, one-pager, Monday brief, deck, screenshots |
| `deliverables/` | the hand-in items: demo video, deck (PDF and pptx), one page, Monday brief |
| `working/` | how it was checked. `reviews/`: the independent review reports, REVIEW_A to REVIEW_K and REVIEW_SAL1 for the Lead Desk. `part2/`: the renewals analysis. `part3/`: the Lead Desk spec and the disputes and leads analysis. `part4/`: the value model behind the deck. Each has its SQL. |

In code comments, REVIEW_x points to `working/reviews/REVIEW_x.md`, and part2, part3, part4 to the folders under `working/`. WORKLOG and MAYA_LOG.md are internal build notes and are not included. Review reports quote the numbers at the time of each review.
