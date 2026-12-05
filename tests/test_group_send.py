"""One queued email per customer group in supervised mode (open item after review G, commit 78d0487).

Before: each Send click queued its own copy of the grouped draft, so two clicks on INV-25906 and INV-25907 (C1504,
day 7 on 31 Oct, one email naming both) wrote two identical .eml files, and a click on one invoice sent a text that
also named its sibling even if Marcus skipped or held the sibling.
After: the first approval in a group queues the email, each later approval the same day joins it (one row, one
.eml), and the text names exactly the approved invoices. Batch approval and a Send after a Held release follow the
same rule; the 17:00 recheck drops a paid invoice from the email, or the email when none is left, logged.
Scratch action log and outbox only; never touches tool/state or tool/outbox. Never sends email.
"""
import datetime as dt
import sys
from pathlib import Path

import pytest

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import engine  # noqa: E402
import plans  # noqa: E402
import queue_data as q  # noqa: E402

AS_OF = dt.date(2026, 10, 31)
A, B = "INV-25906", "INV-25907"            # C1504 Rosales Engineering, day 7: $16,320 + $2,500 in one draft
KEY = {A: f"dec:{A}:SEND_STAGE_7", B: f"dec:{B}:SEND_STAGE_7"}


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    monkeypatch.setattr(q, "STATE", tmp_path)
    monkeypatch.setattr(q, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(q, "OUTBOX", tmp_path / "outbox")
    monkeypatch.setattr(engine, "ACTIONS_DB", tmp_path / "actions.db")
    monkeypatch.setattr(engine, "load_plans", lambda *a, **k: plans.empty())
    return tmp_path


@pytest.fixture
def bundle(scratch):
    return q.load(AS_OF)


def click(b, inv, action="sent_on_click", user="Marcus Bell", subject=None, body=None):
    """What the app's Send button does: queue the morning draft shown on the line."""
    dr = b.drafts[b.drafts.invoice_id == inv].iloc[0]
    return q.queue_send(AS_OF, inv, KEY[inv], action, user, dr.to_name, dr.to_email,
                        dr.subject if subject is None else subject, dr.body if body is None else body,
                        template_id=dr.template_id)


def group_rows(status="queued"):
    p = q.pending_sends(AS_OF, status)
    return p[p.group_keys.fillna(p.item_key).str.contains(f"{A}|{B}")]


def emls(scratch):
    d = scratch / "outbox" / str(AS_OF)
    return {p.name: p.read_text() for p in sorted(d.glob("*.eml"))} if d.exists() else {}


def test_fixture_group_is_one_draft_naming_both(scratch, bundle):
    d = bundle.drafts.set_index("invoice_id")
    assert d.loc[A, "group_invoice_ids"] == f"{A}, {B}" and d.loc[A, "body"] == d.loc[B, "body"]
    it = q.marcus_items(bundle)
    assert set(it[it.kind == "send_click"].invoice_id) >= {A, B}     # two Send lines on Marcus's screen


def test_two_clicks_in_one_group_queue_one_email(scratch, bundle):
    click(bundle, A)
    r = click(bundle, B)
    rows = group_rows()
    assert len(rows) == 1, "a second click in the same group made a second queued email"
    row = rows.iloc[0]
    assert row.group_keys == f"{KEY[A]},{KEY[B]}" and r["invoice_ids"] == [A, B]
    assert A in row.body and B in row.body and "$18,820.00" in row.body
    q.release(AS_OF)
    files = emls(scratch)
    assert len([f for f, t in files.items() if A in t or B in t]) == 1           # one .eml for the group
    sent = q.sent_log(AS_OF)
    assert sorted(sent[sent.action == "sent_on_click"].invoice_id) == [A, B]     # each invoice logged as sent


def test_first_click_names_only_the_approved_invoice(scratch, bundle):
    click(bundle, A)
    row = group_rows().iloc[0]
    assert A in row.subject + row.body and B not in row.subject + row.body
    assert "$16,320.00" in row.body and "$18,820.00" not in row.body and row.text_source == "template"


def test_double_click_on_one_invoice_is_a_no_op(scratch, bundle):
    click(bundle, A)
    r = click(bundle, A)
    assert r["already_queued"] and len(group_rows()) == 1
    assert (q.actions().action == "queued_for_release").sum() == 1


def test_skipped_sibling_does_not_ride_along(scratch, bundle):
    q.log_action(AS_OF, KEY[B], "skipped", "Marcus Bell", B)
    click(bundle, A)
    q.release(AS_OF)
    (text,) = [t for t in emls(scratch).values() if A in t]
    assert B not in text and "$2,500.00" not in text
    assert list(q.sent_log(AS_OF).invoice_id) == [A]


def test_held_sibling_stays_out_and_joins_after_the_held_release(scratch, bundle):
    q.hold_or_dismiss(AS_OF, KEY[B], B, "review_held", "Marcus Bell", "customer asked us to wait")
    click(bundle, A)
    assert B not in group_rows().iloc[0].body
    # Held screen: Release, then the Send that follows joins the one queued email
    q.log_action(AS_OF, f"dec:{B}:HOLD_BY_PERSON", "hold_released", "Marcus Bell", B, "customer ready")
    click(bundle, B)
    rows = group_rows()
    assert len(rows) == 1 and A in rows.iloc[0].body and B in rows.iloc[0].body
    q.release(AS_OF)
    assert len([t for t in emls(scratch).values() if A in t or B in t]) == 1


def test_batch_approval_makes_one_email_per_customer_group(scratch, bundle):
    items = q.marcus_items(bundle)
    n = q.batch_send(bundle, items, "day7", "Marcus Bell")
    p = q.pending_sends(AS_OF, "queued")
    assert n == len(q.batch_groups(bundle, items).query("template_id == 'day7'"))
    assert not p.customer_id.duplicated().any()                    # never two queued emails for one customer
    rows = group_rows()
    assert len(rows) == 1 and rows.iloc[0].group_keys == f"{KEY[A]},{KEY[B]}"
    assert len(p) < n                                              # C1504's two invoices went in one row
    # a click after the batch on an invoice already in it changes nothing
    assert click(bundle, B)["already_queued"] and len(group_rows()) == 1


def test_batch_after_a_skip_leaves_the_sibling_out(scratch, bundle):
    q.log_action(AS_OF, KEY[B], "skipped", "Marcus Bell", B)
    b = q.load(AS_OF)
    q.batch_send(b, q.marcus_items(b), "day7", "Marcus Bell")
    row = group_rows().iloc[0]
    assert row.group_keys == KEY[A] and B not in row.body


def _paid(monkeypatch, *paid):
    real = engine.release_check

    def check(as_of, pending, *a, **k):
        r = real(as_of, pending, *a, **k)
        m = r.invoice_id.isin(paid)
        r.loc[m, "released"], r.loc[m, "drop_kind"], r.loc[m, "drop_reason"] = False, "paid", "paid before send: PAY-T"
        return r
    monkeypatch.setattr(engine, "release_check", check)


def test_release_drops_a_paid_invoice_from_the_email_and_sends_the_rest(scratch, bundle, monkeypatch):
    click(bundle, A)
    click(bundle, B)
    _paid(monkeypatch, B)
    q.release(AS_OF)
    files = [t for t in emls(scratch).values() if A in t or B in t]
    assert len(files) == 1 and A in files[0] and B not in files[0] and "$18,820.00" not in files[0]
    a = q.actions().set_index(["invoice_id", "action"])
    assert a.loc[(B, "dropped_at_release"), "note"].startswith("paid before send: PAY-T")
    assert "without INV-25907" in a.loc[(A, "sent_on_click"), "note"]
    assert list(q.sent_log(AS_OF).invoice_id) == [A]


def test_release_drops_the_email_when_no_invoice_is_left(scratch, bundle, monkeypatch):
    click(bundle, A)
    click(bundle, B)
    _paid(monkeypatch, A, B)
    assert q.release(AS_OF) == {"released": 0, "dropped": 1, "waiting": 0}
    assert not emls(scratch) and not len(q.sent_log(AS_OF))
    d = q.actions().query("action == 'dropped_at_release'")
    assert sorted(d.invoice_id) == [A, B]


def test_each_invoice_keeps_its_own_approval_in_the_log(scratch, bundle):
    click(bundle, A, user="Ravi Quill")
    click(bundle, B, action="approved")
    q.release(AS_OF)
    s = q.sent_log(AS_OF).set_index("invoice_id")
    assert (s.loc[A, "action"], s.loc[A, "user"]) == ("sent_on_click", "Ravi Quill")
    assert (s.loc[B, "action"], s.loc[B, "user"]) == ("approved", "Marcus Bell")


def test_an_edit_naming_an_unapproved_sibling_is_refused(scratch, bundle):
    dr = bundle.drafts[bundle.drafts.invoice_id == A].iloc[0]
    with pytest.raises(ValueError, match="INV-25907, not approved"):
        click(bundle, A, "edited_and_approved", body=dr.body.replace("A quick reminder", "Just a reminder"))
    assert not len(q.pending_sends(AS_OF))
    # an edit that names only the approved invoice goes as written
    own = q.group_text(AS_OF, [KEY[A]], "day7")
    body = own["body"].replace("A quick reminder", "Just a reminder")
    click(bundle, A, "edited_and_approved", subject=own["subject"], body=body)
    row = group_rows().iloc[0]
    assert row.body == body and row.text_source == "edit"


def test_an_auto_run_after_a_click_never_adds_a_second_email(scratch, bundle):
    q.log_action("2026-10-01", "graduation:day7", "auto_on", "Dana Ruiz", None, "test")
    click(bundle, A)
    q.run_auto_sends(q.load(AS_OF))
    assert len(group_rows()) == 1 and group_rows().iloc[0].action == "sent_on_click"


def test_app_two_send_clicks_make_one_queued_email(scratch):
    """Through the real Streamlit screen: Send on INV-25906, then Send on INV-25907."""
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.session_state["show_all_sends"] = True     # Ready to send lists 5 until Show all is on
    at.run()
    for inv in (A, B):
        btn = [x for x in at.button if x.key == KEY[inv] + "go"]
        assert btn, f"no Send button for {inv}"
        at = btn[0].click().run()
        assert not at.exception
    rows = group_rows()
    assert len(rows) == 1 and A in rows.iloc[0].body and B in rows.iloc[0].body
    assert not emls(scratch)                                        # nothing written before the release


def test_no_dashes_in_this_file():
    assert chr(0x2014) not in Path(__file__).read_text() and chr(0x2013) not in Path(__file__).read_text()
