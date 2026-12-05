"""Workstream B acceptance tests (as of 2026-10-31). Run: .venv/bin/python -m pytest tool/tests/test_engine.py"""
import datetime as dt
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import core_views  # noqa: E402
import engine  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
NAMED_DISPUTES = ["INV-25539", "INV-25662", "INV-25711", "INV-25712", "INV-25718", "INV-25730", "INV-25750",
                  "INV-25757", "INV-25764", "INV-25765", "INV-25787", "INV-25811", "INV-25822", "INV-25834"]
SAME_PAYER_SAME_AMOUNT = ["INV-25784", "INV-25806", "INV-25951", "INV-25845", "INV-25867", "INV-25469"]
EMPTY_LOG = pd.DataFrame({"ts": pd.Series(dtype=str), "invoice_id": pd.Series(dtype=str),
                          "action": pd.Series(dtype=str), "user": pd.Series(dtype=str), "note": pd.Series(dtype=str)})


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    c = engine.load_config()
    c["sends_enabled"] = True
    return c


@pytest.fixture(scope="module", params=[ts.EVAL_MODE, "rules"])
def dec(request, con, cfg):
    sig = ts.ticket_signals(AS_OF, con, mode=request.param, cfg=cfg)
    return engine.decide(AS_OF, con, cfg, signals=sig, alog=EMPTY_LOG)


def q(df, sql):
    m = duckdb.connect()
    m.register("d", df)
    return m.execute(sql).fetchall()


def outcome(dec, inv):
    return dict(zip(dec.invoice_id, dec.outcome))[inv]


def test_one_decision_per_unpaid_invoice(dec):
    assert q(dec, "SELECT count(*), count(DISTINCT invoice_id), sum(amount) FROM d") == [(117, 117, 1430632.0)]


def test_contract_columns(dec):
    for c in engine.CONTRACT + ["hold_owner", "hold_age_days", "escalate_on", "queue", "needs_click"]:
        assert c in dec.columns, c
    assert set(dec.outcome) <= {"send", "hold", "human_review", "escalate", "no_action"}


def test_every_decision_has_policy_quote_and_rule(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE coalesce(policy_quote, '') = '' OR coalesce(rule_id, '') = ''") == [(0,)]


# T881039 (INV-25834) was created at 09:04 on 31 Oct: the 08:00 run that morning cannot see it (review F
# morning cut-off), so it is held from the 1 Nov run on.
# Likewise PAY-65808 (Yardley & Duarte, INV-25867) was received on 31 Oct: held from the 1 Nov run.
AFTER_CUTOFF = {"INV-25834": AS_OF + dt.timedelta(days=1), "INV-25867": AS_OF + dt.timedelta(days=1)}


def test_no_named_dispute_is_sent(dec, con, cfg):
    for inv in NAMED_DISPUTES:
        if inv in AFTER_CUTOFF:
            assert outcome(dec, inv) == "send", inv  # the honest consequence of an 08:00 run
            d = AFTER_CUTOFF[inv]
            nxt = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode="rules", cfg=cfg), alog=EMPTY_LOG)
            assert outcome(nxt, inv) in ("hold", "escalate"), inv
            continue
        assert outcome(dec, inv) in ("hold", "escalate"), inv


def test_morning_cutoff_hides_same_day_receipts_and_tickets(con, cfg):
    """Review F: the run for day D sees receipts received before D and tickets created before 08:00 on D."""
    m = duckdb.connect()
    for d in (dt.date(2026, 10, 17), dt.date(2026, 10, 30), AS_OF):
        sig = ts.ticket_signals(d, con, mode="rules", cfg=cfg)
        cands, blocks, _ = engine.payment_evidence(d, con)
        m.register("c", cands)
        assert m.execute("SELECT count(*) FROM c WHERE CAST(received_date AS DATE) >= ?", [d]).fetchall() == [(0,)]
        f = engine.build_facts(d, con, cfg, sig, cands, blocks, EMPTY_LOG)
        m.register("sig", sig)
        late = [r[0] for r in m.execute("""SELECT ticket_id FROM sig WHERE CAST(created_at AS DATE) = ?
                                           AND CAST(created_at AS TIMESTAMP) >= CAST(? AS DATE) + INTERVAL 8 HOUR""",
                                        [d, d]).fetchall()]
        for t in late:  # a ticket created after 08:00 never appears in that day's evidence
            assert f.execute("SELECT count(*) FROM f WHERE concat_ws(',', dispute_tickets, escalation_tickets, claim_tickets, "
                             "unclear_tickets, account_dispute_tickets) LIKE '%' || ? || '%'", [t]).fetchone()[0] == 0, (d, t)
    # the receipt received on 31 Oct (Yardley & Duarte, PAY-65808) holds nothing on 31 Oct and holds the customer on 1 Nov
    today = engine.decide(AS_OF, con, cfg, signals=ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg), alog=EMPTY_LOG)
    assert not today[today.customer_id == "C1346"].evidence_ids.str.contains("PAY-65808").any()


def test_mercer_dispute_plus_termination_escalates(dec):
    assert outcome(dec, "INV-25718") == "escalate"


@pytest.mark.parametrize("inv", ["INV-25787", "INV-25712", "INV-25730", "INV-25834"])
def test_dispute_holds_including_how_to_tagged(dec, inv, con, cfg):
    # INV-25712 and INV-25834 sit on tickets tagged How-to: category must never release a hold
    if inv in AFTER_CUTOFF:  # ticket created after 08:00 on 31 Oct: held from the next run
        d = AFTER_CUTOFF[inv]
        dec = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode="rules", cfg=cfg), alog=EMPTY_LOG)
    assert outcome(dec, inv) == "hold"
    assert dec.set_index("invoice_id").loc[inv, "rule_id"] == "HOLD_DISPUTE"


def test_same_payer_same_amount_receipts_hold(dec, con, cfg):
    for inv in SAME_PAYER_SAME_AMOUNT + ["INV-25852"]:
        if inv in AFTER_CUTOFF:
            d = AFTER_CUTOFF[inv]
            nxt = engine.decide(d, con, cfg, signals=ts.ticket_signals(d, con, mode="rules", cfg=cfg), alog=EMPTY_LOG)
            assert outcome(nxt, inv) == "hold", inv
            continue
        assert outcome(dec, inv) == "hold", inv


def test_no_top50_send(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE is_top50 AND outcome = 'send'") == [(0,)]


def test_top50_never_in_marcus_queue_except_match_confirm(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE is_top50 AND queue = 'marcus' AND rule_id <> 'HOLD_POSSIBLE_PAYMENT'") == [(0,)]


@pytest.mark.parametrize("ticket", ["T880019", "T880519", "T880514"])
def test_escalation_ticket_customers_escalate(con, dec, ticket):
    cust = con.execute("SELECT customer_id FROM raw.support_tickets WHERE ticket_id = ?", [ticket]).fetchone()[0]
    rows = dec[dec.customer_id == cust]
    assert len(rows) and set(rows.outcome) == {"escalate"}, (ticket, rows[["invoice_id", "outcome"]])


def test_card_near_writeoff_escalates(dec):
    assert outcome(dec, "INV-25433") == "escalate"


def test_holds_have_owner_age_and_way_out(dec):
    assert q(dec, """SELECT count(*) FROM d WHERE outcome = 'hold'
                     AND (hold_owner IS NULL OR hold_age_days IS NULL OR coalesce(release_condition, '') = '')""") == [(0,)]
    assert q(dec, "SELECT count(*) FROM d WHERE rule_id = 'HOLD_DISPUTE' AND (escalate_on IS NULL OR am_ask IS NULL)") == [(0,)]


def test_old_holds_go_to_dana(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE outcome = 'hold' AND hold_age_days >= 14 "
                  "AND rule_id NOT IN ('HOLD_CARD_RETRY_WINDOW', 'HOLD_SENDS_PAUSED') AND queue <> 'dana'") == [(0,)]


def test_supervised_mode_every_send_needs_a_click(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE outcome = 'send' AND NOT needs_click") == [(0,)]


def test_off_switch_turns_sends_into_holds(con, cfg):
    c = dict(cfg, sends_enabled=False)
    d = engine.decide(AS_OF, con, c, signals=ts.ticket_signals(AS_OF, con, cfg=c), alog=EMPTY_LOG)
    assert q(d, "SELECT count(*) FROM d WHERE outcome = 'send'") == [(0,)]
    assert q(d, "SELECT count(*) FROM d WHERE rule_id = 'HOLD_SENDS_PAUSED'")[0][0] > 0


def test_reason_is_plain_sentence(dec):
    assert q(dec, "SELECT count(*) FROM d WHERE reason LIKE '%{%' OR reason LIKE '%00:00:00%' OR reason LIKE '%_ID%'") == [(0,)]
    assert q(dec, "SELECT count(*) FROM d WHERE reason LIKE '%' || chr(8212) || '%' OR policy_quote LIKE '%' || chr(8212) || '%'") == [(0,)]


def test_policy_quotes_are_verbatim(con):
    for r in engine.load_rules():
        text = engine.policy_text(r["policy_source"], con)
        for frag in r["policy_quote"]:
            assert frag in text, (r["rule_id"], frag)
        if r.get("decision_quote"):
            dtext = engine.policy_text(r["decision_source"], con)
            for frag in r["decision_quote"]:
                assert frag in dtext, (r["rule_id"], frag)


def test_solved_ticket_does_not_release_but_action_log_does(con, cfg):
    # T880886 (INV-25787) is solved; still held. A hold_released row after the ticket releases it.
    log = pd.DataFrame([{"ts": "2026-10-30T09:00:00", "invoice_id": "INV-25787", "action": "hold_released",
                         "user": "Nadia Upton", "note": "Finance confirmed corrected invoice"}])
    sig = ts.ticket_signals(AS_OF, con, cfg=cfg)
    held = engine.decide(AS_OF, con, cfg, signals=sig, alog=EMPTY_LOG)
    released = engine.decide(AS_OF, con, cfg, signals=sig, alog=log)
    assert outcome(held, "INV-25787") == "hold"
    assert released.set_index("invoice_id").loc["INV-25787", "rule_id"] != "HOLD_DISPUTE"


def test_logged_reminder_is_not_repeated_and_call_follows(con, cfg):
    sig = ts.ticket_signals(AS_OF, con, cfg=cfg)
    base = engine.decide(AS_OF, con, cfg, signals=sig, alog=EMPTY_LOG)
    inv = base[(base.rule_id == "SEND_STAGE_7")].invoice_id.iloc[0]
    recent = pd.DataFrame([{"ts": "2026-10-30T09:00:00", "invoice_id": inv, "action": "approved", "user": "Marcus Bell", "note": ""}])
    old = pd.DataFrame([{"ts": "2026-10-10T09:00:00", "invoice_id": inv, "action": "approved", "user": "Marcus Bell", "note": ""}])
    assert engine.decide(AS_OF, con, cfg, signals=sig, alog=recent).set_index("invoice_id").loc[inv, "rule_id"] == "NO_ACTION_WAITING"
    r = engine.decide(AS_OF, con, cfg, signals=sig, alog=old).set_index("invoice_id").loc[inv]
    # COO call routing: who gets the call depends on the amount (and the account's holds for the email)
    want = ("REVIEW_CALL_DANA" if r.amount >= cfg["call_to_dana_min_amount"] else
            ("SEND_SECOND_REMINDER", "REVIEW_CALL_PAYMENT_PLAN") if r.amount < cfg["call_to_email_below_amount"]
            else "REVIEW_CALL_PAYMENT_PLAN")
    assert r.rule_id in (want if isinstance(want, tuple) else (want,)), (inv, r.amount, r.rule_id)


def test_card_retry_window_is_silent(con, cfg):
    # On 2026-08-12 INV-25708 (card, issued 2026-08-09, retries until 2026-08-16) is inside the retry window.
    d = engine.decide("2026-08-12", con, cfg, alog=EMPTY_LOG)
    assert d.set_index("invoice_id").loc["INV-25708", "rule_id"] == "HOLD_CARD_RETRY_WINDOW"


def test_earlier_as_of_runs():
    d = engine.decide("2026-09-15", alog=EMPTY_LOG)
    assert len(d) and set(d.as_of) == {dt.date(2026, 9, 15)}


# ---------------------------------------------------------------- ticket signals
def test_cache_covers_scope_with_verbatim_quotes(con):
    rows = [json.loads(l) for l in ts.CACHE.read_text().splitlines() if l.strip()]
    scope = {r[0] for r in con.execute(ts.CACHE_SCOPE_SQL).fetchall()}
    assert {r["ticket_id"] for r in rows} == scope
    text = dict(con.execute("SELECT ticket_id, subject || ' ' || body FROM core.tickets('2026-10-31')").fetchall())
    for r in rows:
        assert r["method"] == "llm_cached_build_time"
        assert r["signal"] in ts.SIGNALS
        assert r["evidence_quote"] in text[r["ticket_id"]], r["ticket_id"]


def test_named_invoice_never_unrelated(con, cfg):
    for mode in (ts.EVAL_MODE, "rules"):
        s = ts.ticket_signals(AS_OF, con, mode=mode, cfg=cfg)
        assert q(s, "SELECT count(*) FROM d WHERE invoice_ids_mentioned <> '' AND signal = 'unrelated'") == [(0,)], mode


def test_category_is_not_used():
    lab = ts.rule_label("Seat count is wrong", "INV-25712 bills us for 24 users. We have 17. Reissue it with the right number and we'll pay, not before.")
    assert lab["signal"] == "dispute" and lab["invoice_id"] == "INV-25712" and lab["confidence"] >= 0.6


def test_rules_separate_own_client_invoices():
    lab = ts.rule_label("help", "One of our clients paid invoice 2214 by card through the portal, and then their AP team sent a transfer.")
    assert lab["signal"] == "unrelated"
    assert ts.rule_label("x", "I've opened a chargeback on both payments.")["signal"] == "escalation"


def test_live_reader_refuses_without_dpa(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER_DPA_CONFIRMED", raising=False)
    with pytest.raises(RuntimeError):
        ts.ClaudeReader()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "x")
    assert ts.pick_reader("auto") is None and ts.pick_reader("live") is None   # one gate (review I, B1)
    assert isinstance(ts.pick_reader(ts.EVAL_MODE), ts.CachedReader)
    assert ts.pick_reader("rules") is None


def test_day21_and_day45_stages_fire_on_other_days():
    # On 2026-10-31 every bank-transfer invoice 21+ days late is held (dispute or receipt); the stages still work.
    d = engine.decide("2026-09-15", alog=EMPTY_LOG)
    got = dict(q(d, "SELECT rule_id, count(*) FROM d WHERE rule_id IN ('SEND_STAGE_21', 'SEND_STAGE_45') GROUP BY 1"))
    assert got.get("SEND_STAGE_21", 0) > 0 and got.get("SEND_STAGE_45", 0) > 0


# ---------------------------------------------------------------- review B (2026-12-04): rules-only mode goes live
# AI stays off until Legal confirms the DPA, so these run with ticket_reader = rules.
SEVEN = {  # invoice: (ticket, last day the old rules-only reader sent a reminder the cached LLM labels did not)
    "INV-25528": ("T880334", "2026-09-13"), "INV-25537": ("T880010", "2026-08-15"),
    "INV-25573": ("T880588", "2026-09-17"), "INV-25574": ("T880050", "2026-08-20"),
    "INV-25885": ("T880631", "2026-10-26"), "INV-25887": ("T880721", "2026-10-17"),
    "INV-25895": ("T880820", "2026-10-20"),
}
WEEKLY = [dt.date(2026, 7, 1) + dt.timedelta(days=7 * k) for k in range(18)] + [AS_OF]


def rules_cfg(cfg, fallback=True, **kw):
    return dict(cfg, rules_unclassified_review=fallback, **kw)


def decide_rules(con, cfg, day, fallback=True, **kw):
    c = rules_cfg(cfg, fallback, **kw)
    return engine.decide(day, con, c, signals=ts.ticket_signals(day, con, mode="rules", cfg=c), alog=EMPTY_LOG)


@pytest.fixture(scope="module")
def weekly_rules(con, cfg):
    return {d: decide_rules(con, cfg, d) for d in WEEKLY}


def test_unclassified_label_sits_in_review_band(con, cfg):
    text = dict(con.execute("SELECT ticket_id, subject || '\n' || body FROM raw.support_tickets").fetchall())
    for inv, (tid, _) in SEVEN.items():
        subj, body = text[tid].split("\n", 1)
        lab = ts.rule_label(subj, body)
        assert lab["signal"] == "unclassified", (inv, tid, lab)
        assert cfg["review_min_confidence"] <= lab["confidence"] < cfg["hold_min_confidence"]
        assert lab["evidence_quote"] in f"{subj} {body}", (tid, lab["evidence_quote"])


@pytest.mark.parametrize("inv", sorted(SEVEN))
def test_rules_fallback_puts_the_seven_in_front_of_a_person(con, cfg, inv):
    tid, day = SEVEN[inv]
    before = decide_rules(con, cfg, day, fallback=False).set_index("invoice_id").loc[inv]
    after = decide_rules(con, cfg, day, fallback=True).set_index("invoice_id").loc[inv]
    assert before.outcome == "send", (inv, before.rule_id)          # the miss, reproduced
    # COO 2026-12-04: a vague ticket pauses the whole account until Marcus marks it read
    assert after.outcome == "hold" and after.rule_id == "HOLD_TICKET_UNREAD", (inv, after.rule_id)
    assert tid in after.evidence_ids and after.queue in ("marcus", "dana")


def test_own_client_money_talk_stays_unrelated():
    assert ts.rule_label("Re:", "credit note question. client overpaid by 180, want to leave it as credit.")["signal"] == "unrelated"
    assert ts.rule_label("Issue", "Getting a 500 error whenever I try to apply a credit note to an open invoice.")["signal"] == "unrelated"


def test_unread_vague_ticket_never_expires_and_goes_to_dana(con, cfg):
    # Review 2026-12-04: T880010 (Holloway, 2026-07-01) used to stop pausing the account after 45 days, so on
    # 2026-08-16 the engine sent SEND_STAGE_7 while the ticket was still unread. COO: paused "until someone has
    # read them". Unread for 14 days, the hold goes to Dana under the usual hold escalation.
    r = decide_rules(con, cfg, "2026-08-16").set_index("invoice_id").loc["INV-25537"]
    assert r.outcome == "hold" and r.rule_id == "HOLD_TICKET_UNREAD", r.rule_id
    assert "T880010" in r.evidence_ids and "T880010" in r.unread_tickets
    assert str(r.hold_since) == "2026-07-01" and bool(r.hold_escalated_to_vp) and r.queue == "dana"
    # once read, the account resumes and the overdue reminder goes
    read = pd.DataFrame([("2026-07-02T09:00:00", None, "ticket_read", "Marcus Bell", None, "ticket:T880010")],
                        columns=["ts", "invoice_id", "action", "user", "note", "item_key"])
    c = rules_cfg(cfg)
    after = engine.decide("2026-08-16", con, c, signals=ts.ticket_signals("2026-08-16", con, mode="rules", cfg=c),
                          alog=read).set_index("invoice_id").loc["INV-25537"]
    assert after.rule_id == "SEND_STAGE_7", after.rule_id


def test_vague_ticket_escalates_after_14_days_not_before(con, cfg):
    # same ticket (dated 1 Jul): 13 days unread stays with Marcus, from day 14 it is Dana's (hold_escalate_after_days)
    for day, to_dana in (("2026-07-14", False), ("2026-07-15", True)):
        r = decide_rules(con, cfg, day).set_index("invoice_id").loc["INV-25537"]
        assert r.rule_id == "HOLD_TICKET_UNREAD", (day, r.rule_id)
        assert bool(r.hold_escalated_to_vp) == to_dana and r.queue == ("dana" if to_dana else "marcus"), (day, r.queue)


# acceptance cases from collections_policy.md, every week Jul to Oct plus 2026-10-31, rules only
def test_no_top50_ever_sent_unreviewed(weekly_rules, con, cfg):
    for d, dec in weekly_rules.items():
        assert q(dec, "SELECT count(*) FROM d WHERE is_top50 AND (outcome = 'send' OR auto_send_ok)") == [(0,)], d
    auto = decide_rules(con, cfg, AS_OF, send_mode="auto")
    assert q(auto, "SELECT count(*) FROM d WHERE is_top50 AND (outcome = 'send' OR auto_send_ok)") == [(0,)]
    assert q(auto, "SELECT count(*) FROM d WHERE is_top50 AND rule_id = 'REVIEW_TOP50'")[0][0] > 0


def test_no_dispute_chased_any_week(weekly_rules, con, cfg):
    for d, dec in weekly_rules.items():
        sig = ts.ticket_signals(d, con, mode="rules", cfg=rules_cfg(cfg))
        m = duckdb.connect()
        # morning cut-off: a ticket counts from the first 08:00 run after it was created
        m.register("s", sig[sig.created_at < pd.Timestamp(d) + pd.Timedelta(hours=8)]
                   [["ticket_id", "customer_id", "invoice_id", "signal", "confidence", "status_asof"]])
        m.register("d", dec)
        bad = m.execute("""SELECT d.invoice_id, s.ticket_id, s.status_asof FROM d JOIN s
                           ON s.invoice_id = d.invoice_id AND s.customer_id = d.customer_id
                           WHERE s.signal = 'dispute' AND s.confidence >= $h AND d.outcome = 'send'""",
                        dict(h=cfg["hold_min_confidence"])).fetchall()
        assert bad == [], (d, bad)


def test_how_to_and_solved_disputes_held_every_week(weekly_rules, con):
    # first 08:00 run after the ticket (morning cut-off)
    tick = dict(con.execute("""SELECT unnest(invoice_ids_mentioned), min(CAST(created_at - INTERVAL 8 HOUR AS DATE) + 1)
                               FROM core.tickets('2026-10-31') WHERE category = 'How-to' OR status_asof = 'solved'
                               GROUP BY 1""").fetchall())
    for inv in ("INV-25712", "INV-25834", "INV-25787"):
        assert inv in tick
        for d, dec in weekly_rules.items():
            if d >= tick[inv] and inv in set(dec.invoice_id):
                assert outcome(dec, inv) in ("hold", "escalate"), (inv, d)


def test_kingsway_paid_but_unmatched_held(con, cfg, monkeypatch):
    dec = decide_rules(con, cfg, AS_OF).set_index("invoice_id")
    assert dec.loc["INV-25469", "rule_id"] == "HOLD_POSSIBLE_PAYMENT"
    assert "PAY-65805" in dec.loc["INV-25469", "evidence_ids"]
    monkeypatch.setitem(sys.modules, "matching", None)  # C's matcher missing: the stub must still hold it
    stub = decide_rules(con, cfg, AS_OF)
    assert set(stub.payment_source) == {"stub"}
    assert stub.set_index("invoice_id").loc["INV-25469", "outcome"] == "hold"


def test_no_paid_but_unmatched_invoice_chased_any_week(weekly_rules, con):
    for d, dec in weekly_rules.items():
        import matching
        c = matching.match_candidates(d, con)
        c = c[(c.band != "none") & (pd.to_datetime(c.received_date) < pd.Timestamp(d))]  # morning cut-off: receipts before d
        held = set(c.invoice_id) | set(dec[dec.customer_id.isin(c.customer_id)].invoice_id)
        assert not (held & set(dec[dec.outcome == "send"].invoice_id)), d


def test_failed_cards_quiet_during_retry_every_day(con, cfg):
    days = [dt.date(2026, 8, 1) + dt.timedelta(days=k) for k in range(0, 92, 3)]
    for d in days:
        dec = decide_rules(con, cfg, d)
        inv = core_views.invoice_state(d, con)[["invoice_id", "card_retry_until"]]
        m = duckdb.connect()
        m.register("d", dec)
        m.register("i", inv)
        assert m.execute("""SELECT count(*) FROM d JOIN i USING (invoice_id)
                            WHERE i.card_retry_until IS NOT NULL AND CAST($d AS DATE) <= CAST(i.card_retry_until AS DATE)
                              AND d.outcome IN ('send', 'human_review')""", dict(d=d)).fetchone() == (0,), d
        assert m.execute("""SELECT count(*) FROM d JOIN i USING (invoice_id)
                            WHERE d.rule_id = 'SEND_FAILED_CARD' AND CAST($d AS DATE) <= CAST(i.card_retry_until AS DATE)""",
                         dict(d=d)).fetchone() == (0,), d


# look-ahead: nothing dated after as_of changes a decision
def test_future_tickets_and_log_rows_are_ignored(con, cfg):
    day = dt.date(2026, 9, 15)
    c = rules_cfg(cfg)
    now = engine.decide(day, con, c, signals=ts.ticket_signals(day, con, mode="rules", cfg=c), alog=EMPTY_LOG)
    future_sig = ts.ticket_signals(dt.date(2026, 10, 31), con, mode="rules", cfg=c)
    assert (pd.to_datetime(future_sig.created_at).dt.date > day).any()
    future_log = pd.DataFrame([{"ts": "2026-10-01T09:00:00", "invoice_id": i, "action": a, "user": "x", "note": ""}
                               for i in now.invoice_id for a in ("hold_released", "approved")])
    later = engine.decide(day, con, c, signals=future_sig, alog=future_log)
    a = now.set_index("invoice_id")[["outcome", "rule_id"]].sort_index()
    b = later.set_index("invoice_id")[["outcome", "rule_id"]].sort_index()
    pd.testing.assert_frame_equal(a, b)


def test_evidence_dated_on_or_before_as_of(weekly_rules, con):
    tdate = dict(con.execute("SELECT ticket_id, CAST(created_at AS DATE) FROM raw.support_tickets").fetchall())
    pdate = dict(con.execute("SELECT payment_id, received_date FROM raw.finance_payments").fetchall())
    for d, dec in weekly_rules.items():
        for ev in dec.evidence_ids.dropna():
            for x in filter(None, ev.split(",")):
                when = tdate.get(x) or pdate.get(x)
                assert when is not None and pd.Timestamp(when).date() <= d, (d, x, when)


def test_review_items_do_not_repeat_after_the_send_is_logged(con, cfg):
    tid, day = SEVEN["INV-25885"]
    c = rules_cfg(cfg)
    sig = ts.ticket_signals(day, con, mode="rules", cfg=c)
    first = engine.decide(day, con, c, signals=sig, alog=EMPTY_LOG).set_index("invoice_id").loc["INV-25885"]
    assert first.rule_id == "HOLD_TICKET_UNREAD"
    read = pd.DataFrame([{"ts": f"{day}T09:00:00", "invoice_id": None, "action": "ticket_read", "user": "Marcus Bell",
                          "note": "", "item_key": f"ticket:{tid}"}])
    after_read = engine.decide(day, con, c, signals=sig, alog=read).set_index("invoice_id").loc["INV-25885"]
    assert after_read.outcome == "send", after_read.rule_id
    log = pd.concat([read, pd.DataFrame([{"ts": f"{day}T10:00:00", "invoice_id": "INV-25885", "action": "approved",
                                          "user": "Marcus Bell", "note": "", "item_key": "send:INV-25885"}])])
    nxt = (dt.date.fromisoformat(day) + dt.timedelta(days=1))
    again = engine.decide(nxt, con, c, signals=ts.ticket_signals(nxt, con, mode="rules", cfg=c), alog=log)
    assert again.set_index("invoice_id").loc["INV-25885", "rule_id"] == "NO_ACTION_WAITING"
