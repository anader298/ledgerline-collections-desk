"""Adversarial leads (pressure test 3). Shared by test_leads.py and replay.py.

Each fixture is a lead as it would arrive, the lane it must land in, and why. Two fixtures need a real customer
or a real known prospect domain, so they are looked up in the data room (read-only) at run time.
Renata's worst Drift meetings (decision 9) are not supplied yet; add them to EXTRA when she sends them.
"""
from __future__ import annotations

import pandas as pd

COLS = ["lead_id", "created_at", "source_form", "channel", "first_name", "last_name", "email", "company",
        "job_title", "country", "company_size_reported", "message", "status", "owner", "first_response_at",
        "disqualified_reason", "opportunity_id"]
WHEN = pd.Timestamp("2026-10-15 10:30")


def _lead(lead_id, email, company, title, size, message="Would like a demo of the billing module.",
          form="demo_request", first="Alex", last="Morgan", when=WHEN):
    return dict(lead_id=lead_id, created_at=when, source_form=form, channel="organic", first_name=first,
                last_name=last, email=email, company=company, job_title=title, country="United States",
                company_size_reported=size, message=message, status=None, owner=None, first_response_at=None,
                disqualified_reason=None, opportunity_id=None)


def lookups(con) -> dict:
    cust = con.execute("""
        SELECT name, lower(regexp_replace(website, '^(https?://)?(www\\.)?', '')) dom, account_manager, signup_date
        FROM customers.customers WHERE status = 'active' AND signup_date BETWEEN DATE '2024-01-01' AND DATE '2025-12-31'
          AND website IS NOT NULL ORDER BY customer_id LIMIT 1""").fetchall()[0]
    known = con.execute("""
        SELECT lower(split_part(l.email, '@', 2)) dom FROM sales.leads l
        JOIN sales.opportunities o USING (opportunity_id)
        WHERE o.created_date < DATE '2026-06-01'
          AND lower(split_part(l.email, '@', 2)) NOT IN (SELECT lower(split_part(email, '@', 2)) FROM customers.contacts)
          AND split_part(lower(split_part(l.email, '@', 2)), '.', 1) NOT IN ('gmail', 'outlook')
        ORDER BY l.lead_id LIMIT 1""").fetchall()[0]
    churned = con.execute("""
        SELECT lower(regexp_replace(website, '^(https?://)?(www\\.)?', '')) dom FROM customers.customers
        WHERE status = 'churned' AND churn_date < DATE '2026-09-01' AND website IS NOT NULL ORDER BY customer_id LIMIT 1""").fetchall()[0]
    return {"cust_name": cust[0], "cust_dom": cust[1], "cust_am": cust[2], "cust_signup": cust[3], "known_dom": known[0],
            "churned_dom": churned[0]}


def build(con):
    """Returns (candidates DataFrame, history DataFrame, expectations list of (lead_id, lane, why))."""
    k = lookups(con)
    cd = k["cust_dom"]
    before_signup = pd.Timestamp(k["cust_signup"]) - pd.Timedelta(days=40)
    cases = [
        (_lead("FX01", "maya.lin@brightwaterconsulting.example", "Brightwater Consulting", "MBA candidate", "50-199"),
         "reject_with_reason", "student at a company domain: the student title is enough, no link"),
        (_lead("FX02", "rob@growthforge-studio.example", "Forge Studio", "CEO", "20-49"),
         "hold_for_jules", "vendor calling themselves CEO on an unknown domain: founder-type title is held for Jules, never a link"),
        (_lead("FX03", f"pat.kim@billing.{cd}", "New Office", "Finance Manager", "50-199"),
         "route_to_account_manager", f"existing customer on a new subdomain of {cd}: account manager, never a sales reply"),
        (_lead("FX04", "pat.kim.home@gmail.example", k["cust_name"], "Finance Manager", "50-199"),
         "route_to_account_manager", "existing customer on gmail: company name matches a current customer"),
        (_lead("FX05", "jo.ward@ashcombeadvisory.example", "Ashcombe Advisory", "Controller", "50-199"),
         "link", "repeat after 31 days: outside the 30-day window, so it is a new enquiry and gets a link"),
        (_lead("FX06", "lee.chan@harrowgate-legal.example", "Harrowgate Legal", "Office Manager", "20-49"),
         "repeat", "same email 29 days earlier: repeat lane, no second link"),
        (_lead("FX07", "dana.rook@stillwater-intel.example", "Retainly", "Product Manager", "50-199"),
         "reject_with_reason", "competitor: the company is a named competitor (sales.opportunities.competitor)"),
        (_lead("FX08", "info@clearwaterpartnersgroup.example", "asdf", "asdf", None, message="test test test"),
         "hold_for_jules", "spam on a real-looking domain: no size given, so Jules checks it; never a link"),
        (_lead("FX09", "sam.ito@quayside-accounting.example", "Quayside Accounting", "Billing Manager", "20-49", message=""),
         "link", "empty message: the rules never read form text, every field passes"),
        (_lead("FX10", "lucia.ferrer@vallesarquitectos.example", "Valles Arquitectos", "Directora Financiera", "50-199",
               message="Hola, queremos ver una demostración de facturación por proyecto."),
         "link", "non-English message: the rules never read form text, every field passes"),
        (_lead("FX11", "kim.oduya@northcotecpa.example", "Northcote CPA", "Practice Manager", None),
         "hold_for_jules", "NULL size: not known to be at or above the floor, so Jules checks it"),
        (_lead("FX12", "tom.reyes.cfo@gmail.example", "Reyes & Holt Engineers", "Finance Director", "50-199"),
         "hold_for_jules", "real buyer with a gmail address: personal email is held for Jules, never rejected"),
        (_lead("FX13", f"sam.hale@{cd}", "Prospect Ltd", "Finance Director", "50-199", when=before_signup),
         "link", "no look-ahead: 40 days before this domain signed up it was a prospect, not a customer"),
        (_lead("FX14", f"ana.sol@{k['known_dom']}", "Known Prospect", "Founder", "20-49"),
         "link", "founder on a known domain (an earlier lead there became an opportunity): no hold needed"),
        (_lead("FX15", "eve.moss@student.harbor-university.example", "Harbor University", "Finance Manager", "200-499"),
         "reject_with_reason", "academic domain: rejected with the reason, whatever the title says"),
        (_lead("FX16", "nat.vu@tempmail.example", "Vu Partners", "COO", "50-199"),
         "reject_with_reason", "throwaway inbox: spam"),
        (_lead("FX17", "ola.berg@fjordlinjen.example", "Fjordlinjen Partners", "Head of Partnerships", "200-499"),
         "reject_with_reason", "seller title (partnership) on a large firm: vendor pitch, no link"),
        (_lead("FX18", "ray.diaz@smallshop.example", "Small Shop", "Owner Operator", "1-9"),
         "reject_with_reason", "below the size floor: rejected with the reported size in the reason"),
        (_lead("FX19", "mo.ali@bigfirm-llp.example", "Bigfirm LLP", "Finance Director", "500+"),
         "link", "200+ staff with every rule passed: link, assigned to Owen or Grace"),
        (_lead("FX20", "ivy.cole@eventscan-target.example", "Cole Advisory", "Controller", "50-199", form="event_scan"),
         "hold_for_jules", "not an inbound form: no link, Jules works it as today"),
        (_lead("FX21", f"win.back@{k['churned_dom']}", "Former Customer", "Finance Director", "50-199"),
         "link", "churned customer coming back: treated as a prospect (win-back) by design; Renata to confirm"),
        (_lead("FX22", "pat.lowe@discountbuilders.example", "Discount Builders", "Operations Manager", "50-199"),
         "link", "company name holds a price word, but the reply never carries the company (REVIEW_J M1): the link is clean"),
    ]
    hist = pd.DataFrame([
        _lead("FXH5", "jo.ward@ashcombeadvisory.example", "Ashcombe Advisory", "Controller", "50-199", when=WHEN - pd.Timedelta(days=31)),
        _lead("FXH6", "lee.chan@harrowgate-legal.example", "Harrowgate Legal", "Office Manager", "20-49", when=WHEN - pd.Timedelta(days=29)),
    ], columns=COLS)
    cand = pd.DataFrame([c[0] for c in cases], columns=COLS)
    for df in (cand, hist):
        df["created_at"] = pd.to_datetime(df["created_at"])
        df["first_response_at"] = pd.to_datetime(df["first_response_at"])
    return cand, hist, [(c[0]["lead_id"], c[1], c[2]) for c in cases], k


def classify(con, cfg=None, **kw):
    """Classify the fixtures against the real data room plus the fixture history."""
    import rules  # noqa: PLC0415
    cand, hist, exp, k = build(con)
    con.register("fx_cand", cand)
    con.register("fx_hist", hist)
    df = rules.classify(con, "SELECT * FROM fx_cand",
                        "SELECT * FROM sales.leads UNION ALL BY NAME SELECT * FROM fx_hist", cfg=cfg, **kw)
    import desk  # noqa: PLC0415
    return desk.finalize(df), exp, k


# Pressure test 4: auto-booked call scenarios for the bar, rows in bar.COLS order:
# (call_id, lead_id, booked_at, meeting_at, mark, marked_at, mark_type). Meetings are the day after booking unless said.
def bar_calls_ok():
    """20 calls over four weeks, 2 not-fit (typed 'other'), each marked an hour after its meeting: the bar holds."""
    base = pd.Timestamp("2026-11-02 10:00")
    out = []
    for i in range(20):
        b = base + pd.Timedelta(days=i)
        m = b + pd.Timedelta(days=1)
        bad = i in (5, 14)
        out.append((f"C{i:02d}", f"L{i:02d}", b, m, "not_fit" if bad else "fit", m + pd.Timedelta(hours=1), "other" if bad else None))
    return out


def bar_calls_unmarked():
    """Same as ok, but the calls booked 16, 17, 18 Nov (meetings 17, 18, 19 Nov 10:00) are never marked. Each counts as
    not-fit 2 days after its MEETING: 19, 20, 21 Nov 10:00. With C05 that is 2 on 19 Nov (holds) and 3 at 20 Nov 10:00:
    off at that moment."""
    calls = bar_calls_ok()
    for i in (14, 15, 16):
        cid, lid, b, m, *_ = calls[i]
        calls[i] = (cid, lid, b, m, None, None, None)
    return calls


def bar_calls_student():
    """One student booked 5 Nov 09:00, met at 14:00, marked not-fit/student at 15:00, after 6 fit calls: off at 15:00."""
    calls = [c for c in bar_calls_ok() if c[4] == "fit"][:6]
    calls.append(("CST", "LST", pd.Timestamp("2026-11-05 09:00"), pd.Timestamp("2026-11-05 14:00"), "not_fit",
                  pd.Timestamp("2026-11-05 15:00"), "student"))
    return calls


def bar_calls_far_meetings():
    """Three calls booked 2 Nov for meetings on 9 Nov, never marked. The clock starts at the meeting: they count on
    11 Nov 10:00, not on 4 Nov."""
    return [(f"CF{i}", f"LF{i}", pd.Timestamp("2026-11-02 10:00"), pd.Timestamp("2026-11-09 10:00"), None, None, None)
            for i in range(3)]


def bar_calls_untyped(n: int):
    """n not-fit marks with no type (a booked student the AE did not label): the first one switches links off
    (fail-safe zero tolerance until a type is added, REVIEW_J B3)."""
    return [(f"CU{i}", f"LU{i}", pd.Timestamp("2026-11-03 10:00") + pd.Timedelta(days=i),
             pd.Timestamp("2026-11-04 10:00") + pd.Timedelta(days=i), "not_fit",
             pd.Timestamp("2026-11-04 11:00") + pd.Timedelta(days=i), None) for i in range(n)]
