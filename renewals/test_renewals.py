"""Tests for the Renewal Desk slice. Run: .venv/bin/python -I -m pytest -q tool/renewals"""
import datetime as dt
import sys
from pathlib import Path

import pandas as pd
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import brief  # noqa: E402
import replay  # noqa: E402
import risk  # noqa: E402

AS_OF = dt.date(2026, 10, 31)


@pytest.fixture(scope="module")
def desk():
    return risk.desk(AS_OF)


@pytest.fixture(scope="module")
def rep():
    return replay.run()


def test_bands_follow_thresholds(desk):
    scored = desk[desk.band != "unknown"]
    assert (scored[scored.band == "red"].util < risk.RED_BELOW).all()
    assert ((scored[scored.band == "amber"].util >= risk.RED_BELOW) & (scored[scored.band == "amber"].util < risk.AMBER_BELOW)).all()
    assert (scored[scored.band == "green"].util >= risk.AMBER_BELOW).all()


def test_no_look_ahead_on_usage_and_window(desk):
    # usage month is the last complete month before as_of; renewals fall inside the horizon
    assert (pd.to_datetime(desk.usage_month).dt.date < AS_OF.replace(day=1)).all()
    assert (desk.days_to_renewal > 0).all() and (desk.days_to_renewal <= 90).all()


def test_replay_never_uses_a_future_usage_month(rep):
    assert (pd.to_datetime(rep.usage_month) < pd.to_datetime(rep.as_of).dt.to_period("M").dt.to_timestamp()).all()


def test_red_first_then_arr(desk):
    order = desk.band.map(risk.BAND_ORDER).tolist()
    assert order == sorted(order)


def test_collections_context_reaches_the_brief(desk):
    k = desk[desk.customer_name == "Kingsway Engineering Group"].iloc[0]
    assert k.overdue_n == 2 and k.overdue_amt == 10200
    text = brief.account_block(k.to_dict())
    assert "Collections Desk" in text and "$10,200" in text


def test_only_live_disputes_and_open_escalations(desk):
    # Mercer & Banerjee: INV-25718 disputed, ticket solved, invoice still unpaid -> still a live dispute (Maya's rule)
    m = desk[desk.customer_name == "Mercer & Banerjee LLP"].iloc[0]
    assert m.disputes_n == 1 and m.last_dispute_invoice == "INV-25718"
    assert m.next_step.startswith("Billing dispute still unresolved")
    # Moreau Legal: legal letter is an escalation for the Head of Support, not a billing dispute
    mo = desk[desk.customer_name == "Moreau Legal"].iloc[0]
    assert mo.disputes_n == 0 and mo.escalations_n == 1
    assert "Head of Support" in mo.next_step
    # nobody without a live dispute is told to fix one
    assert not desk[desk.disputes_n == 0].next_step.str.contains("dispute still unresolved").any()


def test_unused_modules_reach_the_brief(desk):
    red = desk[(desk.band == "red") & (desk.disputes_n == 0) & (desk.escalations_n == 0)]
    has_unused = red[(red.uses_retainers == False) | (red.uses_milestones == False) | (red.uses_client_portal == False)]  # noqa: E712
    assert len(has_unused) > 0
    assert has_unused.next_step.str.contains("Offer a session on").all()


def test_red_step_asks_before_cutting_seats(desk):
    red = desk[(desk.band == "red") & (desk.disputes_n == 0) & (desk.escalations_n == 0)]
    assert red.next_step.str.startswith("Adoption call").all()
    assert red.next_step.str.contains("pricing call for you").all()


def test_replay_headline_is_stable(rep):
    # part2/EVAL_PART2.md: every score 60 to 90 days ahead; no green renewal churned; red caught 28 of 35 churns
    assert (rep.days_to_renewal >= 60).all()
    assert rep[(rep.band == "green") & rep.churned].empty
    assert int(rep.churned.sum()) == 35
    assert int((rep.churned & (rep.band == "red")).sum()) == 28


def test_brief_never_says_it_contacted_anyone(desk):
    for m in desk.account_manager.dropna().unique():
        t = brief.brief_for(desk, m, AS_OF).lower()
        assert "we emailed" not in t and "sent to customer" not in t
        assert "\u2014" not in t
