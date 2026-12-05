# How I worked

One day, with an AI coding agent doing the building and separate AI review agents checking each build. I chose the process, asked Maya the questions, decided what to do with her answers, and decided what shipped.

The raw chat transcripts are not included: the sessions ran alongside unrelated personal work on the same machine, so I have kept them private. This page lists what they would show, dead ends first, each with the file that proves it.

1. A first script that chased people. Simple holds chased 11 payers and 8 disputers on the replay. It is kept as the baseline row `lead_v0` in docs/EVALUATION.md.
2. Open tickets only. Most of the 14 dispute tickets were already marked solved, so holding on open tickets would have chased disputers. Maya's answer is the first decision in docs/maya_decisions.md.
3. Sending at 08:00. Once the replay saw only what was known at 08:00, it chased 11 customers who paid later that day. That is why nothing sends before the 17:00 recheck (docs/EVALUATION.md, Headline).
4. The matcher. An early version checked only the oldest invoice, so an $8,000 wire with no memo froze the wrong one (docs/EVALUATION.md, error gallery, fixed).
5. My own number. I told Maya $83K was paid but unmatched. It was $78K: one Kingsway receipt was counted against two invoices. I corrected it with her the same hour (her reply is the third decision in docs/maya_decisions.md).
6. A vendor claim. I proposed running the AI reader under the company's AWS account. Maya did not know of an agreement that covered it, so AI stays off until Legal confirms in writing.
7. The AI ticket reader. Built, then tested beside the rules: 10 extra holds in four months, 1 real complaint, 9 false alarms. It stays off (the AI replay screen).
8. The exit question. I asked Maya whether this was the highest-value tool for an exit. She said to be careful building for an exit story, so collections stayed first and the exit page in the deck is marked illustrative.
9. Reviews that failed. working/reviews/REVIEW_I.md: saved AI labels could turn three holds into sends with the switch off. working/reviews/REVIEW_J.md: the Lead Desk's stop rule could be bypassed three ways. Both were fixed before anything else was built.
10. The last evening. Three more review rounds found summaries that left out 8 sends to customers with a vague complaint, tickets called "hand-labelled" that an AI had labelled, and an approved "Read, then send" reminder that never left (fixed, with a test). What is still open is under Known gaps in docs/EVALUATION.md.
