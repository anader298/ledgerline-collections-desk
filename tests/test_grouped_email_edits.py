"""Review H (diff 682c67f..3877752): one queued email per customer group, the gaps around edits and late approvals.

All on the real fixture group C1504 Rosales Engineering, 31 Oct 2026 (a Saturday): INV-25906 $16,320 and INV-25907
$2,500, day 7, one morning draft naming both. Each test fails on 3877752 and passes after the fix.
1 HIGH: a plain Send on a sibling never overwrites Marcus's edited text (refused, with the reason).
2 MEDIUM: at 17:00 an edited email with a paid sibling is not rewritten from the template: nothing goes, the rest are
  back on Marcus's list with "please re-check".
3 MEDIUM: once the group's email went today, a later approval waits for the next working day (Mon 2 Nov).
4 MEDIUM: an approval after today's release ran is queued for the next working day's release, shown with its date.
5 to 7 LOW: an edit of an already queued invoice is refused with a message; an edited text with a stale Total is
  refused; the queue table and the .eml name every approver.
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
NEXT = "2026-11-02"                         # the next working day after Saturday 31 Oct
A, B = "INV-25906", "INV-25907"
KEY = {A: f"dec:{A}:SEND_STAGE_7", B: f"dec:{B}:SEND_STAGE_7"}
PS = "PS: please call me about this one."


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
    dr = b.drafts[b.drafts.invoice_id == inv].iloc[0]
    return q.queue_send(AS_OF, inv, KEY[inv], action, user, dr.to_name, dr.to_email,
                        dr.subject if subject is None else subject, dr.body if body is None else body,
                        template_id=dr.template_id)


def edit_a_alone(b):
    """Marcus's edit on INV-25906: INV-25907's line and the Total removed, a PS added."""
    own = q.group_text(AS_OF, [KEY[A]], "day7")
    return click(b, A, "edited_and_approved", subject=own["subject"], body=own["body"] + "\n" + PS + "\n")


def group_rows(day=AS_OF):
    p = q.pending_sends(day, "queued")
    return p[p.group_keys.fillna(p.item_key).str.contains(f"{A}|{B}")]


def emls(scratch, day=AS_OF):
    d = scratch / "outbox" / str(day)
    return {p.name: p.read_text() for p in sorted(d.glob("*.eml"))} if d.exists() else {}


def open_keys(day=AS_OF):
    return set(q.marcus_items(q.load(dt.date.fromisoformat(str(day)))).item_key)


def _paid(monkeypatch, *paid):
    real = engine.release_check

    def check(as_of, pending, *a, **k):
        r = real(as_of, pending, *a, **k)
        m = r.invoice_id.isin(paid)
        r.loc[m, "released"], r.loc[m, "drop_kind"], r.loc[m, "drop_reason"] = False, "paid", "paid before send: PAY-T"
        return r
    monkeypatch.setattr(engine, "release_check", check)


# 1 HIGH
def test_plain_send_on_a_sibling_never_overwrites_the_edit(scratch, bundle):
    edit_a_alone(bundle)
    with pytest.raises(ValueError, match=f"holds your edited text.*{B} stays on your list.*next working day"):
        click(bundle, B)                    # the unchanged morning draft, which names both invoices
    row = group_rows().iloc[0]
    assert row.text_source == "edit" and PS in row.body and row.group_keys == KEY[A]
    assert KEY[B] in open_keys()            # INV-25907 stays on Marcus's list
    q.release(AS_OF)
    (text,) = emls(scratch).values()
    assert PS in text and B not in text
    assert list(q.sent_log(AS_OF).action) == ["edited_and_approved"]


# 2 MEDIUM
def test_release_never_rewrites_an_edit_when_a_sibling_was_paid(scratch, bundle, monkeypatch):
    click(bundle, B)
    dr = bundle.drafts[bundle.drafts.invoice_id == A].iloc[0]
    click(bundle, A, "edited_and_approved", body=dr.body + "\n" + PS + "\n")      # names both, so accepted
    assert group_rows().iloc[0].text_source == "edit"
    _paid(monkeypatch, B)
    q.release(AS_OF)
    assert not emls(scratch) and not len(q.sent_log(AS_OF))                       # nothing went
    a = q.actions().set_index(["invoice_id", "action"])
    note = a.loc[(A, "auto_cancelled"), "note"]
    assert "please re-check" in note and B in note and "paid before send: PAY-T" in note
    assert a.loc[(B, "dropped_at_release"), "note"].startswith("paid before send: PAY-T")
    assert KEY[A] in open_keys()                                                   # back on Marcus's list
    assert KEY[A] in open_keys(NEXT)                                               # and on the next working day
    assert q.pending_sends(AS_OF).set_index("invoice_id").loc[B, "status"] == "dropped"


# 3 MEDIUM
def test_approval_after_the_group_email_went_waits_for_the_next_working_day(scratch, bundle):
    click(bundle, A)
    q.release(AS_OF)
    r = click(bundle, B)
    assert r["release_on"] == NEXT and A in r["why_later"]
    assert not len(q.pending_sends(AS_OF, "queued"))                              # nothing more for today
    note = q.actions().query(f"invoice_id == '{B}' and action == 'queued_for_release'").note.iloc[0]
    assert "17:00 release on Mon 2 Nov" in note and A in note
    q.release(AS_OF)                                                               # a second run the same day
    assert list(emls(scratch)) == [f"{A}.eml"]                                     # still one email on 31 Oct
    q.release(NEXT)
    (text,) = emls(scratch, NEXT).values()
    assert B in text and A not in text and "9 days past due" in text              # written for the day it goes


# 4 MEDIUM
def test_approval_after_the_release_ran_goes_at_the_next_release(scratch, bundle):
    assert q.release(AS_OF) == {"released": 0, "dropped": 0, "waiting": 0}      # the 17:00 run, nothing queued
    r = click(bundle, A)
    assert r["release_on"] == NEXT and "already run" in r["why_later"]
    assert not len(q.pending_sends(AS_OF, "queued"))
    later = q.later_sends(AS_OF)
    assert list(later.invoice_id) == [A] and q.release_day(later.iloc[0].to_dict()) == NEXT
    q.release(NEXT)
    assert [f for f, t in emls(scratch, NEXT).items() if A in t] == [f"{A}.eml"]
    assert q.sent_log(NEXT).invoice_id.tolist() == [A]


def test_app_shows_a_late_approval_with_its_release_day(scratch):
    from streamlit.testing.v1 import AppTest  # noqa: PLC0415
    q.release(AS_OF)
    at = AppTest.from_file(str(TOOL / "app.py"), default_timeout=300)
    at.session_state["show_all_sends"] = True     # Ready to send lists 5 until Show all is on
    at.run()
    btn = [x for x in at.button if x.key == KEY[A] + "go"]
    assert btn, f"no Send button for {A}"
    at = btn[0].click().run()
    assert not at.exception
    assert any("Mon 2 Nov" in w.value for w in at.warning)                       # the flash after the click
    tables = [d.value for d in at.dataframe if "Status" in d.value.columns]
    assert any((t.Invoice == A).any() and t.Status.str.contains("release on Mon 2 Nov").any() for t in tables)


# 5 LOW
def test_an_edit_of_an_already_queued_invoice_is_refused_with_a_message(scratch, bundle):
    click(bundle, A, user="Ravi Quill")
    with pytest.raises(ValueError, match="your edit was not used.*approved by Ravi Quill"):
        edit_a_alone(bundle)
    row = group_rows().iloc[0]
    assert PS not in row.body and row.text_source == "template"


# 6 LOW
def test_an_edit_with_a_stale_total_is_refused(scratch, bundle):
    dr = bundle.drafts[bundle.drafts.invoice_id == A].iloc[0]
    own = q.group_text(AS_OF, [KEY[A]], "day7")
    body = "\n".join(x for x in dr.body.split("\n") if not x.startswith(f"- {B}:"))
    assert "Total: $18,820.00" in body and B not in body
    with pytest.raises(ValueError, match=r"total of \$18,820.00.*\$16,320.00"):
        click(bundle, A, "edited_and_approved", subject=own["subject"], body=body)
    assert not len(q.pending_sends(AS_OF))
    # without the Total line it goes as written
    click(bundle, A, "edited_and_approved", subject=own["subject"], body=body.replace("- Total: $18,820.00\n", ""))
    assert group_rows().iloc[0].text_source == "edit"


# 7 LOW
def test_queue_table_and_eml_name_every_approver(scratch, bundle):
    click(bundle, A, user="Ravi Quill")
    click(bundle, B, action="approved")
    row = group_rows().iloc[0].to_dict()
    assert q.approvers(row) == "Ravi Quill and Marcus Bell"
    q.release(AS_OF)
    (text,) = emls(scratch).values()
    hdr = next(x for x in text.split("\n") if x.startswith("X-Collections-Approved-By:"))
    assert f"{A} sent_on_click by Ravi Quill" in hdr and f"{B} approved by Marcus Bell" in hdr


def test_no_dashes_in_this_file():
    assert chr(0x2014) not in Path(__file__).read_text() and chr(0x2013) not in Path(__file__).read_text()
