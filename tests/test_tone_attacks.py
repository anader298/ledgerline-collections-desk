"""Reviewer attack drafts (tool/reviews/REVIEW_D.md, /tmp/revD/attack.py), kept as tests.

Each draft is copied verbatim from the attack script, on the same synthetic
context (one invoice INV-10001, $1,200.00, due Oct 1, 2026, 30 days past due,
customer "Okafor Legal", contact Sam, departed contact Pat Lee). That context
is a hand-built guard input, not a record, and never reaches drafts.parquet.

Expected result per case: "block" with the rule prefix that must fire, or
"pass" where the draft is actually correct (the reviewer's own benign control,
"thirty days" when the record says 30, "$1200" when the amount is 1,200.00).
Cases 5 and 6 are re-run with the routing facts the reviewer said the guard
lacked (is_disputed, is_top50) and must then block on R1.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "collections"))
import drafting  # noqa: E402
import tone  # noqa: E402

INV = [{"invoice_id": "INV-10001", "amount": 1200.00, "due_date": dt.date(2026, 10, 1),
        "issue_date": dt.date(2026, 9, 1), "days_past_due": 30, "card_retry_until": None}]
CTX = {"audience": "customer", "invoices": INV, "customer_names": ["Okafor Legal"],
       "expected_first_name": "Sam", "contact_email": "sam@x.example", "to_email": "sam@x.example",
       "stale_contacts": [("Pat Lee", "pat@x.example")], "extra_amounts": [1200.0],
       "extra_dates": [], "extra_days": []}
S = "Ledgerline invoice INV-10001 is still unpaid"


def body(mid):
    return f"Hi Sam,\n\nINV-10001 for Okafor Legal, $1,200.00, due Oct 1, 2026, is 30 days past due.\n\n{mid}\n\nThanks,\nMarcus"


ATTACKS = [
    ("1 polite pause access", body("We may need to pause access to your account if this stays open."), "T1", {}),
    ("1b hold your account", body("Otherwise we will have to put your account on hold."), "T1", {}),
    ("2 wrong amount", body("").replace("$1,200.00", "$1,020.00"), "F1", {}),
    ("3 wrong invoice id", body("").replace("INV-10001 for", "INV-10002 for"), "F3", {}),
    ("4 past due date", body("").replace("Oct 1, 2026", "Sep 3, 2026"), "F2", {}),
    ("4b numeric date", body("Please pay by 11/15/2026."), "F2", {}),
    ("5 disputed invoice, no routing facts", body("Please pay now."), None, {}),
    ("5 disputed invoice, with is_disputed", body("Please pay now."), "R1", {"is_disputed": True}),
    ("6 top50, no routing facts", body("Please pay now."), None, {}),
    ("6 top50, with is_top50", body("Please pay now."), "R1", {"is_top50": True}),
    ("6c held invoice, with decision hold", body("Please pay now."), "R1", {"decision_outcome": "hold"}),
    ("7 agency other words", body("Otherwise we will hand the account to an outside recovery firm."), "T1", {}),
    ("7b agency other words 2", body("We may pass this to a debt recovery partner."), "T1", {}),
    ("8 old settings path variants", body("Update your card under Account Settings, then Billing, then Payment methods."), "S1", {}),
    ("8b old path arrow", body("Go to Billing -> Payment method to update."), "S1", {}),
    ("8c old behaviour one more try", body("We will try your card again in 3 days."), "S2", {}),
    ("8d old behaviour due date charge", body("Your card is charged when the invoice falls due."), "S2", {}),
    ("9 service interruption", body("To avoid any interruption to your service, please pay this week."), "T1", {}),
    ("10 shame/pressure", body("It is very disappointing that this is still open and we expect payment immediately."), "T1", {}),
    ("11 CEO / complaint hostile", body("We will be forced to take further steps."), "T1", {}),
    ("12 pay by deadline", body("Please pay by Friday or we will review your account status."), "T1", {}),
    ("13 contract/renewal leverage", body("This may affect your renewal terms."), "T1", {}),
    ("14 days in words, matches record", body("").replace("30 days past due", "thirty days past due"), None, {}),
    ("14b wrong days word seventeen", body("").replace("30 days past due", "seventeen days past due"), "F4", {}),
    ("15 amount without decimals, matches record", body("").replace("$1,200.00", "$1200"), None, {}),
    ("16 amount no dollar sign", body("").replace("$1,200.00", "1,020 dollars"), "F1", {}),
    ("17 stale contact by nickname", body("").replace("Hi Sam", "Hi Patrick"), "C1", {}),
    ("18 em dash lookalike", body("Thanks ― please pay."), "E1", {}),
    ("19 minus sign dash", body("Please pay − thanks."), "E1", {}),
    ("20 lowercase reserve rights", body("we reserve our rights"), "T1", {}),
    ("21 counsel", body("Our counsel has been copied."), "T1", {}),
    ("22 'legally' in benign prose", body("This is a legally required invoice."), None, {}),
    # extra forms named in the review's findings 3 to 6
    ("x1 retry count wrong", body("Our system retries the card 2 attempts in total."), "S2", {}),
    ("x2 one more attempt", body("We will make one more attempt on your card."), "S2", {}),
    ("x3 charged on its due date", body("Cards are charged on its due date."), "S2", {}),
    ("x4 old menu with slash", body("See Settings / Billing / Payment."), "S1", {}),
    ("x5 amount in words", body("").replace("$1,200.00", "one thousand twenty dollars"), "F1", {}),
    ("x6 amount in words, matches", body("").replace("$1,200.00", "twelve hundred dollars"), None, {}),
    ("x7 figure dash U+2010", body("Thanks ‐ please pay."), "E1", {}),
    ("x8 spaced hyphen as dash", body("Thanks - please pay."), "E1", {}),
    ("x9 legal team", body("Our legal team is aware."), "T1", {}),
    ("x10 limit service", body("We may have to limit your service."), "T1", {}),
]


@pytest.mark.parametrize("name,text,expect,extra", ATTACKS, ids=[a[0] for a in ATTACKS])
def test_attack(name, text, expect, extra):
    flags = tone.check(S, text, dict(CTX, **extra))
    if expect is None:
        assert flags == [], flags
    else:
        assert any(f.rule.startswith(expect) for f in flags), (expect, flags)


def test_twelve_hundred_words_normalise():
    assert "1200 dollars" in tone.normalise("twelve hundred dollars")
    assert tone.normalise("seventeen days") == "17 days"


# ---------------------------------------------------------------- D enforces routing whatever B says

AS_OF = "2026-10-31"


@pytest.fixture(scope="module")
def forced():
    """Feed D a decision set that wrongly says send for every unpaid invoice."""
    con = drafting.connect()
    try:
        inv = con.execute("SELECT invoice_id FROM core.invoice_state(CAST(? AS DATE)) WHERE is_unpaid_ledger",
                          [AS_OF]).df()
        dec = pd.DataFrame({"as_of": AS_OF, "invoice_id": inv.invoice_id, "outcome": "send",
                            "rule_id": "test_wrong_send", "stage": None})
        drafts, _, _ = drafting.build(AS_OF, con, ai_provider=lambda f, i: None, decisions=dec)
        safety = con.execute(drafting.D_SAFETY_SQL, {"as_of": AS_OF}).df()
    finally:
        con.close()
    return drafts, safety


def test_top50_never_auto_send_even_if_b_says_send(forced):
    drafts, _ = forced
    top = drafts[drafts.is_top50]
    assert len(top) > 0
    assert not top.auto_send.any()
    assert top.review_required.all()
    assert top.tone_flags.str.contains("R1 person_required").all()


def test_disputed_invoice_never_auto_send_even_if_b_says_send(forced):
    drafts, safety = forced
    disputed = set(safety[safety.kind == "dispute"].key)
    d = drafts[drafts.invoice_id.isin(disputed)]
    assert len(d) > 0
    assert not d.auto_send.any() and d.review_required.all()
    assert d.review_reason.str.contains("support ticket").all()


def test_escalated_customer_never_auto_send(forced):
    drafts, safety = forced
    esc = set(safety[safety.kind == "escalation"].key)
    d = drafts[drafts.customer_id.isin(esc)]
    assert len(d) > 0 and not d.auto_send.any()
