# SAL-1 Lead Desk: build spec (Anthony said go, 4 Dec 2026)

Next module after Collections Desk. Agreed with Maya 09:03 to 09:09 (MAYA_LOG.md). Every number here came from DuckDB (`part3/sql/s01` to `s06`); no agent math.

## The job today (data room)
- Owner of the work: Jules Tan (SDR), 8am to 5pm Central, Mon to Fri (docs/sales_playbook.md). Jules is "her" (Maya's word).
- SAL-1: 22 h a week, about 270 form fills a month. 3,207 leads since 1 Jan 2026; 74.1 a week; 17.8 min per lead today (s01, s02).
- Median first reply 16.9 h; p90 55.5 h; 742 never answered (s01).
- Inbound forms (demo_request, contact_sales) since Jan: 49.5% arrive outside Jules's hours, median first reply 24.9 h for those vs 4.3 h in hours (s06). ASSUMPTION: created_at is Central time.
- Disqualified 1,789 (55.8%): spam 455, too small 428, existing customer 301, student 239, vendor 229, repeat 90, competitor 47 (s01).
- Real inbound leads (converted, or worked and not disqualified): 49 to 74 a month (s06).
- Routing (playbook): under 200 staff to Nick Ferraro or Leila Haddad; 200+ to Owen Castellano or Grace Mbeki. Booking via HubSpot Meetings.
- Renata (Head of Sales) must approve any change to what books onto account executives' calendars (playbook).
- Do not: sales reply to existing customers (pass to account manager or support); quote prices or discounts by email; book students, vendors, competitors (playbook).
- Drift chatbot ran Jan to Sep 2024, booked students and vendors onto AE calendars, AEs stopped trusting marketing meetings (tool_stack.md + Maya 09:07).
- Form text (message) is kept only from 1 Sep 2026: 630 leads (meta.gaps). Every other field goes back to January.
- No meeting outcome data in the exports (sales has leads, opportunities, deal_notes only). HubSpot has an outcome field that AEs don't fill reliably (Maya 09:08).

## Maya's target (09:00)
SAL-1 under about 7 h a week; first response from most of a day to minutes; no students or vendors reaching an account executive. Our estimate 3 to 4 h (ASSUMED 1 min per junk lead, 5 min per real lead; confirm with Jules).

## Decisions (Maya)
1. Rules decide. AI reader on form text runs in SHADOW only until Legal answers (form text is personal data; not covered by the ticket block, but ask). Shadow = it labels, never changes a route.
2. Gate for an instant booking link (all must hold): inbound form; email domain not an existing customer's; no same email in the previous 30 days; not freemail/.edu/.ac.; company size at or above the floor; job title not a seller title (account executive, partnership, business development, sales, marketing, SEO, agency, growth).
3. Size floor is Renata's to set, in config (default 20 is Jules's habit, not a rule; some of Ledgerline's best small firms are under it).
4. Founder titles from unknown domains are HELD for a one-minute Jules check, never sent a link. (Replay: 6 vendors, all "founder"; holding costs about 1.6 leads a week.)
5. Existing customers never get a sales reply: routed to their account manager or support.
6. Every rejection needs a reason (23 Sep+ rejections had none and most read like real buyers). Show those to Renata as a pattern, never as Jules's mistakes.
7. Account executives mark each auto-booked call fit or not-fit with one click for the first month, framed as their veto on the rules.
8. Pull-the-link bar, written in config before the first link: more than 1 in 10 not-fit over any rolling 20 auto-booked calls, OR any single student, vendor or existing customer booked, puts links back behind Jules the same day; Renata decides when they return; she may tighten but not loosen it in month one.
9. Renata signs the rules before launch and supplies the worst Drift meetings as test cases.

## Added 09:13 (Maya, her belief; Renata/Jules to confirm)
- Jules's company check today: website, LinkedIn (headcount, titles), HubSpot (existing record); 5 to 15 min when careful. Ask Jules to show one.
- Under-200 routing: round robin Nick/Leila in HubSpot; Jules overrides when one is out. Build: round robin with an "out" flag.
- Unmarked call after 2 days = not-fit: ACCEPTED. Renata chases the unmarked list daily.
- Lead with the 25-hour out-of-hours wait when pitching to Renata.

## Open (answer in the build or brief, not the chat)
- An unmarked call after 2 days counts as: proposal NOT-FIT (fail safe, so skipped marks trip the bar instead of hiding it); Renata gets the list of unmarked calls daily.
- Monthly running cost (no AI live: rules only, so tool cost is hosting; AI shadow cost to be estimated per form at a small model's price).
- Jules's first fortnight: Jules clicks every link before it goes (supervised, as Collections), the tool shows what it would have done; the click comes off only after the bar has held.

## Replay so far (rules only, inbound, since 1 Sep; s03 to s05)
- Links to 122 of 122 real leads untouched; 0 students, existing customers, spam, repeats, too-small.
- 6 vendors pass the rules (all founders) -> held by decision 4.
- 23 disqualified with no reason pass (most look like buyers).
- CAVEAT: size 20 and the seller-title list were fitted on these same leads. The build must test on data the rules were not tuned on (see pressure tests).

## Pressure tests the build must pass
1. Out-of-sample: rules use no form text, so replay every inbound lead Jan to Aug 2026 (tuned on Sep to Oct). Report bad links (student, vendor, existing, competitor, spam, repeat) and real-lead coverage by month.
2. Size floor sweep: 10, 20, 50; show real leads lost vs bad links for each, so Renata can choose.
3. Adversarial leads (fixtures): a student at a company domain, a vendor calling themselves "CEO", an existing customer on a new subdomain or gmail, a repeat after 31 days, a competitor, spam with a real-looking domain, empty message, non-English message, NULL size, a real buyer with a gmail address. Each must land in the expected lane, and the test says why.
4. Bar logic: simulate auto-booked calls with marks, including unmarked after 2 days, and confirm links switch off the same day; one student booked switches off immediately.
5. AI shadow: label the 630 with cached labels if present, otherwise rules only; shadow never changes a route (test).
6. Time to first response in the replay: links go at form time; held leads wait for Jules's next working hour. Report median and p90 vs today's 16.9 h / 55.5 h.
7. Jules's hours: count held leads per week and estimate weekly minutes (ASSUMED 1 min per check, 5 min per real lead), against 22 h today.

## Out of scope
No live HubSpot writes, no real emails or calendar bookings (outbox files only, like Collections), no price talk in any reply.

## Jules's freed hours (Maya 09:41 to 09:43)
- CORRECTION: the 742 never-answered since Jan are not form fills: 354 outbound list, 193 event scans, 105 partner referrals; the 90 demo/contact ones are all repeat submissions (s08).
- Jules works only the 71 partner referrals and 128 event scans that pass the rules and are still open (199, about 33 h at ASSUMED 10 min each); the 354 outbound-list contacts are dropped. Biggest partner's referrals first; tell the partner contact we're following up.
- Bar, written before she starts: 5 opportunities from the 199 within six weeks, Renata confirms each is real; if not met, she stops and moves to outbound on best-customer lookalikes (s09: break-even is 1 opportunity at $888 for 33 h vs $3,624 expected ARR per opportunity).
- Not in the data: partner name per referral (VP Marketing owns the 2 to 3 co-marketing partners); meeting-to-opportunity rate (Maya guesses one third; Renata tracks loosely).
