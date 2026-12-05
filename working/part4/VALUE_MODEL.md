# Value model: what the four desks move, in Ledgerline's numbers, and what that could add to an exit

Anthony Nader, 4 December 2026. Every figure below is a cell of a saved DuckDB query; nothing was computed by hand.

- `part4/sql/v01_baselines.sql`: financial base, ARR bridge, NRR, draft plan gap, salaries, lead-to-opportunity by response time
- `part4/sql/v02_modules.sql`: assumptions table, measured inputs, KPI % changes, dollars per module
- `part4/sql/v03_exit.sql`: exit-value bridge (enterprise value, cash excluded), cash as its own line, hours upside, low / base / high, and a multiple sensitivity grid
- `part4/sql/v04_deck_data.sql`: chart data for the deck (part4/build/*.json)
- `part4/sql/v05_deck_checks.sql`: checks the 4 Dec review asked for (overdue bridge, target vs base, plan gap, finance hours by method, EV with and without cash and hours)

Run from `ledgerline-case/`: `duckdb -readonly dataroom.duckdb -c ".read part4/sql/v03_exit.sql"` (v03 reads v02).

**Tags used throughout.** **[M] MEASURED**: from the data room or the replays of the tools on real records (July to October 2026 for Collections; January to August 2026 for leads; 12 month-ends from June 2025 for renewals). **[E] ESTIMATE**: depends on an assumption in section 2. Maya (11:08): "one confident projection that misses will cost you more credibility than the rest of the page earns." The chase counts are measured in the replays. Hours are ESTIMATES on both sides: the hours after the desks come from the replays' item counts times assumed minutes per item, and the hours spent today are the team's own estimates in processes.md ("about N hours a week across the team"), not timed per person. Cash released and all ARR are estimates.

**Revised 4 Dec 2026 after part4/REVIEW_DECK.md.** Dates fixed (Collections live Mon 7 Dec; Lead Desk after Renata's session Mon 14 Dec); exit value now excludes the one-time cash, which is its own line; freed hours reach EBITDA at 0% in every case; finance hours use the tool docs' method (2.05 h, not 2.40 h); NRR uplift is on opening ARR; the $9.3M plan and its gap are tagged ESTIMATE.

## 0. What the board judges in February (Maya, 11:08), and the answer

| Board measure | Baseline [M] | With the desks, base case | Tag |
|---|---|---|---|
| 1. Month-end overdue after matching, disputes on their own line | $559,997 (Oct 2026), of which disputed $309,000 (55.2%) [M] | Base case $373,648, down 33.3%; disputed $185,400, down 40.0%. Maya's target is $373,331 (a third off October), so the base case lands $317 above it (v05 b) | [E] |
| 2. Net revenue retention against 97% | 97.0% (TTM, from the ARR bridge) [M] | 97.6% (+0.66 pp on opening ARR of $8,065,920) if account managers save 15.6% of flagged churn | [E] |
| 3. New ARR against the draft 2027 plan, no new hires | Draft plan about $9.3M ARR: $770,712 net new ARR needed. **[E]**: $9.3M is Maya's draft (11:08), not signed off, VP Finance to confirm | $71,736 ARR from the desks, 9.3% of the gap | [E] |
| Hours given back, same team | 45 h/wk: FIN-1 + FIN-2 23 h, SAL-1 22 h, the team's own estimates "across the team" (processes.md) | 4.65 h/wk (down 89.7%): Marcus Bell 1.62 h + Dana Ruiz's added calls 0.43 h = 2.05 h (down 91.1%); Jules Tan 2.6 h (down 88.2%). Net freed 39.67 h after 0.68 h added for disputes | [E] (assumed minutes per item; team-estimated baselines) |

Exit view (Anthony's framing, one slide in the deck): under the assumptions in section 2, the four desks add **$27,060 of enterprise value (base)**, in a range of **-$208,114 (low) to $558,327 (high)**. Enterprise value is cash-free and debt-free, so the one-time cash is **not** in it: **cash, once (working capital, not multiplied): $102,165 / $186,164 / $285,614**. Freed hours count at 0% in every case; if 25% of their value became EBITDA it would add $151,775 / $214,406 / $257,287 (ASSUMED upside, not in any case).

## 1. Baselines [M]

| Item | Value | Source |
|---|---|---|
| ARR, 31 Oct 2026 | $8,529,288 | v01 (a), finance.arr_movements_monthly |
| Revenue, TTM Nov 2025 to Oct 2026 | $8,407,282 | v01 (a), finance.pnl_monthly |
| EBITDA, TTM | $296,960 (3.5%) | v01 (a); matches company_overview.md |
| Bad debt expense, TTM | $71,995 | v01 (a) |
| ARR, 1 Nov 2025 (opening, the NRR base) | $8,065,920 | v02 measured inputs, finance.arr_movements_monthly |
| Accounts receivable, Oct 2026 | $1,430,632; DSO 62.1 days | v01 (a), balance_sheet_monthly; DSO = AR / TTM revenue x 365 |
| NRR / GRR, TTM | 97.0% / 93.1% | v01 (b), ARR bridge; matches company_overview.md |
| New ARR, TTM | $708,048 | v01 (b) |
| Overdue after matching, Oct 2026 | $559,997, up 15.8% on a year. Bridge: $633,245 overdue in the ledger less $73,248 received but not yet matched | v01 (d), v05 (a), tool/build/out/eval_maya_monthly.parquet |
| Disputed overdue, Oct 2026 | $309,000 on 14 invoices, 55.2% of overdue after matching; none paid | v01 (d), eval_maya_disputed.parquet (48.8% of the $633,245 ledger overdue, as quoted in the brief) |
| Finance hours today | FIN-1 about 16 h/wk, FIN-2 about 7 h/wk, "across the team" (owners: AR Specialist, Staff Accountant) | docs/processes.md: "Hours are their own estimates" |
| SAL-1 hours today | about 22 h/wk "across the team" (owner: SDR) | docs/processes.md, team estimate |
| CS-3 hours today | about 6 h/wk "across the team" | docs/processes.md, team estimate |
| Median first reply to a lead | 16.9 h (p90 55.5 h) | part3/EVAL_SAL1.md, part3/sql/s01 |
| Lead to opportunity by reply speed | under 4 h 5.8%; 4 to 24 h 5.9%; 24 h+ 5.1%; never 5.7% | v01 (f), part2/sql/r06. **The data show no speed effect.** |
| Inbound opportunities | 144 Jan to Oct 2026, 172.8 a year annualised | v01 (g) |
| Loaded hourly cost | Priya Nair $39.66, Marcus Bell $45.67, Dana Ruiz $99.16, Jules Tan $33.65, account managers $47.48, engineers $77.61 | v01 (e): base / 2080 x 1.25 (A) |

## 2. Assumptions (every one is ASSUMED and labelled)

| # | Assumption | Low | Base | High | Why |
|---|---|---|---|---|---|
| A1 | Share of non-disputed overdue ($250,997) the Collections Desk clears | 10% | 25% | 40% | No reminder log exists to measure it. Base plus A2 lands on Maya's proposed target of a third off October |
| A2 | Share of disputed overdue ($309,000) collected once the handoff fixes the invoice | 25% | 40% | 60% | 7 of 14 ($145K) are product changes not billed and 5 ($143K) unrecorded promises, so part of the fix is a credit, not cash (part3/sql/d09). Lower than the 50% in eval_levers_today |
| A3 | Share of freed-hours value that reaches EBITDA | 0% | 0% | 0% | Same team, no cuts: freed hours are redeployed. They would become EBITDA only as avoided 2027 hires, and the draft plan has flat headcount with no hiring budget (MAYA_LOG 11:08; Master Plan: "Additional hiring budget: None, per COO"), so there are none to avoid. 25% is shown only as a separate ASSUMED upside line |
| A4 | Bad debt expense avoided (of $71,995 TTM) | 0% | 10% | 25% | Below part2's 10/25/40%. Partly overlaps the cash in A1 and A2: an invoice collected instead of written off shows up in both. The overlap is small next to the cash line, and the cash is no longer in EV, so it is not netted |
| A5 | Opportunities from Jules's backlog of 199 partner and event leads | 0 | 5 | 16.7 | 5 = the bar Maya agreed (09:43); 16.7 = historical 8% rate (part3/sql/s09) |
| A6 | Expected ARR per opportunity | $3,624 | $3,624 | $3,624 | part3/sql/s08 (already weighted for lost deals) |
| A7 | Faster first reply lifts conversion | 0 | 0 | 0 | The data show none (v01 f). Not counted in any case |
| A8 | Share of flagged churned ARR ($343,692 a year) account managers save | 0% | 15.6% | 30% | 15.6% = Maya's pilot bar, "one in six of what walks out" (MAYA_LOG 03:26). Low 0%: the held-back group may show no effect |
| A9 | CS-3 hours saved a week | 0 | 4 | 4 | Maya's target, 6 to under 2 (MAYA_LOG 03:06). Not measured |
| A10 | Running cost: 2 engineering h/wk + $50/month per desk, 3 desks | same | same | same | part2/00_choice_npv.md. $26,014 a year |
| A11 | ARR multiple | 2.0x | 3.0x | 4.0x | **ASSUMED.** No multiple in the data room or the brief. 3x matches the illustrative figure in Anthony's own planning note (docs: Ledgerline_AI_Operator_Master_Plan.md, section 2.3), itself an assumption. 5.7% growth, 3.5% margin, 97% NRR argue for the low end |
| A12 | EBITDA multiple, on recurring cost savings only | 8x | 10x | 12x | **ASSUMED**, no source |
| A13 | Loaded cost | 1.25 x base / 2080 h | | | part2/00_choice_npv.md |
| A14 | Saved and new ARR counted at one year's run-rate at exit; saves do not stack across years | | | | Conservative |

## 3. Module by module

### 3.1 Collections Desk (FIN-1 collections + FIN-2 cash application). Live Mon 7 Dec, supervised

Priya Nair clicks every send in weeks 1 and 2, then Marcus Bell. **Day-two sent-log check (Maya, 11:14)**: at 08:00 on day two, against that morning's receipts and before Priya approves anything new: every email has an approver and matches the draft she approved; nothing went to an invoice paid, disputed or on the do-not-chase list; no customer got two; every amount equals the QuickBooks balance; every reply or bounce (including replies to the start-up backlog reminders) has an owner; and every day-one email is read once for tone as a customer would. Any fail holds day two until Dana Ruiz signs off the fix.

| KPI | Before | After | Change | Tag | Source |
|---|---|---|---|---|---|
| Finance hours a week | 23 (team estimate) | 2.05 (Marcus Bell 1.62 + Dana Ruiz's added calls 0.43) | -91.1% | [E] | EVALUATION.md, eval_marcus_weekly (minutes per item are estimates) |
| Payers chased, Jul to Oct | 11 (lead_v0: a simple first script, the baseline, not how Ledgerline works today); 62 ledger-only | 0 | -100% | [M] | EVALUATION.md headline |
| Disputers chased | 8 (lead_v0); 27 ledger-only | 0 | -100% | [M] | EVALUATION.md |
| Routine reminders sent untouched | 74.1% | 82.3% | +8.2 pp | [M] | EVALUATION.md |
| Non-disputed overdue | $250,997 | $188,248 base | -25% base (A1); -11.2% of total overdue | [E] | v02 |
| DSO (with the dispute handoff) | 62.1 days | 54.0 base (57.7 low, 49.7 high) | -13.0% base | [E] | v02 |

Dollars: one-time cash $25,100 / **$62,749** / $100,399 [E]. Hours freed 20.95 a week [E: assumed minutes per item], worth $43,560 a year at loaded salaries (FIN-1 hours valued at Priya Nair's cost and FIN-2 at Marcus Bell's, as the owners; Marcus's and Dana's new hours in) [M hours x A13, so the value is E]. Bad debt avoided $0 / $7,200 / $17,999 a year [E].

**Method note on finance hours.** The deck and this model now follow tool/docs/one_pager.md and monday_brief.md: after = Marcus 1.62 h + Dana 0.43 h, the calls of $5,000 or more the desk adds to her week (eval_marcus_weekly.dana_added_calls_h_week). Dana's total desk time in the replay is 0.78 h (dana_h_week); the other 0.35 h is the top-50 reviews routed to her (EVALUATION.md, auto share definition). The tool docs count only the calls the desk adds, so this model does too. Counting her full 0.78 h would give 2.40 h after and 20.6 h freed, and the net would be 39.32 h, not 39.67 h. v05 (d) shows both.

**Why cash stays an estimate.** Maya asked for cash "as measured" (11:08). It cannot be: no reminder log exists, so the effect of a reminder on payment cannot be measured from the data room. A1 and A2 stay judgement until the first live weeks give a measured figure.

### 3.2 Dispute handoff (solved ticket, unchanged invoice: to Priya Nair, Marcus Bell after March, 14-day clock)

| KPI | Before | After | Change | Tag | Source |
|---|---|---|---|---|---|
| Disputed overdue dollars | $309,000 | $185,400 base | -40% base (-25% low, -60% high) | [E] | v02, A2 |
| Age of a solved-but-unfixed dispute | median 37 days, no fix | 14-day clock | -62.2% | [E] design target | monday_brief_detail.md |

Dollars: one-time cash $77,250 / **$123,600** / $185,400 [E]. It costs time: about 41 minutes a week for Marcus (new disputes plus the FIN-6 note), $1,623 a year, and a one-time 4.7 hours for Priya to clear the 14 ($185).

### 3.3 Lead Desk (SAL-1). Live after Renata's session on Mon 14 Dec, supervised

| KPI | Before | After | Change | Tag | Source |
|---|---|---|---|---|---|
| Median first response | 16.9 h | 1.0 h supervised | -94.1% | [M] replay | EVAL_SAL1.md |
| SAL-1 hours a week (Jules Tan after) | 22 (team estimate) | 2.6 | -88.2% | [E] replay counts x 5 min per check assumed | EVAL_SAL1.md |
| Students, vendors, existing customers booked | Drift booked them in 2024 | 0 of 559 links | | [E]: synthetic data, 0 to 15.2% may be bad | EVAL_SAL1.md |
| Inbound opportunities a year | 172.8 | +5 base | +2.9% base (0% low, +9.7% high) | [E] | v02, A5 |

Dollars: hours freed 19.4 a week, worth $33,950 a year at Jules's loaded cost [M hours x A13].

Decided with Maya (11:09 to 11:14): collections and the Lead Desk do not go live in the same week; Renata's session is Mon 14 Dec and links start supervised after she signs the rules. A required referring-partner field on every new partner referral, so pipeline is reported by partner. Holiday cover: when Jules is out, links pause, every form gets an acknowledgement with her real return date, and Renata names one cover account executive per holiday week who gets a daily list of passed leads, with no booking click. The bar is 20 marked calls, not weeks. Renata's slide leads with the line "you decide whether it keeps booking", then: "Drift decided on its own who got your time; this time Renata signs the rules, Jules clicks every link until twenty of your own marked calls show it works, and one student, vendor or customer booked switches the links off the same day." ARR $0 / **$18,120** / $60,521 [E], from the backlog bar only. **Revenue from faster replies is not counted**: lead-to-opportunity is flat across reply speeds in Ledgerline's own data (5.8% vs 5.1%).

### 3.4 Renewal Desk pilot (CS-3). Built, parked until Collections is live

| KPI | Before | After | Change | Tag | Source |
|---|---|---|---|---|---|
| Churned ARR flagged 60 to 90 days ahead | "Most churned customers were marked green" | 76.9% of churned ARR; 28 of 35 churned renewals (80%) | | [M] replay, 10-point rule fitted in-sample | EVAL_PART2.md |
| Green accounts that churned | n/a | 0 of 166 | | [M] | EVAL_PART2.md |
| NRR | 97.0% | 97.6% base (97.0 low, 98.2 high) | +0.66 pp base, on opening ARR $8,065,920 | [E] | v02, A8 |
| CS-3 hours a week | 6 | 2 (Maya's target) | -66.7% | [E] | MAYA_LOG 03:06 |

Dollars: ARR kept $0 / **$53,616** / $103,108 a year [E]. Hours $0 / $9,875 / $9,875 a year [E]. 41 of 69 red flags renewed anyway: that is the cost of the warning, an account-manager call that was not needed.

## 4. Exit-value view (Anthony's story; Maya rejected exit framing for her own brief)

Maya (09:00): "I'd be careful building for an exit story. What I'm accountable for is growing revenue next year with the same team." And: "collections won't change the multiple much. Collecting $633K faster is working capital." So the treatment is: **enterprise value is cash-free and debt-free, so the one-time cash is not in it** and is shown as its own line, "cash, once (working capital, not multiplied)", which a working-capital peg can claw back. Only recurring ARR and recurring EBITDA are multiplied. Freed hours reach EBITDA at 0% in every case (A3), because slide 11 says no one is cut and the draft plan has no hires to avoid; a 25% share is shown only as an ASSUMED upside line. Running cost is netted off.

| $ | Low | Base | High |
|---|---:|---:|---:|
| Lead Desk ARR x ARR multiple | 0 | 54,360 | 242,083 |
| Renewal saves ARR x ARR multiple | 0 | 160,848 | 412,430 |
| Freed hours reaching EBITDA x EBITDA multiple (A3 = 0%) | 0 | 0 | 0 |
| Bad debt avoided x EBITDA multiple | 0 | 71,995 | 215,985 |
| Running cost x EBITDA multiple | -208,114 | -260,143 | -312,171 |
| **Enterprise value added** | **-208,114** | **27,060** | **558,327** |
| *Separate line:* cash, once (working capital, not multiplied; Collections + disputes, less Priya's 4.7 h) | 102,165 | 186,164 | 285,614 |
| *Upside, ASSUMED, not in any case:* 25% of freed-hours value x EBITDA multiple | 151,775 | 214,406 | 257,287 |
| ARR added | 0 | 71,736 | 163,628 |
| Net EBITDA uplift a year | -26,014 | -18,815 | -8,016 |
| EV added as a share of an illustrative EV (ARR x multiple) | -1.22% | 0.11% | 1.64% |

Base-case sensitivity to the multiples alone (v03): from -$82,306 (2x ARR, 12x EBITDA) to $136,426 (4x ARR, 8x EBITDA); $27,060 at 3x and 10x. Higher EBITDA multiples lower the result because the only net EBITDA line is negative (running cost exceeds bad debt avoided).

**Why the low case is negative.** Running cost is recurring, so at 8x it takes off $208,114, while there are no saves, no new opportunities and no bad debt avoided to offset it. The $102,165 of cash in the low case is real, but it is working capital and is not multiplied.

**Reading it honestly.** On a cash-free basis the desks add almost nothing to enterprise value in the base case ($27K, 0.11% of an illustrative $25.6M EV): renewal saves and backlog ARR at 3x just cover running cost at 10x. Maya is right that collections barely touches the multiple; its value is the $186K of cash, once, and the 39.7 hours a week. The part a buyer would multiply is retention, and it rests on the pilot.

## 5. Caveats

1. **Synthetic data.** Ledgerline is fictional (company_overview.md). In the lead data, every spam, student and competitor lead has a blank company size and vendors use four job titles, so the zero bad links partly comes from how the data was made (EVAL_SAL1.md 1d).
2. **0 to 15.2% possible bad links.** 85 of 559 Lead Desk links went to leads Jules disqualified with no reason; nobody can say what they were. Account executives' fit marks and the bar (more than 1 in 10 not-fit over 20 calls, or any student, vendor or existing customer, puts links back behind Jules) are the real test.
3. **AI is off** in every number here. Rules decide. The AI ticket reader stays off until Legal confirms the data agreement and Dana Ruiz switches it; then a shadow quarter.
4. **Hours are replayed, not timed.** Items per day are measured; minutes per item are estimates. 2 of 18 weeks went over Marcus's 2.5 hours.
5. **Cash released is an estimate**, although Maya asked for it as measured (11:08). No reminder log exists, so the effect of on-time reminders on payment cannot be measured; A1 and A2 are judgement until the first live weeks.
6. **The renewal replay is in-sample** for the 10-point usage rule, and seat use cannot tell cause from effect. Only a pilot with a held-back group (Maya's condition) will show whether a call saves anything.
7. **The 2027 plan is a draft**: $9.3M is Maya's figure (11:08), not signed off, VP Finance to confirm. The plan and the $770,712 gap are ESTIMATES.
8. **No multiple is given anywhere** in the data room or the brief. Every multiple here is ASSUMED.
9. **Up to 10 of 341 sends** may have crossed a payment made after 17:00 ($58,892, upper bound). 2 of 15 hostile test drafts passed the tone guard.
10. EV is not equity proceeds: net debt, fees, timing and taxes are not modelled. EV here excludes the one-time cash.
11. **Hour baselines are team estimates.** FIN-1 16 h, FIN-2 7 h and SAL-1 22 h are "about N hours a week across the team" in processes.md, the teams' own estimates, not hours timed for named people.
