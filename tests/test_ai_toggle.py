"""AI ticket reader switch (COO and Maya, 4 Dec 2026; review I fixes).

Legal's written sign-off (config ai_legal_cleared) is the condition and Dana owns the switch: Off (default), Shadow
(label and quote beside the rules decision, nothing changes) or Holds live (add-only holds from Claude's saved
labels). It is the ONLY route for AI into a decision (review I, B1). A checker confirms the quote is verbatim and the
account matches; a failed read gets one retry, then goes to Marcus as "AI read failed check" with no hold. Holds come
only from live tickets (open, or solved in the last 14 days) on invoices past due or due within 7 days, and sit in
Marcus's lane. Judgments are labelled examples (state/ai_judgments.db) that the reader never reads; they expire
after ai_example_retention_days or when the ticket leaves the export, and are scrubbed everywhere.
Uses a scratch action log and state folder; never touches tool/state or tool/outbox. Never sends email and never
calls an API (every client is mocked).
"""
import datetime as dt
import json
import sys
import types
from pathlib import Path

import pandas as pd
import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import ai_reader as air  # noqa: E402
import core_views  # noqa: E402
import engine  # noqa: E402
import llm  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402
import ticket_signals as ts  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
DAY = dt.date(2026, 8, 10)     # a morning on which Holds live adds holds from live tickets
DANA, MARCUS, RAVI = "Dana Ruiz", "Marcus Bell", "Ravi Quill"
# on 10 Aug, every earlier ticket read the day before: Holds live adds these (ticket solved 31 Jul and 10 Aug)
ADDED = {"INV-25528": "T880334", "INV-25589": "T880272", "INV-25590": "T880272"}
STALE = {"INV-26023": "T880413", "INV-26053": "T880675"}   # 31 Oct: solved in Aug and Sep, invoices not yet due


@pytest.fixture(scope="module")
def con():
    c = core_views.connect()
    yield c
    c.close()


@pytest.fixture(scope="module")
def cfg():
    return engine.load_config()


def _read_log(tix, day):
    t = tix[tix.created_at.dt.date < day]
    return pd.DataFrame({"ts": f"{day - dt.timedelta(days=1)}T09:00:00", "invoice_id": None, "action": "ticket_read",
                         "user": MARCUS, "note": None, "item_key": "ticket:" + t.ticket_id})


@pytest.fixture(scope="module")
def tix(con):
    return core_views.tickets(DAY, con)


@pytest.fixture(scope="module")
def sig(con, cfg):
    return ts.ticket_signals(DAY, con, mode="rules", cfg=cfg)


@pytest.fixture(scope="module")
def read_log(tix):
    return _read_log(tix, DAY)


@pytest.fixture(scope="module")
def rules_and_ai(con, cfg, sig, read_log):
    rules = engine.decide(DAY, con, cfg, signals=sig, alog=read_log, ai_reader=False)
    ai = engine.decide(DAY, con, cfg, signals=sig, alog=read_log, ai_reader=True)
    return rules, ai


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    monkeypatch.setattr(air, "IGNORED_LOG", tmp_path / "ai_reader_ignored.jsonl")
    return tmp_path


@pytest.fixture
def cleared(scratch, monkeypatch):
    """Legal has signed off (config ai_legal_cleared: true), in this test only."""
    real = q._cfg()
    monkeypatch.setattr(q, "_cfg", lambda: dict(real, ai_legal_cleared=True))
    return scratch


class _Boom:
    """Stands in for every model client: counts constructions and refuses."""
    calls = 0

    def __init__(self, *a, **k):
        type(self).calls += 1
        raise AssertionError("no live call allowed")


@pytest.fixture
def no_model(monkeypatch):
    _Boom.calls = 0
    monkeypatch.setattr(ts, "ClaudeReader", _Boom)
    monkeypatch.setitem(sys.modules, "anthropic", types.SimpleNamespace(Anthropic=_Boom))
    return _Boom


def _key(df):
    return df[["invoice_id", "outcome", "rule_id"]].sort_values("invoice_id").reset_index(drop=True)


# ================================================================ B1: one gate
def test_old_ai_routes_cannot_change_a_decision_without_legal(scratch, con, cfg, no_model, monkeypatch):
    """Every old switch at once: COLLECTIONS_AI, config ticket_reader auto, an API key with the DPA flag, a stored
    "live" choice. With ai_legal_cleared false, 0 decisions change on 31 Oct and no model is asked."""
    monkeypatch.setenv("COLLECTIONS_AI", "cached")
    monkeypatch.setattr(q, "AI_MODE", "cached")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    (scratch / "ai_reader.json").write_text(json.dumps({"mode": "live", "by": DANA}))
    old = dict(cfg, ticket_reader="auto")
    monkeypatch.setattr(engine, "load_config", lambda *a, **k: dict(old))
    empty = engine.action_log(AS_OF)
    rules = engine.decide(AS_OF, con, cfg, signals=ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg), alog=empty)
    # every path that used to pick the AI reader by default
    assert set(ts.ticket_signals(AS_OF, con, cfg=old).reader) == {"rules_only"}
    for m in ("auto", "cached", "live", None):
        assert ts.pick_reader(m) is None
        assert set(ts.ticket_signals(AS_OF, con, mode=m, cfg=old).reader) == {"rules_only"}
    for name, dec in (("decide default", engine.decide(AS_OF, con, old, alog=empty)),
                      ("decide ticket_mode auto", engine.decide(AS_OF, con, old, alog=empty, ticket_mode="auto")),
                      ("decisions_for", engine.decisions_for(AS_OF)),
                      ("queue_data.load", q.load(AS_OF).decisions)):
        pd.testing.assert_frame_equal(_key(dec), _key(rules), obj=name)
    sends = rules[rules.outcome == "send"][["invoice_id"]]
    rc = engine.release_check(AS_OF, sends, con, old, alog=empty, ticket_mode="auto")
    rr = engine.release_check(AS_OF, sends, con, cfg, alog=empty, ticket_mode="rules")
    pd.testing.assert_frame_equal(rc.sort_values("invoice_id").reset_index(drop=True),
                                  rr.sort_values("invoice_id").reset_index(drop=True))
    assert q.ai_mode() == "off" and not llm.enabled()
    assert no_model.calls == 0


def test_the_evaluation_and_the_engine_are_rules_only_by_default():
    import inspect  # noqa: PLC0415
    assert inspect.signature(engine.decide).parameters["ai_reader"].default is False
    assert inspect.signature(engine.release_check).parameters["ai_reader"].default is False
    src = (TOOL / "eval" / "run_eval.py").read_text()
    assert src.count("ai_reader=False") >= 6 and '"tool_ai": "eval_cached"' in src


def test_legal_withdrawn_resets_the_stored_choice(cleared, monkeypatch):
    q.set_ai_mode("live", DANA, AS_OF)
    assert q.ai_mode() == "live"
    real = q._cfg()
    monkeypatch.setattr(q, "_cfg", lambda: dict(real, ai_legal_cleared=False))
    assert q.ai_mode() == "off"
    assert json.loads(q.ai_switch_file().read_text())["mode"] == "off"
    monkeypatch.setattr(q, "_cfg", lambda: dict(real, ai_legal_cleared=True))
    assert q.ai_mode() == "off"                         # a new sign-off starts from Off; Dana must act again
    a = q.actions()
    assert list(a.action) == ["ai_reader_live", "ai_reader_off"]
    assert a.user.iloc[-1] == "system (Legal sign-off not in config)"


# ================================================================ the switch
def test_default_is_off_and_legal_not_cleared(scratch, cfg):
    assert cfg["ai_legal_cleared"] is False
    assert not air.legal_cleared(cfg) and air.mode(cfg, q.ai_switch_file()) == "off"
    assert q.ai_mode() == "off"
    assert air.legal_cleared({"ai_legal_cleared": "true"}) is False   # only a literal true counts


def test_nobody_can_flip_it_without_legal_not_even_dana(scratch):
    for who in (DANA, MARCUS):
        for m in ("shadow", "live"):
            with pytest.raises(ValueError, match="waits for Legal's written sign-off"):
                q.set_ai_mode(m, who, AS_OF)
    assert q.ai_mode() == "off" and not (scratch / "ai_reader.json").exists()
    assert not len(q.actions())


def test_a_saved_mode_is_ignored_until_legal_clears(tmp_path):
    p = tmp_path / "ai_reader.json"
    p.write_text('{"mode": "live"}')
    assert air.mode({"ai_legal_cleared": False}, p) == "off"
    assert air.mode({"ai_legal_cleared": True}, p) == "live"
    p.write_text("not json")
    assert air.mode({"ai_legal_cleared": True}, p) == "off"   # unreadable: fail safe


def test_only_dana_flips_it_once_cleared_and_it_is_persisted_and_logged(cleared):
    for who in (MARCUS, RAVI, "Dana", "dana", "Dana R", "", None, "Danaher Smith"):
        with pytest.raises(ValueError, match="only Dana Ruiz"):
            q.set_ai_mode("live", who, AS_OF)
    with pytest.raises(ValueError, match="unknown"):
        q.set_ai_mode("on", DANA, AS_OF)
    q.set_ai_mode("shadow", DANA, AS_OF)
    q.set_ai_mode("live", "  dana ruiz ", AS_OF)          # her full name, any case and spacing
    assert q.ai_mode() == "live"
    saved = json.loads((cleared / "ai_reader.json").read_text())
    assert saved["mode"] == "live" and saved["by"] == DANA
    a = q.actions()
    a = a[a.item_key == "setting:ai_reader"]
    assert list(a.action) == ["ai_reader_shadow", "ai_reader_live"] and set(a.user) == {DANA}
    assert list(a.note) == ["AI ticket reader: off -> shadow", "AI ticket reader: shadow -> live"]


# ================================================================ add-only holds from live tickets (M3)
def test_holds_live_adds_holds_and_never_releases(rules_and_ai):
    rules, ai = rules_and_ai
    eff = air.effect(rules, ai)
    assert eff["rules_care_removed"] == 0
    assert eff["extra_total"] == 3 and eff["customers"] == 2
    m = rules.merge(ai, on="invoice_id", suffixes=("_r", "_a"))
    changed = m[(m.outcome_r != m.outcome_a) | (m.rule_id_r != m.rule_id_a)]
    assert set(changed.invoice_id) == set(ADDED)
    assert set(changed.outcome_r) <= set(air.SOFTER) and set(changed.outcome_a) == {"hold"}
    careful = m[~m.outcome_r.isin(air.SOFTER)]
    assert (careful.outcome_r == careful.outcome_a).all() and (careful.rule_id_r == careful.rule_id_a).all()
    a = ai.set_index("invoice_id")
    for inv, tid in ADDED.items():
        assert a.loc[inv, "rule_id"] in air.AI_RULES and a.loc[inv, "evidence_ids"] == tid
        assert a.loc[inv, "reason"].startswith("AI reader: dispute, quote: '")
        assert a.loc[inv, "days_past_due"] >= -air.AI_DUE_WITHIN_DAYS
        assert not a.loc[inv, "hold_escalated_to_vp"]               # dated from today's window: Marcus's lane


def test_stale_solved_tickets_and_far_off_invoices_add_no_hold(con, cfg, monkeypatch):
    tix = core_views.tickets(AS_OF, con)
    sig = ts.ticket_signals(AS_OF, con, mode="rules", cfg=cfg)
    log = _read_log(tix, AS_OF)
    ai = engine.decide(AS_OF, con, cfg, signals=sig, alog=log, ai_reader=True)
    assert not ai.rule_id.isin(air.AI_RULES).any()
    t = tix.set_index("ticket_id")
    for tid in STALE.values():
        assert t.loc[tid, "status_asof"] == "solved"
        assert (pd.Timestamp(AS_OF) - t.loc[tid, "resolved_at_asof"]).days > air.AI_SOLVED_DAYS
    # the control: with both limits lifted, the same labels would hold the two invoices
    monkeypatch.setattr(air, "AI_SOLVED_DAYS", 10_000)
    monkeypatch.setattr(air, "AI_DUE_WITHIN_DAYS", 10_000)
    lifted = engine.decide(AS_OF, con, cfg, signals=sig, alog=log, ai_reader=True).set_index("invoice_id")
    assert all(lifted.loc[i, "rule_id"] in air.AI_RULES for i in STALE)


def test_shadow_mode_changes_no_decision_and_adds_no_item(cleared, con, cfg, sig, read_log, rules_and_ai):
    q.set_ai_mode("shadow", DANA, AS_OF)
    assert q.ai_mode() == "shadow"
    shadow = engine.decide(DAY, con, cfg, signals=sig, alog=read_log, ai_reader=q.ai_mode() == "live")
    rules = rules_and_ai[0]
    pd.testing.assert_frame_equal(shadow[rules.columns].reset_index(drop=True), rules.reset_index(drop=True))
    bad = pd.DataFrame([{"ticket_id": "T1", "customer_name": "Acme", "ai_signal": "dispute", "check_ok": False,
                         "check_reason": "failed twice", "created_at": pd.Timestamp("2026-08-01")}])
    assert not len(q.ai_check_failures(types.SimpleNamespace(ai_labels=bad, as_of=DAY, ai_mode="shadow")))
    assert len(q.ai_check_failures(types.SimpleNamespace(ai_labels=bad, as_of=DAY, ai_mode="live"))) == 1


# ================================================================ the checker
def test_fabricated_quote_is_rejected(tix, cfg, con, rules_and_ai, read_log, monkeypatch, tmp_path):
    t = tix.set_index("ticket_id").loc["T880334"]
    ticket = {"ticket_id": "T880334", "customer_id": t.customer_id, "subject": t.subject, "body": t.body}
    bad = {"customer_id": t.customer_id, "ai_quote": "We refuse to pay this invoice until it is fixed.",
           "ai_invoice_id": None}
    assert "verbatim" in air.check(bad, ticket, {})
    good = dict(bad, ai_quote="We downgraded expecting immediate savings but the next invoice is the same as before.")
    assert air.check(good, ticket, {}) is None
    fake = air.cache_rows().copy()
    fake.loc[fake.ticket_id == "T880334", "evidence_quote"] = bad["ai_quote"]
    monkeypatch.setattr(air, "cache_rows", lambda path=None: fake)
    labs = air.labels(tix, cfg, con=con, log=tmp_path / "ignored.jsonl")
    row = labs.set_index("ticket_id").loc["T880334"]
    assert not row.check_ok and "verbatim" in row.check_reason and "no retry possible" in row.check_reason
    out = air.overlay(rules_and_ai[0], DAY, con, cfg, read_log, labs=labs).set_index("invoice_id")
    assert out.loc["INV-25528", "rule_id"] not in air.AI_RULES          # the bad read holds nothing
    assert out.loc["INV-25589", "rule_id"] in air.AI_RULES              # the good one still does
    assert "T880334" in (tmp_path / "ignored.jsonl").read_text()


def test_wrong_account_is_rejected(tix):
    t = tix.set_index("ticket_id").loc["T880334"]
    ticket = {"customer_id": t.customer_id, "subject": t.subject, "body": t.body}
    quote = "We downgraded expecting immediate savings"
    other = tix[tix.customer_id != t.customer_id].customer_id.iloc[0]
    why = air.check({"customer_id": other, "ai_quote": quote}, ticket, {})
    assert why and "not the ticket's account" in why
    owners = {"INV-OTHER": other, "INV-MINE": t.customer_id}
    why = air.check({"customer_id": t.customer_id, "ai_quote": quote, "ai_invoice_id": "INV-OTHER"}, ticket, owners)
    assert why and f"belongs to {other}" in why
    assert air.check({"customer_id": t.customer_id, "ai_quote": quote, "ai_invoice_id": "INV-MINE"}, ticket,
                     owners) is None
    assert "not an invoice" in air.check({"customer_id": t.customer_id, "ai_quote": quote,
                                          "ai_invoice_id": "INV-NOPE"}, ticket, owners)


def _one_ticket():
    tk = pd.DataFrame([{"ticket_id": "T1", "customer_id": "C1", "customer_name": "Acme", "subject": "Invoice",
                        "body": "You billed us twice. Please fix it.", "created_at": pd.Timestamp("2026-10-20 10:00"),
                        "status_asof": "open", "resolved_at_asof": pd.NaT}])
    cache = pd.DataFrame([{"ticket_id": "T1", "customer_id": "C1", "signal": "dispute", "invoice_id": None,
                           "confidence": 0.8, "evidence_quote": "You overbilled us and we will not pay.",
                           "labeled_on": "2026-12-04"}])
    return tk, cache


def _dec(dpd=10):
    return pd.DataFrame([{"invoice_id": "INV-1", "customer_id": "C1", "outcome": "send", "rule_id": "SEND_STAGE_7",
                          "days_past_due": dpd}])


def test_failed_read_gets_one_retry_then_goes_to_marcus_with_no_hold(monkeypatch, tmp_path, scratch):
    tk, cache = _one_ticket()
    monkeypatch.setattr(air, "cache_rows", lambda path=None: cache)
    calls = []

    def still_bad(ticket, reason, previous):
        calls.append((reason, previous))
        return {"signal": "dispute", "confidence": 0.8, "evidence_quote": "Another made-up line."}

    labs = air.labels(tk, {}, invoice_owner={}, retry=still_bad, log=tmp_path / "x.jsonl")
    assert len(calls) == 1 and "verbatim" in calls[0][0]         # one retry, with the failure reason passed back
    assert calls[0][1]["evidence_quote"] == "You overbilled us and we will not pay."   # and its real earlier answer
    r = labs.iloc[0]
    assert r.retried and not r.check_ok and r.check_reason.startswith("failed twice")
    b = types.SimpleNamespace(ai_labels=labs.assign(customer_name="Acme"), as_of=AS_OF, ai_mode="live")
    items = q.ai_check_failures(b)
    assert list(items.item_key) == ["aicheck:T1"] and "failed twice" in items.check_reason.iloc[0]
    assert not len(air.flags(_dec(), AS_OF, labs, engine.load_config(), None))   # and no hold


def test_a_good_retry_is_used(monkeypatch, tmp_path):
    tk, cache = _one_ticket()
    monkeypatch.setattr(air, "cache_rows", lambda path=None: cache)
    labs = air.labels(tk, {}, invoice_owner={}, log=tmp_path / "x.jsonl",
                      retry=lambda t, why, prev: {"signal": "dispute", "confidence": 0.8,
                                                  "evidence_quote": "You billed us twice."})
    r = labs.iloc[0]
    assert r.retried and r.check_ok and r.ai_quote == "You billed us twice." and r.ai_source.endswith("retry")
    assert list(air.flags(_dec(), AS_OF, labs, engine.load_config(), None).invoice_id) == ["INV-1"]
    assert not len(air.flags(_dec(-8), AS_OF, labs, engine.load_config(), None))    # due in 8 days: not yet


def test_the_retry_keeps_the_fixed_prompt(monkeypatch):
    sent = []

    class Client:
        class messages:  # noqa: N801
            @staticmethod
            def create(**k):
                sent.append(k["messages"])
                return types.SimpleNamespace(content=[types.SimpleNamespace(
                    text='{"signal": "dispute", "evidence_quote": "x"}')])

    r = types.SimpleNamespace(client=Client, model="m", log=Path("/dev/null"))
    out = ts._claude_retry(r, {"ticket_id": "T1", "subject": "S", "body": "B"}, "why", {"signal": "dispute"})
    assert out["signal"] == "dispute"
    first, prev, note = sent[0]
    assert first["content"] == ts.PROMPT.replace("{subject}", "S").replace("{body}", "B")
    assert json.loads(prev["content"]) == {"signal": "dispute"} and "why" in note["content"]


# ================================================================ no live call without Legal, or from the replay
def test_no_live_call_without_the_legal_flag(monkeypatch, tmp_path, no_model):
    tk, cache = _one_ticket()
    tk = pd.concat([tk, tk.assign(ticket_id="T2")], ignore_index=True)   # T2 is not in the saved labels
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    monkeypatch.setattr(air, "cache_rows", lambda path=None: cache)
    for c in ({"ai_legal_cleared": False}, {"ai_legal_cleared": True}):
        labs = air.labels(tk, c, invoice_owner={}, log=tmp_path / "x.jsonl")      # allow_live not passed
        assert list(labs.ticket_id) == ["T1"] and labs.retried.eq(False).all()
    labs = air.labels(tk, {"ai_legal_cleared": False}, invoice_owner={}, log=tmp_path / "x.jsonl", allow_live=True)
    assert no_model.calls == 0
    asked = []

    class Fake:
        def __init__(self, legal_cleared=False):
            assert legal_cleared

        def label(self, t):
            asked.append(list(t.ticket_id))
            return pd.DataFrame(columns=ts.COLS)

        def retry(self, t, why, prev=None):
            asked.append(("retry", t["ticket_id"]))
            return None

    monkeypatch.setattr(ts, "ClaudeReader", Fake)
    air.labels(tk, {"ai_legal_cleared": True}, invoice_owner={}, log=tmp_path / "x.jsonl", allow_live=True)
    assert asked == [["T2"], ("retry", "T1")]


def test_the_replay_page_never_calls_the_model_even_after_legal(cleared, monkeypatch, no_model):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    monkeypatch.setenv("LLM_PROVIDER_DPA_CONFIRMED", "1")
    real = engine.load_config()
    monkeypatch.setattr(engine, "load_config", lambda *a, **k: dict(real, ai_legal_cleared=True))
    monkeypatch.setattr(air, "cache_rows", lambda path=None: _first_half())
    assert q.ai_mode() == "off"
    q.ai_effect(DAY, assume_read=True)
    con = core_views.connect()
    try:
        tk = core_views.tickets(DAY, con)
    finally:
        con.close()
    q.ai_label_table(DAY, tk, ts.ticket_signals(DAY, mode="rules"))
    assert no_model.calls == 0


_CACHE = air.cache_rows()


def _first_half():
    return _CACHE.iloc[: len(_CACHE) // 2]   # half the tickets uncached: a live reader would be asked for them


# ================================================================ labelled examples
def test_judgments_are_recorded_with_five_fields_and_never_read_by_the_reader(scratch, tix, cfg, con):
    before = air.labels(tix, cfg, con=con, log=scratch / "x.jsonl")
    q.keep_ai_hold(AS_OF, "T880334", MARCUS, "INV-25528",
                   "We downgraded expecting immediate savings but the next invoice is the same as before.")
    q.release_ai_hold(AS_OF, "T880272", "Ana Duarte", "INV-25589", "Some quote. And a second sentence.")
    j = q.judgments()
    assert list(j.columns) == ["example_id"] + q.JUDGMENT_COLS
    assert list(j.call) == ["real complaint", "false alarm"] and list(j.judged_by) == [MARCUS, "Ana Duarte"]
    assert list(j.quote)[1] == "Some quote."   # one sentence, never the ticket
    after = air.labels(tix, cfg, con=con, log=scratch / "x.jsonl")
    pd.testing.assert_frame_equal(before, after)
    # and moving the judgments file away changes nothing the reader returns
    q.judgments_db().rename(scratch / "moved.db")
    pd.testing.assert_frame_equal(before, air.labels(tix, cfg, con=con, log=scratch / "x.jsonl"))


def _judge_everywhere(tid, quote, user=MARCUS, judged_at=None):
    """A judgment as the app leaves it: the example, the action-log rows and an ignored-log line."""
    q.judge_shadow(AS_OF, tid, user, False, "INV-X", quote)
    q.release_ai_hold(AS_OF, tid, user, "INV-X", quote)
    if judged_at:
        with q._jdb() as c:
            c.execute("UPDATE ai_judgments SET judged_at = ? WHERE ticket_id = ?", (judged_at, tid))
    with air.IGNORED_LOG.open("a") as f:
        f.write(json.dumps({"ticket_id": tid, "quote": quote}) + "\n")


def _remnants(tid):
    a = q.actions()
    a = a[a.item_key.isin([f"aihold:{tid}", f"aishadow:{tid}"])]
    log = air.IGNORED_LOG.read_text() if air.IGNORED_LOG.exists() else ""
    return {"examples": int((q.judgments().ticket_id == tid).sum()),
            "shadow_rows": int((a.action == "ai_shadow_judged").sum()),
            "named_rows": int(a.user.isin([MARCUS, DANA]).sum() + a.note.notna().sum()),
            "kept_release_rows": int((a.action == "ai_hold_released").sum()),
            "ignored_lines": log.count(f'"{tid}"'),
            "ticket_in_deletion_notes": int(q.actions().note.fillna("").str.contains(tid).sum())}


def test_example_expires_after_retention_days_and_is_scrubbed_everywhere(scratch):
    _judge_everywhere("T880413", "Old one.", judged_at="2025-01-01T09:00:00")
    _judge_everywhere("T880675", "A fresh one.")
    assert q.retention_days() == 365
    n = q.purge_judgments(AS_OF, export_ticket_ids=["T880413", "T880675"], now=dt.datetime(2026, 12, 4, 7))
    assert n == 2 and list(q.judgments().ticket_id) == ["T880675", "T880675"]   # its two examples
    assert _remnants("T880413") == {"examples": 0, "shadow_rows": 0, "named_rows": 0, "kept_release_rows": 1,
                                    "ignored_lines": 0, "ticket_in_deletion_notes": 0}
    assert _remnants("T880675")["ignored_lines"] == 1 and _remnants("T880675")["shadow_rows"] == 1
    d = q.actions()
    d = d[d.action == "ai_example_deleted"]
    assert len(d) == 2 and d.note.str.contains("older than 365 days").all()
    assert set(d.user) == {"system (daily expiry check)"} and set(d.as_of) == {"2026-12-04"}


def test_example_expires_when_its_ticket_leaves_the_export(scratch):
    _judge_everywhere("T880413", "Still here.")
    _judge_everywhere("T-GONE", "Deleted upstream.")
    n = q.purge_judgments(AS_OF, export_ticket_ids=["T880413"])
    assert n == 2 and set(q.judgments().ticket_id) == {"T880413"}
    assert _remnants("T-GONE")["named_rows"] == 0 and _remnants("T-GONE")["ignored_lines"] == 0
    d = q.actions()
    assert d[d.action == "ai_example_deleted"].note.str.contains("no longer in the tickets export").all()
    assert q.purge_judgments() == 0 and len(q.judgments()) == 2      # the real export still has T880413


def test_the_expiry_check_runs_on_every_daily_entry_point(scratch, monkeypatch):
    ran = []
    monkeypatch.setattr(q, "purge_judgments", lambda *a, **k: ran.append("x") or 0)
    import release  # noqa: PLC0415
    monkeypatch.setattr(q, "release", lambda d: {"released": 0, "dropped": 0, "waiting": 0})
    release.main(["--as-of", "2026-10-31"])
    assert ran == ["x"]
    assert 'queue_data.py --expiry-check' in (TOOL / "run.sh").read_text()
    monkeypatch.setattr(q, "purge_judgments", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk")))
    assert q.daily_expiry_check() == 0
    assert list(q.actions().action) == ["ai_example_check_failed"]


def test_only_dana_deletes_an_example_and_it_is_logged(scratch):
    _judge_everywhere("T880413", "One.")
    ids = list(q.judgments().example_id)
    for who in (MARCUS, RAVI, "Ana Duarte", "Dana", ""):
        with pytest.raises(ValueError, match="only Dana Ruiz"):
            q.delete_judgment(AS_OF, ids[0], who)
    assert len(q.judgments()) == 2
    for i in ids:
        q.delete_judgment(AS_OF, i, DANA)
    assert not len(q.judgments()) and _remnants("T880413")["named_rows"] == 0
    a = q.actions()
    a = a[a.action == "ai_example_deleted"]
    assert len(a) == 2 and set(a.user) == {DANA} and not a.note.str.contains("T880413").any()


# ================================================================ Marcus's one-click release (M3: his lane)
def test_marcus_releases_an_ai_hold_in_one_click(scratch, con, cfg, sig, read_log, rules_and_ai):
    ai = rules_and_ai[1]
    unpaid = ai[["invoice_id", "customer_name", "amount", "days_past_due", "is_top50"]]
    b = types.SimpleNamespace(decisions=ai, unpaid=unpaid, as_of=DAY)
    items = q.ai_hold_items(b, "marcus")
    assert set(items.ticket_id) == set(ADDED.values()) and not len(q.ai_hold_items(b, "dana"))
    row = items.set_index("ticket_id").loc["T880334"]
    assert "downgraded expecting immediate savings" in row.ai_quote          # the quoted words, inline
    q.release_ai_hold(DAY, "T880334", MARCUS, row.invoice_id, row.ai_quote)
    assert set(q.ai_hold_items(b, "marcus").ticket_id) == {"T880272"}
    log = pd.concat([read_log, engine.action_log(DAY)], ignore_index=True)
    after = engine.decide(DAY, con, cfg, signals=sig, alog=log, ai_reader=True).set_index("invoice_id")
    assert after.loc["INV-25528", "rule_id"] not in air.AI_RULES     # only the AI's hold ended
    assert after.loc["INV-25589", "rule_id"] in air.AI_RULES
    assert list(q.judgments().call) == ["false alarm"]


def test_release_check_with_the_ai_holds_a_queued_send(con, cfg, sig, read_log):
    rc = engine.release_check(DAY, ["INV-25528"], con, cfg, signals=sig, alog=read_log, ai_reader=True)
    assert not rc.released.iloc[0] and rc.drop_kind.iloc[0] == "held"
    rr = engine.release_check(DAY, ["INV-25528"], con, cfg, signals=sig, alog=read_log)
    assert rr.released.iloc[0]


def test_shadow_status_counts_marcus_calls_against_the_bar(cleared):
    q.set_ai_mode("shadow", DANA, AS_OF)
    q.judge_shadow(AS_OF, "T880413", MARCUS, True)
    for t in ("T1", "T2", "T3"):
        q.judge_shadow(AS_OF, t, MARCUS, False)
    s = q.shadow_status(AS_OF)
    assert s["days"] == 90 and s["real_catches"] == 1 and s["false_alarms"] == 3 and s["bar_met_so_far"]
    assert s["bar"]["max_false_alarms_per_real_catch"] == 10 and s["bar"]["min_real_catches_rules_missed"] == 1


# ================================================================ reply-to (M5)
def test_every_customer_email_names_the_shared_ar_inbox(scratch):
    assert q._cfg()["ar_inbox"] == "ar@ledgerline.example"
    p = q.write_eml(AS_OF, "INV-1", "Ann Lee", "ann@example.com", "Reminder", "Hi Ann,\n\nThanks,\nPriya Nair")
    head = p.read_text().split("\n\n", 1)[0].splitlines()
    assert "Reply-To: Ledgerline Accounts Receivable <ar@ledgerline.example>" in head
    assert str(p).startswith(str(scratch))


# ================================================================ the app
EVAL_FILES = [TOOL / "build" / "out" / f"{n}.parquet" for n in
              ("eval_signals_vs_gold", "eval_ai_vs_rules_decisions", "eval_soft_complainer_sends", "eval_ai_verdict")]


@pytest.mark.skipif(not all(p.exists() for p in EVAL_FILES),
                    reason="build/out/eval_*.parquet missing (a fresh clone): the AI replay screen reads them; "
                           "build them with `make eval` (or `make test`, or run.sh in the background)")
def test_app_replay_view_renders_and_the_switch_is_greyed(scratch, no_model):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = MARCUS
    at.query_params["screen"] = "ai_replay"
    at.run()
    assert not at.exception
    radio = [r for r in at.sidebar.radio if r.label == "AI ticket reader"][0]
    assert radio.disabled and radio.value == "off"
    assert any(q.AI_WAITS in c.value for c in at.sidebar.caption)
    assert any(m.value == f"**{MARCUS}**" for m in at.sidebar.markdown)   # v2: signed in, no name dropdown
    text = " ".join(m.value for m in at.markdown)
    assert "Thackeray Media" in text and "T880544" in text
    assert not [b for b in at.button if b.label in ("Release", "Send")]   # the replay changes nothing
    assert not len(q.actions()) and no_model.calls == 0


def test_app_holds_live_shows_the_quote_and_one_click_release_to_marcus(cleared):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    q.set_ai_mode("live", DANA, AS_OF)
    con = core_views.connect()
    try:
        earlier = core_views.tickets(DAY, con)
    finally:
        con.close()
    earlier = earlier[earlier.created_at.dt.date < DAY]
    q.mark_ticket_read(str(DAY - dt.timedelta(days=1)), ",".join(earlier.ticket_id), MARCUS)
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.query_params["user"] = MARCUS
    at.query_params["screen"] = "marcus"
    at.query_params["as_of"] = str(DAY)
    at.run()
    assert not at.exception
    radio = [r for r in at.sidebar.radio if r.label == "AI ticket reader"][0]
    assert radio.disabled and radio.value == "live"            # Marcus sees it, cannot move it
    text = " ".join(m.value for m in at.markdown)
    assert "AI-added hold" in text and "downgraded expecting immediate savings" in text
    rel = [b for b in at.button if b.key == "aihold:T880334rel"]
    assert rel and rel[0].label == "Release"
    at = rel[0].click().run()
    assert not at.exception
    a = q.actions()
    r = a[a.action == "ai_hold_released"]
    assert list(r.item_key) == ["aihold:T880334"] and list(r.user) == [MARCUS]
    assert not [b for b in at.button if b.key == "aihold:T880334rel"]
    assert list(q.judgments().call) == ["false alarm"]
