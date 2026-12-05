"""The signer of customer emails comes from config (Maya, 4 Dec 2026): Priya Nair runs the desk from day one, Marcus
Bell from March, Priya again after her leave. Only the signature changes; Marcus's queue and hours stay his."""
import datetime as dt
import sys
from pathlib import Path

TOOL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOL / "collections"))
import drafting  # noqa: E402

CFG = {"desk_owner": "Priya Nair",
       "desk_owner_schedule": [{"from": dt.date(2027, 3, 1), "name": "Marcus Bell"},
                               {"from": "2027-06-14", "name": "Priya Nair"}]}


def test_config_sets_priya_as_desk_owner_and_marcus_from_march():
    c = drafting._cfg()
    assert c["desk_owner"] == "Priya Nair"
    assert drafting.signer("2026-12-07") == "Priya Nair"
    assert drafting.signer("2027-02-28") == "Priya Nair"
    assert drafting.signer("2027-03-01") == "Marcus Bell"


def test_the_dated_schedule_picks_the_latest_entry_on_or_before_the_day():
    assert drafting.signer("2026-10-31", CFG) == "Priya Nair"        # before the first entry: desk_owner
    assert drafting.signer("2027-04-01", CFG) == "Marcus Bell"
    assert drafting.signer("2027-06-14", CFG) == "Priya Nair"        # back after her leave
    assert drafting.signer("2027-03-01", {"desk_owner": "Priya Nair"}) == "Priya Nair"


def test_no_template_hard_codes_the_signer():
    for f in (TOOL / "templates").glob("*.md"):
        if f.name == "CHANGES.md":
            continue
        t = f.read_text()
        assert "sender: Marcus Bell" not in t, f.name
        if "sender: the desk owner" in t:
            assert "{{sender_name}}" in t and "Marcus" not in t.split("---", 2)[2], f.name


def test_drafts_on_31_october_are_signed_by_the_desk_owner_and_pass_the_tone_guard():
    drafts, internal, _ = drafting.build(dt.date(2026, 10, 31))
    assert len(drafts)
    assert drafts.body.str.contains("\nPriya Nair\nLedgerline Billing").all()
    assert not drafts.body.str.contains("\nMarcus Bell\nLedgerline Billing").any()
    assert drafts.tone_pass.all()
