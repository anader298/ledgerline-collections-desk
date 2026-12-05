"""Workstream D tests: tone guard, templates, drafts, AI fallback.

    .venv/bin/python -m pytest tool/tests/test_tone.py -q

Number checks (amounts, dates, counts, word counts) run as DuckDB queries
over the drafts, per the A_HANDOFF hard rule.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import duckdb
import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "collections"))
sys.path.insert(0, str(HERE))
import drafting  # noqa: E402
import tone  # noqa: E402
import tone_cases  # noqa: E402

AS_OF = "2026-10-31"


@pytest.fixture(scope="module")
def con():
    c = drafting.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def built(con):
    old = os.environ.pop("ANTHROPIC_API_KEY", None)
    try:
        drafts, internal, source = drafting.build(AS_OF, con)
    finally:
        if old is not None:
            os.environ["ANTHROPIC_API_KEY"] = old
    dec, _ = drafting.load_decisions(con, AS_OF)
    return drafts, internal, dec


def _q(sql, **frames):
    c = duckdb.connect()
    for k, v in frames.items():
        c.register(k, v)
    return c.execute(sql).fetchall()


# ---------------------------------------------------------------- guard on the test set

@pytest.mark.parametrize("case", tone_cases.cases(), ids=lambda c: c["name"])
def test_bad_drafts_blocked_by_the_right_rule(case):
    flags = tone.check(case["subject"], case["body"], case["ctx"])
    if case["expect"] is None:
        assert flags == [], flags
    else:
        assert any(f.rule.startswith(case["expect"]) for f in flags), (case["expect"], flags)


def test_every_flag_names_its_rule():
    c = [x for x in tone_cases.cases() if x["name"].startswith("old 45-day template filled")][0]
    flags = tone.check(c["subject"], c["body"], c["ctx"])
    assert flags and all(f.rule[:2] in {"T1", "T2", "F1", "F2", "F3", "F4", "S1", "S2", "E1", "C1", "C2", "C3", "P1"}
                         for f in flags)
    labels = " ".join(f.detail for f in flags)
    for word in ("suspension", "collections agency", "costs of collection", "no choice"):
        assert word in labels


def test_old_45_day_template_fails(con):
    o = {x["name"].split(" (")[0]: x for x in tone_cases.originals(con)}
    x = o["original: Final reminder, 45 days past due"]
    assert {"T1 threat", "T2 caps_subject"} <= set(tone.rules_failed(tone.check(x["subject"], x["body"], x["ctx"])))


def test_old_day21_passes_old_courtesy_and_card_macro_fail(con):
    o = {x["name"].split(" (")[0]: x for x in tone_cases.originals(con)}
    d21 = o["original: Second reminder, 21 days past due"]
    assert tone.check(d21["subject"], d21["body"], d21["ctx"]) == []
    for k in ("original: Courtesy reminder, 5 days before due", "original: Card payment failed"):
        rules = tone.rules_failed(tone.check(o[k]["subject"], o[k]["body"], o[k]["ctx"]))
        assert "S1 settings_path" in rules and "S2 stale_billing" in rules, (k, rules)


def test_every_rewritten_template_passes(con):
    gal = drafting.gallery(AS_OF, con)
    assert set(gal.template_id) == {"courtesy", "day7", "day21", "day45", "failed_card",
                                    "payment_received", "post_call", "second_reminder"}
    assert gal.tone_pass.all(), gal[~gal.tone_pass][["template_id", "tone_flags"]]


def test_day45_names_dana_offers_plan_no_threat():
    t = drafting.load_template("day45")
    text = t["subject"] + t["body"]
    assert "Dana Ruiz" in text and "payment plan" in text
    assert tone.check_threat(t["subject"], t["body"], {}) == []


def test_template_files_have_no_em_dash_and_new_settings_path():
    for p in drafting.TEMPLATES.glob("*.md"):
        text = p.read_text()
        assert "\u2014" not in text and "\u2013" not in text, p.name
        assert "Billing > Preferences" not in text
        assert "Settings > Billing\n" not in text and "Settings > Billing." not in text, p.name


# ---------------------------------------------------------------- false positives

def test_firm_named_legal_is_not_a_threat():
    ctx = {"customer_names": ["Okafor Legal"]}
    assert tone.check_threat("Reminder: Ledgerline invoice", "Hi Lucia,\n\nThe invoice for Okafor Legal is open.\n"
                             "Reach me at lucia@okaforlegal.example.\n", ctx) == []


def test_quoted_customer_text_is_not_scanned():
    body = "Hi Marcus,\n\n> We will terminate the contract and call our lawyer.\n\nCollections Desk\n"
    assert tone.check_threat("Paused", body, {}) == []


# ---------------------------------------------------------------- drafts (acceptance)

def test_drafts_only_for_send_and_human_review(built):
    drafts, _, dec = built
    bad = _q("SELECT count(*) FROM drafts d JOIN dec USING (invoice_id) WHERE dec.outcome NOT IN ('send','human_review')",
             drafts=drafts, dec=dec)[0][0]
    assert bad == 0


def test_every_send_and_review_decision_with_a_stage_has_a_draft(built):
    drafts, _, dec = built
    facts = drafting.connect().execute(drafting.INVOICE_FACTS_SQL, {"as_of": AS_OF}).df()
    w = facts.merge(dec[["invoice_id", "outcome"]], on="invoice_id")
    w["template_id"] = [drafting.template_for(r) for r in w.to_dict("records")]
    missing = _q("""SELECT w.invoice_id FROM w LEFT JOIN drafts d USING (invoice_id)
                    WHERE w.outcome IN ('send','human_review') AND w.template_id IS NOT NULL AND d.invoice_id IS NULL""",
                 w=w, drafts=drafts)
    assert missing == []


def test_no_placeholder_and_no_em_dash_in_any_draft(built):
    drafts, internal, _ = built
    for df in (drafts, internal):
        assert _q("SELECT count(*) FROM df WHERE contains(body, '{{') OR contains(subject, '{{') "
                  "OR contains(body, '\u2014')", df=df)[0][0] == 0


def test_amount_and_due_date_equal_invoice_row(built, con):
    drafts, _, _ = built
    inv = con.execute("SELECT invoice_id, amount, due_date FROM core.invoice_state(CAST(? AS DATE))", [AS_OF]).df()
    wrong = _q("""SELECT d.invoice_id FROM drafts d JOIN inv USING (invoice_id)
                  WHERE NOT contains(d.body, format('${:,.2f}', inv.amount))
                     OR NOT contains(d.body, strftime(inv.due_date, '%B %-d, %Y'))""", drafts=drafts, inv=inv)
    assert wrong == []


def test_drafts_go_only_to_active_contacts(built, con):
    drafts, _, _ = built
    ct = con.execute("SELECT lower(email) AS email, status FROM raw.customers_contacts").df()
    bad = _q("""SELECT d.invoice_id FROM drafts d LEFT JOIN ct ON ct.email = lower(d.to_email)
                WHERE ct.status IS DISTINCT FROM 'active'""", drafts=drafts, ct=ct)
    assert bad == []


def test_all_drafts_pass_tone_and_render_with_ai_off(built):
    drafts, internal, _ = built
    assert len(drafts) > 0
    assert _q("SELECT count(*) FROM drafts WHERE NOT tone_pass OR ai_used", drafts=drafts)[0][0] == 0
    assert _q("SELECT count(*) FROM internal WHERE NOT tone_pass", internal=internal)[0][0] == 0


def test_top50_drafts_need_review_and_get_a_call_brief(built):
    drafts, internal, _ = built
    unreviewed = _q("SELECT count(*) FROM drafts WHERE is_top50 AND NOT review_required", drafts=drafts)[0][0]
    assert unreviewed == 0
    no_brief = _q("""SELECT DISTINCT d.customer_id FROM drafts d
                     WHERE d.is_top50 AND d.customer_id NOT IN
                       (SELECT customer_id FROM internal WHERE template_id = 'call_brief')""",
                  drafts=drafts, internal=internal)
    assert no_brief == []


def test_call_brief_readable_in_60_seconds(built):
    _, internal, _ = built
    # 60 seconds at about 250 words a minute
    long = _q("""SELECT customer_name, len(string_split(trim(body), ' ')) AS words FROM internal
                 WHERE template_id = 'call_brief' AND len(string_split(trim(body), ' ')) > 250""", internal=internal)
    assert long == []


def test_dispute_notice_names_invoice_quotes_complaint_says_what_to_fix(built):
    _, internal, _ = built
    rows = _q("""SELECT to_name, cc_name, invoice_ids, body FROM internal WHERE template_id = 'dispute_notice'""",
              internal=internal)
    assert rows
    for to, cc, ids, body in rows:
        assert to == "Marcus Bell" and cc == "Ana Duarte"
        for i in ids.split(", "):
            assert i in body
        assert "\n> " in body and "What needs correcting" in body


def test_stale_contact_bank_customer_routes_to_review(built):
    drafts, _, _ = built
    n = _q("""SELECT count(*) FROM drafts WHERE review_reason LIKE '%check contact%' AND NOT review_required""",
           drafts=drafts)[0][0]
    assert n == 0


# ---------------------------------------------------------------- AI path

def test_ai_draft_that_passes_is_used(con):
    drafts, _, _ = drafting.build(AS_OF, con, ai_provider=lambda f, ids: "Thanks for being with us all this time.")
    assert _q("SELECT bool_and(ai_used) AND bool_and(tone_pass) FROM drafts", drafts=drafts)[0][0]
    assert _q("SELECT count(*) FROM drafts WHERE contains(body, 'Thanks for being with us all this time.')",
              drafts=drafts)[0][0] == len(drafts)


@pytest.mark.parametrize("bad", [
    "We may need to suspend your account if this continues.",
    "Your balance of $99,999.00 is now overdue.",
    "As you know \u2014 we value you.",
    "You can update your card under Settings > Billing.",
])
def test_ai_draft_that_fails_the_guard_falls_back_to_template(con, bad):
    drafts, _, _ = drafting.build(AS_OF, con, ai_provider=lambda f, ids: bad)
    c = duckdb.connect()
    c.register("drafts", drafts)
    assert c.execute("SELECT count(*) FROM drafts WHERE ai_used OR NOT tone_pass OR contains(body, ?)", [bad]).fetchone()[0] == 0
    assert c.execute("SELECT count(*) FROM drafts WHERE ai_note LIKE 'AI draft failed tone guard%'").fetchone()[0] == len(drafts)


def test_llm_off_without_key_or_dpa(monkeypatch):
    import llm
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert llm.status() == (False, "config ai_legal_cleared is not true (waits for Legal's written sign-off)")
    monkeypatch.setattr(llm, "legal_cleared", lambda: True)   # Legal is checked first; then Dana's switch, the key and the DPA
    import queue_data
    monkeypatch.setattr(queue_data, "ai_mode", lambda: "off")
    assert llm.status() == (False, "Dana's AI switch is off")
    monkeypatch.setattr(queue_data, "ai_mode", lambda: "shadow")
    assert llm.status() == (False, "no ANTHROPIC_API_KEY")
    assert llm.personal_sentence({}, ["INV-1"]) is None
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    monkeypatch.delenv("LLM_PROVIDER_DPA_CONFIRMED", raising=False)
    assert llm.status()[0] is False
    assert llm.model() == os.environ.get("LEDGERLINE_MODEL", "claude-sonnet-5-5")
