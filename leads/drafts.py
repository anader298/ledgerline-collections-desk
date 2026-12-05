"""Reply drafts for the link lane and handoff notes for the account-manager lane. Files only, never sent.

Rules on every reply: no price, cost or discount talk; no em or en dashes; nothing from the form text is quoted
back (it is personal data and unread by the rules). In supervised mode each draft is marked as waiting for
Jules's click. Existing customers never get a sales reply: their file is an internal note to the account manager.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
OUTBOX = HERE.parent / "outbox" / "leads"

BANNED = re.compile(r"(price|pricing|priced|cost|discount|quote|\$|£|€|%|per seat|per user|cheap|free trial|offer)", re.I)
DASHES = ("\u2014", "\u2013")


def _clean(s) -> str:
    """Form fields go into the draft as plain text: dashes normalised, whitespace collapsed, no markup."""
    s = "" if s is None or (isinstance(s, float) and s != s) else str(s)
    for d in DASHES:
        s = s.replace(d, "-")
    return re.sub(r"[\s<>]+", " ", s).strip()[:80]


def _first_name(s) -> str:
    """REVIEW_J M1, structural: the only form field in a reply is the first name, cut to its first word and to
    letters, apostrophes and hyphens after NFKC (fullwidth and zero-width tricks fall away, digits and symbols go).
    A word that is not Latin letters (a lookalike Cyrillic i) empties the name, and the reply says "Hi there"."""
    s = unicodedata.normalize("NFKC", _clean(s))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Cf")
    word = s.split(" ")[0] if s else ""
    if not re.fullmatch(r"[A-Za-z\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u024F'\-]{1,30}", word):
        return ""
    return word


def check_reply(text: str) -> None:
    """Raise if the final rendered reply breaks the rules, form fields included: a firm typing "Discount Builders"
    or a first name with a price in it blocks the draft (the desk then holds the lead for Jules)."""
    bad = BANNED.search(text)
    if bad:
        raise ValueError(f"reply mentions price or terms: {bad.group(0)!r}")
    if any(d in text for d in DASHES):
        raise ValueError("reply contains an em or en dash")


def link_reply(lead: dict) -> str:
    """The company name is not in the reply (it added nothing and was a path for price words, REVIEW_J M1)."""
    first = _first_name(lead.get("first_name")) or "there"
    ae = _clean(lead["assignee"])
    text = (f"Hi {first},\n\n"
            f"Thanks for getting in touch with Ledgerline. {ae} on our team would be glad to walk you through it. "
            f"You can pick a time that suits you here:\n\n"
            f"[HubSpot Meetings link for {ae}]\n\n"
            f"If none of the times work, just reply to this email and we will find one.\n\n"
            f"Best,\nJules Tan\nLedgerline\n")
    check_reply(text)
    return text


def _plain(s) -> str:
    """Same as _clean without the length cap, for internal notes."""
    s = "" if s is None or (isinstance(s, float) and s != s) else str(s)
    for d in DASHES:
        s = s.replace(d, "-")
    return re.sub(r"[ \t]+", " ", s).strip()


def am_note(lead: dict) -> str:
    return _plain(f"Internal handoff, not a sales reply.\n\n"
            f"{_clean(lead.get('first_name'))} {_clean(lead.get('last_name'))} ({_clean(lead.get('job_title'))}) at "
            f"{_clean(lead.get('company'))} filled in the {_clean(lead.get('source_form'))} form on {lead['created_at']}.\n"
            f"Reason: {lead['reason']}.\n"
            f"Please pick this up as their account manager (or pass to Support if it is a support question).\n")


def write(lead: dict, day: str, supervised: bool = True, outbox: Path = OUTBOX) -> Path | None:
    """Write the draft (link lane) or handoff note (account-manager lane) for one lead. Other lanes write nothing."""
    d = outbox / day
    if lead["lane"] == "link":
        status = ("AWAITING JULES CLICK (supervised mode)" if supervised
                  else "approved, draft only: nothing is sent from this demo")
        body = f"To: {_clean(lead.get('email'))}\nAssigned AE: {lead['assignee']}\nStatus: {status}\n\n" + link_reply(lead)
        name = f"link_{lead['lead_id']}.md"
    elif lead["lane"] == "route_to_account_manager":
        body = f"To: {lead['assignee']} (account manager)\n\n" + am_note(lead)
        name = f"am_{lead['lead_id']}.md"
    else:
        return None
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text(body)
    return p


def reply_day(back_on) -> pd.Timestamp:
    """The date the acknowledgement promises: her return date, rolled forward to the next working day (Monday to
    Friday) if it falls on a weekend (REVIEW_K minor 6: "reply on Saturday 26 December" is not a real date)."""
    d = pd.Timestamp(back_on).normalize()
    while d.weekday() >= 5:
        d += pd.Timedelta(days=1)
    return d


def _reply_label(back_on) -> str:
    try:
        return str(reply_day(back_on).date())
    except (ValueError, TypeError):
        return str(back_on)


def ack_reply(lead: dict, back_on: str) -> str:
    """Jules out (Maya 11:11): a plain acknowledgement with a real reply date (her return date, or the next working
    day after it). No link, no price."""
    first = _first_name(lead.get("first_name")) or "there"
    when = reply_day(back_on).strftime("%A %d %B %Y")
    text = (f"Hi {first},\n\n"
            f"Thanks for getting in touch with Ledgerline. We have your message, and someone from our team will reply "
            f"on {when}.\n\n"
            f"Best,\nLedgerline\n")
    check_reply(text)
    return text


def write_ack(lead: dict, day: str, back_on: str, outbox: Path = OUTBOX) -> Path:
    d = outbox / day
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"ack_{lead['lead_id']}.md"
    p.write_text(f"To: {_clean(lead.get('email'))}\nStatus: acknowledgement while Jules is out, draft only\n\n"
                 + ack_reply(lead, back_on))
    return p


def write_cover_list(ae: str | None, day: str, leads: list[dict], back_on: str, outbox: Path = OUTBOX) -> Path:
    """The week's cover AE gets one file a day: the leads that passed every check while Jules is out. A list to
    work by hand, not a booking click: no link is approved or sent for them."""
    d = outbox / day
    d.mkdir(parents=True, exist_ok=True)
    who = ae or "UNASSIGNED"
    p = d / f"cover_{who.replace(' ', '_')}.md"
    lines = [f"To: {who} (cover account executive while Jules is out, back {back_on})"
             if ae else f"To: nobody yet: Renata has not named a cover account executive for this week (Jules back {back_on})",
             f"Leads received {day} that passed every check: {len(leads)}. No booking link was sent; each got an "
             f"acknowledgement giving {_reply_label(back_on)} as the reply date. Reply to them yourself if you can.", ""]
    for x in leads:
        lines.append(f"- {x['lead_id']} {_clean(x.get('first_name'))} {_clean(x.get('last_name'))}, "
                     f"{_clean(x.get('job_title'))} at {_clean(x.get('company'))} ({_clean(x.get('company_size_reported'))}), "
                     f"{_clean(x.get('email'))}, {x['created_at']}")
    p.write_text(_plain("\n".join(lines)) + "\n")
    return p
