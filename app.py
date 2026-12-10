"""Collections Desk: the morning queue (workstream E).

Run:  make -C tool run        (or: sh tool/run.sh)

Reads tool/build/collections.duckdb read only and tool/build/out/*.parquet.
Writes only tool/state/actions.db and tool/outbox/. Never sends email.
Every number on screen comes from a DuckDB query (queue_data.sql).
Deep links: ?screen=marcus|dana|am|sent|held&as_of=YYYY-MM-DD
"""
from __future__ import annotations

import datetime as dt
import re
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parent / "collections"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "renewals"))
sys.path.append(str(Path(__file__).resolve().parent / "leads"))  # appended: renewals/ and leads/ both have replay.py
import ai_reader  # noqa: E402
import queue_data as q  # noqa: E402

st.set_page_config(page_title="Collections Desk", layout="wide")
st.markdown("""
<style>
  .block-container {max-width: 1120px; padding-top: 2rem;}
  h2, h3, h4 {font-weight: 600; letter-spacing: -0.01em;}
  .muted {color: #5f6368; font-size: 0.92rem;}
  .line {font-size: 1.02rem; margin: 0.1rem 0 0.4rem 0;}
  .policy {border-left: 3px solid #c9ced6; padding: 0.1rem 0 0.1rem 0.8rem; color: #3c4043; font-size: 0.9rem; margin: 0.4rem 0;}
  .tag {display: inline-block; font-size: 0.75rem; padding: 0.05rem 0.5rem; border-radius: 10px;
        background: #eef1f5; color: #3c4043; margin-right: 0.4rem;}
  .tag.warn {background: #fdf1dc; color: #7a4b00;}
  .tag.synth {background: #f3e8fd; color: #5b2a86;}
  .tag.ok {background: #e6f4ea; color: #1e4620;}
  .status {padding: 0.55rem 0.9rem; border-radius: 6px; margin-bottom: 0.8rem; font-size: 0.95rem;}
  .status.on {background: #eef6ee; color: #1e4620;}
  .status.paused {background: #fbeaea; color: #7a1f1f; font-weight: 600;}
  .status.cover {background: #e8f0fe; color: #1a3a6b; font-weight: 600;}
  .status.ai {background: #f3e8fd; color: #4a2370;}
  .status.pilot {background: #fdf1dc; color: #7a4b00; font-weight: 600;}
  .quote {border-left: 3px solid #b39ddb; padding: 0.1rem 0 0.1rem 0.7rem; margin: 0.3rem 0; font-size: 0.95rem;}
  .ev h5 {margin: 0 0 0.2rem 0; font-size: 0.75rem; text-transform: uppercase; color: #5f6368; letter-spacing: 0.04em;}
  .ev p {margin: 0 0 0.15rem 0; font-size: 0.88rem;}
  .changes p {margin: 0 0 0.2rem 0; font-size: 0.93rem;}
  .footer {border-top: 1px solid #e3e6ea; margin-top: 2.5rem; padding-top: 0.8rem; color: #5f6368; font-size: 0.85rem;}
</style>""", unsafe_allow_html=True)

SCREENS = {"marcus": "Marcus: today", "dana": "Dana: calls and old holds", "am": "Account managers",
           "sent": "Sent log", "held": "Held", "disputes": "Disputes to fix", "ai_replay": "AI replay (test results, July to October)",
           "renewals": "Renewals (pilot)", "leads": "Lead Desk (SAL-1)"}
EXTRAS = ("renewals", "leads")


def money(x) -> str:
    return "" if x is None or pd.isna(x) else f"${x:,.0f}"


def day(x) -> str:
    return "" if x is None or pd.isna(x) else pd.Timestamp(x).strftime("%d %b")


def esc(s) -> str:
    if s is None or (isinstance(s, float) and pd.isna(s)):
        return ""
    return str(s).replace("<", "&lt;").replace("$", "&#36;")


def html(s: str):
    st.markdown(s, unsafe_allow_html=True)


def rows(df, col, val) -> pd.DataFrame:
    """The rows of df whose col equals val: a keyed lookup for one card (no count or sum, so no DuckDB round trip;
    a Marcus morning makes several hundred of these and each SQL call costs tens of milliseconds)."""
    if df is None or not len(df) or col not in df.columns:
        return pd.DataFrame(columns=getattr(df, "columns", []))
    return df[df[col] == val].reset_index(drop=True)


def text(v) -> str:
    """A cell as text: None and NaN are empty."""
    return "" if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v)


def plural(n, word: str, many: str | None = None) -> str:
    """ "1 day", "2 days"; "1 receipt", "3 receipts". """
    n = int(n)
    return f"{n} {word if n == 1 else (many or word + 's')}"


def _stat_tuple(p) -> tuple:
    try:
        s_ = Path(p).stat()
        return (str(p), s_.st_mtime_ns, s_.st_size)
    except OSError:
        return (str(p), None, None)


# ------------------------------------------------------------------ sidebar
# The URL (?screen=, ?user=, ?as_of=) seeds the sidebar widgets ONCE per session; after that each widget owns its
# value through its key. The old code passed index=/value= from the URL on every run and rewrote the URL at the end of
# every run, so a widget's identity (Streamlit hashes index= into the id of a widget without a key) changed one run
# after each change: the next click on the old widget was dropped. A View click right after opening an expander
# (which does not rerun) never changed the screen (UI_AUDIT, open defect).
qp = st.query_params
ss = st.session_state
if "seeded" not in ss:
    ss.seeded = True
    try:
        ss.as_of = min(max(dt.date.fromisoformat(qp.get("as_of", str(q.AS_OF_DEFAULT))), q.MIN_DATE), q.MAX_DATE)
    except ValueError:
        ss.as_of = q.AS_OF_DEFAULT
    ss.screen = qp.get("screen", "marcus")
    ss.asked_user = qp.get("user")


def apply_toggle(setting_key, widget_key, inverted, user):
    """on_change for a sidebar switch (E2). Writes the setting and its one log row only when the stored value changes;
    a click that matches what is already stored (a fast double click, a stale tab) writes nothing."""
    want = bool(st.session_state[widget_key]) != inverted   # "Sending on" stores the inverse, sending_paused
    if q.setting(setting_key) != want:
        q.set_setting(setting_key, want, user, st.session_state.get("as_of", q.AS_OF_DEFAULT))


try:   # a bad leads/config.toml or Lead Desk module must never take down the Collections screens (REVIEW_J M4)
    import lead_tab  # noqa: PLC0415  (Lead Desk people: Jules, the four AEs, Renata)
    lead_people = lead_tab.people()
except Exception:  # noqa: BLE001
    lead_people = []
import auth  # noqa: E402  (v2: sign-in, collections/auth.py)
_owner = q._cfg().get("desk_owner") or "Priya Nair"
users = list(dict.fromkeys(q.known_users() + [_owner] + auth.account_managers() + lead_people))

# v2 sign-in (reviewer feedback, 10 Dec 2026): rights follow a signed-in name, not a name picked from a dropdown.
# Automated tests (tests/conftest.py sets DESK_TEST_SIGNIN=1) sign in from ?user= so they can open any screen.
if "auth_user" not in ss and __import__("os").environ.get("DESK_TEST_SIGNIN") == "1":
    ss.auth_user = ss.asked_user if ss.asked_user in users else users[0]
if "auth_user" not in ss:
    st.markdown("## Collections Desk")
    st.markdown("<p class='muted'>Ledgerline finance: collections and payment matching. Sign in to see your part of "
                "the queue.</p>", unsafe_allow_html=True)
    with st.form("signin", border=True):
        who_in = st.selectbox("Name", users, index=users.index(ss.asked_user) if ss.asked_user in users else 0)
        pw_in = st.text_input("Password", type="password")
        if st.form_submit_button("Sign in", type="primary"):
            if auth.verify(who_in, pw_in, users):
                ss.auth_user = who_in
                q.log_action(ss.as_of, "signin", "signed_in", who_in)
                st.rerun()
            st.error("That name and password do not match.")
    if auth.demo_on():
        st.info(f"Demo: every password is **{auth.demo_password()}**. Try Marcus Bell (his daily list), Dana Ruiz "
                "(VP Finance: the only one who can change supervised mode or the AI switch) or Priya Nair (runs the "
                "desk from 7 December). In use, each person sets their own password, or the desk sits behind the "
                "company's sign-in.")
    st.stop()
user = ss.auth_user

with st.sidebar:
    st.markdown("### Ledgerline Desk")
    WHO_HELP = ("Signed in. Rights follow this name: only Dana Ruiz changes supervised mode or the AI switch. Ravi "
                "Quill covers Marcus's queue when Marcus is out. Every action is logged with this name.")
    st.markdown("**Signed in as**", help=WHO_HELP)
    c_who, c_out = st.columns([3, 2], vertical_alignment="center")
    c_who.markdown(f"**{user}**")
    if c_out.button("Sign out", key="signout"):
        q.log_action(ss.as_of, "signin", "signed_out", user)
        del ss["auth_user"]
        st.rerun()
    # Renewals (pilot) is Dana's only until collections runs cleanly (COO); the AI replay is read-only, for anyone
    views = [k for k in SCREENS if k != "renewals" or q.renewals_tab_visible(user)]
    # v2: the hand-in is collections (FIN-1/FIN-2). The Lead Desk and Renewals were added late; they sit behind
    # "Show extras" so they do not crowd the main tool. Lead Desk people (Jules, the AEs, Renata) see theirs directly.
    if user not in lead_people:
        show_extras = st.toggle("Show extras (Lead Desk, Renewals)", key="show_extras",
                                value=ss.get("screen") in EXTRAS,
                                help="Built after the collections desk and replayed on the case data. Not the hand-in.")
        if not show_extras:
            views = [k for k in views if k not in EXTRAS]
    if ss.get("screen") not in views:
        ss.screen = views[0]
    st.markdown("**View**")
    screen = st.radio("View", views, format_func=SCREENS.get, key="screen", label_visibility="collapsed")
    st.divider()
    st.markdown("**Sending**")
    # E2: keyed toggles synced from the stored setting each run; the on_change handler logs a row only when the
    # stored value actually changes, so rapid clicks cannot write duplicate rows or leave the switch out of sync
    ss.tg_sending_on = not q.setting("sending_paused")
    st.toggle("Sending on", key="tg_sending_on", on_change=apply_toggle,
              args=("sending_paused", "tg_sending_on", True, user),
              help="The global off switch. Anyone can use it. Off stops every message, clicked or automatic.")
    st.caption(f"Anyone can turn sending off. Owner: {q.switch_owner()}.")
    ss.tg_supervised = q.setting("supervised")
    st.toggle("Supervised mode", key="tg_supervised", disabled=not q.is_dana(user), on_change=apply_toggle,
              args=("supervised", "tg_supervised", False, user),
              help="On: every reminder waits for one click. Only Dana turns this off, after two clean weeks.")
    st.divider()
    # AI ticket reader (COO 2026-12-04): Legal's written sign-off is the condition, Dana owns the switch. Off, Shadow
    # (labels shown, nothing changes) or Holds live (AI can only add holds). Enforced in q.set_ai_mode too.
    st.markdown("**AI ticket reader**")
    ai_now = q.ai_mode()
    ai_cleared = q.ai_legal_cleared()
    ai_pick = st.radio("AI ticket reader", list(ai_reader.MODES), format_func=ai_reader.MODE_LABELS.get,
                       index=list(ai_reader.MODES).index(ai_now), horizontal=True, label_visibility="collapsed",
                       disabled=not (ai_cleared and q.is_dana(user)),
                       help=("Waits for Legal's written sign-off on the data agreement."
                             if not ai_cleared else "Dana's switch. Shadow shows Claude's label beside the rules and "
                             "changes nothing; Holds live lets it add holds, never release or send."))
    st.caption(f"Off: {q.AI_WAITS}. Owner: {q.vp_finance()}." if not ai_cleared
               else f"Owner: {q.vp_finance()}. Every change is logged.")
    st.divider()
    # v2: measured time on the desk (collections/timing.py), so minutes per item stops being an assumption
    import timing  # noqa: PLC0415
    st.markdown("**Time on the desk**", help="Press Start when you begin the queue and Stop when you finish. Minutes "
                "per item is then measured from real sessions instead of assumed.")
    if ss.get("timer_start"):
        st.caption(f"Timing since {ss.timer_start[11:16]}.")
        if st.button("Stop", key="timer_stop"):
            r_ = timing.stop(user, ss.timer_start, q.actions())
            del ss["timer_start"]
            st.toast(f"{r_['minutes']} min, {r_['items']} items.")
            st.rerun()
    elif st.button("Start", key="timer_start_btn"):
        ss.timer_start = dt.datetime.now().isoformat(timespec="seconds")
        st.rerun()
    tm = timing.summary()
    st.caption(f"Last 7 days: {tm['minutes']:.0f} min over {tm['sessions']} sessions, {tm['items']} items"
               + (f", {tm['per_item']} min per item (measured)." if tm["per_item"] else ".")
               + " The 1.62 h a week estimate assumed minutes per item.")
    st.divider()
    st.markdown("**Demo replay: morning of**", help="For the demo only. Replays any morning using data dated on or "
                "before it.")
    as_of = st.date_input("Demo replay: morning of", key="as_of", min_value=q.MIN_DATE, max_value=q.MAX_DATE,
                          label_visibility="collapsed")
    st.caption("Nothing leaves this machine: a send only writes an email file to the outbox folder.")

if ai_pick != ai_now:
    try:
        q.set_ai_mode(ai_pick, user, as_of)
    except ValueError as e:
        st.sidebar.error(f"Not changed: {e}.")
    else:
        st.rerun()
# written only when a value changed (the URL is a bookmark of the current view, never read back after the seed)
for k_, v_ in {"screen": screen, "as_of": str(as_of)}.items():
    if st.query_params.get(k_) != v_:
        st.query_params[k_] = v_


@st.cache_data(show_spinner="Rebuilding the queue for this morning...", max_entries=12)
def load(as_of_s: str, key: tuple):
    """Cached per morning. key is q.load_key: the action log rows the engine reads for that morning, the build
    outputs, config, plans, templates and the AI mode. Any click that changes the state changes the key, so the
    Bundle is rebuilt; a rerun with no change (a screen switch, an expander) is a cache hit."""
    return q.load(as_of_s)


def bundle(day_) -> q.Bundle:
    return load(str(day_), q.load_key(day_))


def yday() -> q.Bundle:
    """Yesterday's Bundle, loaded only by the screens that show "since yesterday"."""
    return bundle(as_of - dt.timedelta(days=1))


# Collections screens use the morning's Bundle; the Lead Desk and Renewals do not, so they skip the queue build
COLLECTIONS = ("marcus", "dana", "am", "sent", "held", "disputes", "ai_replay")
b = items = hold_df = head = crossed_df = None
sees_top50 = False
_fresh = False


def refresh():
    """The morning's queue from the (cached) Bundle, and the page-load checks. Runs once per full run and again at the
    start of every screen-fragment rerun, so a click inside a screen sees the state it just wrote."""
    global b, items, hold_df, head, crossed_df, sees_top50, _fresh
    b = bundle(as_of)
    q.log_tone_failures(b)      # drafts that failed the tone guard this morning, for the graduation tracker
    q.check_auto_reverts(b)     # the next-morning check: a wrong chase reverts a graduated template to supervised
    q.check_rewatch(b)          # a template edited during the returning owner's re-watch starts a fresh count
    q.run_auto_sends(b, user)   # a backup's first cover day after 60 days puts graduated templates on his click
    crossed_df = q.crossed_rows(b)   # crossed-payment notes owed this morning (drafted once per page load)
    items = q.marcus_items(b, crossed_df)
    hold_df = q.holds(b)
    head = q.headline(b, items)
    # Top 50 accounts are Dana's. Anyone who is neither Dana nor an account manager (Marcus) never sees them:
    # not in changes, holds, the Dana screen or the account-manager questions. Honor system: the name is typed.
    # Ravi (covering for Marcus) gets Marcus's view rules: no top 50.
    sees_top50 = q.sees_top50(user, b.unpaid)
    if not sees_top50:
        hold_df = q.sql("SELECT * FROM h WHERE NOT is_top50", h=hold_df)
    _fresh = True


if screen in COLLECTIONS:
    refresh()


def rerun():
    """After a click inside a screen: rerun only that screen (st.fragment). It rebuilds its data first (refresh)."""
    st.rerun(scope="fragment")


# ------------------------------------------------------------------ header
st.header(SCREENS[screen], anchor=False)
AI_DATE = ai_reader.cache_date()
RETURNING = None
if screen not in COLLECTIONS:
    html(f"<span class='muted'>Morning of {as_of.strftime('%A %d %B %Y')} (demo replay date).</span>")
else:
    hm = q.maya_metrics(b)   # the same SQL as Dana's month-end card, at this morning
    html(f"<span class='muted'>Morning of {as_of.strftime('%A %d %B %Y')}. Overdue before matching receipts: "
         f"{money(head['overdue_amount'])} across {int(head['n_overdue'])} invoices. After matching the bank's "
         f"unapplied receipts: {money(hm['overdue_after_matching'])} across {int(hm['n_overdue'])}.</span>",
         )
    if q.setting("sending_paused"):
        html("<div class='status paused'>Sending is OFF. Nothing goes out, clicked or automatic, until someone turns it back on.</div>")
    elif q.setting("supervised"):
        html(f"<div class='status on'>Sending is on, supervised: every reminder waits for one click from Marcus, then goes at "
             f"the {q.release_label()} release if it is still unpaid.</div>")
    else:
        html(f"<div class='status on'>Sending is on, automatic: courtesy, day 7 and failed card reminders outside the top 50 "
             f"go out without a click at the {q.release_label()} release, if still unpaid and if every invoice in the email "
             f"passes the checks and the email total is at most {money(q.graduation_cap())}. Day 21, day 45, second "
             "reminders and calls always wait for Marcus. Use the switch on the left to stop everything.</div>")
    if b.ai_mode == "live":
        live_note = ("live AI reads tickets the saved labels do not hold" if ai_reader.live_allowed(q._cfg())
                     else "no API key is set, so no live AI call is made")
        html(f"<div class='status ai'>AI reader ON, holds live (saved labels from {esc(AI_DATE)}; {live_note}). The AI "
             "can only add holds: it never releases, sends or removes anything the rules held.</div>")
    elif b.ai_mode == "shadow":
        html(f"<div class='status ai'>AI reader in SHADOW (saved labels from {esc(AI_DATE)}): Claude's label and its "
             "quote are shown beside the rules decision. Nothing changes.</div>")
    cover = q.covering_banner(user)
    if cover:
        html(f"<div class='status cover'>{esc(cover)}</div>")
    cover_rw = q.cover_rewatch_banner(as_of, user) if cover else None
    if cover_rw:
        html(f"<div class='status pilot'>{esc(cover_rw)}</div>")
    RETURNING = q.rewatch_banner(as_of)
    for rv in q.recent_reverts(as_of).itertuples():
        html(f"<div class='status paused'>Auto-send for {esc(rv.template_id.replace('_', ' '))} reverted to supervised on "
             f"{pd.Timestamp(rv.as_of):%d %b}: {esc(rv.note)}. Every {esc(rv.template_id.replace('_', ' '))} reminder waits "
             f"for a click again.</div>")
    if b.uses_fixtures:
        st.info("Interim data for: " + ", ".join(b.uses_fixtures) + ". A stand-in fills these until the decision "
                "engine writes its output for this date. Sources are listed under Reconciliation checks at the bottom.")


def since_yesterday(filter_sql_kinds=None, title="Since yesterday"):
    ch = q.changes(b, yday())
    if not sees_top50:
        ch = q.sql("SELECT * FROM ch WHERE NOT is_top50", ch=ch)
    if filter_sql_kinds:
        ch = q.sql(f"SELECT * FROM ch WHERE kind IN {tuple(filter_sql_kinds)}", ch=ch)
    with st.container(border=True):
        html(f"**{title}**")
        if not len(ch):
            html("<span class='muted'>Nothing changed.</span>")
            return
        lines = [f"<p><b>{esc(r.customer_name)}</b> {r.invoice_id} {money(r.amount)}: {esc(r.what)}</p>"
                 for r in ch.head(5).itertuples()]
        html("<div class='changes'>" + "".join(lines) + "</div>")
        if len(ch) > 5:
            with st.expander(f"All {len(ch)} changes"):
                st.dataframe(ch[["customer_name", "invoice_id", "amount", "what"]], hide_index=True, width="stretch")


# ------------------------------------------------------------------ details (one click below)
def details(inv_id=None, payment_id=None, rule_id=None, extra=None):
    with st.expander("Details"):
        cols = []
        if inv_id:
            r = rows(b.unpaid, "invoice_id", inv_id)
            if len(r):
                r = r.iloc[0]
                cols.append(("Invoice", [f"{inv_id}, {esc(r.type)}, {money(r.amount)}",
                                         f"Issued {day(r.issue_date)}, due {day(r.due_date)}",
                                         f"{int(r.days_past_due)} days past due, {esc(r.payment_method)}"]))
                h = rows(b.pay_hist, "customer_id", r.customer_id)
                pay = [f"{m.payment_id} ({m.band}): {esc(m.reasons)}" for m in
                       rows(b.match_candidates, "invoice_id", inv_id).itertuples()]
                pay = pay or ["No unapplied receipt points at this invoice."]
                if len(h):
                    pay.append(f"Paid {int(h.iloc[0].n_paid)} before, median {esc(h.iloc[0].median_days_late)} days late")
                cols.append(("Payment", pay))
                sg = b.ticket_signals
                sg = (sg[(sg.invoice_id == inv_id) | ((sg.customer_id == r.customer_id) & sg.invoice_id.isna())]
                      [["ticket_id", "signal", "evidence_quote"]].drop_duplicates() if len(sg) else sg)
                tk = [f"{s.ticket_id} {s.signal}: \"{esc(s.evidence_quote)}\"" for s in sg.itertuples()]
                if b.ai_mode != "off":   # shadow or live: the rules label beside Claude's, with the quote
                    tk += [ai_line(t) for t in q.sql("""SELECT DISTINCT ticket_id FROM l WHERE customer_id = ?
                                                          AND ai_signal <> 'unrelated' ORDER BY 1""",
                                                       [r.customer_id], l=b.ai_labels).ticket_id]
                cols.append(("Ticket", tk or ["No ticket disputes or escalates this."]))
                ct = [f"{esc(r.contact_name)}, {esc(r.contact_role)}", esc(r.contact_email), f"AM: {esc(r.account_manager)}"]
                if pd.notna(r.contact_is_stale) and bool(r.contact_is_stale):
                    ct.append(f"<span class='tag warn'>departed contact still on emails: {esc(r.stale_contacts)}</span>")
                cols.append(("Contact", ct))
        if cols:
            for c, (k, lines) in zip(st.columns(len(cols)), cols):
                c.markdown("<div class='ev'><h5>" + k + "</h5>" + "".join(f"<p>{x}</p>" for x in lines) + "</div>",
                           unsafe_allow_html=True)
        if rule_id is not None:
            d = rows(b.decisions, "invoice_id", inv_id)
            if len(d):
                d = d.iloc[0]
                src = f" ({esc(d.policy_source)})" if d.policy_source is not None and not pd.isna(d.policy_source) else ""
                html(f"<div class='policy'>Policy: \"{esc(d.policy_quote)}\"{src}</div>")
                html(f"<span class='muted'>Rule {d.rule_id}. Evidence: {esc(d.evidence_ids) or 'none'}. "
                     f"Owner: {esc(d.owner)}.</span>")
        if extra:
            extra()


def ai_line(ticket_id) -> str:
    """Rules label beside Claude's saved label and its verbatim quote (shadow and live)."""
    r = q.sql("SELECT * FROM l WHERE ticket_id = ? LIMIT 1", [ticket_id], l=b.ai_labels)
    if not len(r):
        return f"{ticket_id}: no AI label saved"
    r = r.iloc[0]
    chk = "" if bool(r.check_ok) else f" <span class='tag warn'>AI read failed check: {esc(r.check_reason)}</span>"
    return (f"{ticket_id} <span class='tag'>rules: {esc(r.rule_signal)}</span><span class='tag synth'>AI: "
            f"{esc(r.ai_signal)} {float(r.ai_confidence):.2f}</span>\"{esc(r.ai_quote)}\"{chk}")


def draft_of(inv_id):
    d = rows(b.drafts, "invoice_id", inv_id)
    return d.iloc[0] if len(d) else None


def try_send(inv_id, d, subj, body, action, key):
    """A click queues the send for the release; nothing is sent now (the release re-checks the day's receipts)."""
    try:
        r = q.queue_send(as_of, inv_id, key, action, user, d.to_name, d.to_email, subj, body,
                         template_id=d.get("template_id"))
    except RuntimeError:
        st.error("Sending is off. Turn it on in the sidebar first.")
        return
    except ValueError as e:
        st.error(str(e).capitalize() + ".")
        return
    if r.get("release_on") and str(r["release_on"]) != str(as_of):
        st.session_state["flash"] = (f"{inv_id} is queued for the {q.release_text(as_of, r['release_on'])}, not "
                                     f"today: {r.get('why_later') or 'today has no release left'}.")
    rerun()


# ------------------------------------------------------------------ Marcus
SEND_CAP = 5   # Ready to send lists this many, then Show all (a day-one pile is 30 or more)

def screen_marcus():
    if st.session_state.get("flash"):
        st.warning(st.session_state.pop("flash"))
    if RETURNING:
        html(f"<div class='status pilot'>{esc(RETURNING)}</div>")
    decide = q.sql("SELECT * FROM i WHERE kind <> 'send_click'", i=items)
    clicks = q.sql("SELECT * FROM i WHERE kind = 'send_click'", i=items)
    html(f"<p class='line'><b>{int(head['n_items'])} things today, about {head['minutes']:.0f} minutes.</b> "
         f"<span class='muted'>Top 50 accounts are with Dana; disputes wait on the account managers.</span></p>")
    since_yesterday(["new_hold", "new_escalate", "new_human_review", "released", "paid"])
    if not len(items):
        st.success("Nothing needs you this morning.")
    for it in decide.itertuples():
        with st.container(border=True):
            {"receipt": item_receipt, "phone": item_phone, "review": item_review,
             "tone_fail": item_review, "ticket_read": item_ticket_read, "plan_missed": item_plan_missed,
             "crossed_note": item_crossed, "ai_hold": item_ai_hold, "ai_check": item_ai_check}[it.kind](it)
    if len(clicks):
        html(f"#### Ready to send ({len(clicks)})")
        html(f"<span class='muted'>Supervised mode: each reminder waits for one click. A click queues it for the "
             f"{q.release_label()} release, after the day's bank and Stripe receipts; it is not sent at once. Open Details to read it.</span>")
        first_run_batches()
        show_all = len(clicks) <= SEND_CAP or st.toggle(f"Show all {len(clicks)}", key="show_all_sends")
        for it in (clicks if show_all else clicks.head(SEND_CAP)).itertuples():
            item_send(it)
        if not show_all:
            html(f"<span class='muted'>{len(clicks) - SEND_CAP} more below the first {SEND_CAP}: turn on Show all "
                 "to list them.</span>")
    release_queue()
    if b.ai_mode == "shadow":
        shadow_section()
    html(f"<p class='muted'>Minutes assumed per item: match {q.MINUTES['receipt']}, review {q.MINUTES['review']}, "
         f"tone fix {q.MINUTES['tone_fail']}, phone call {q.MINUTES['phone']}, supervised send {q.MINUTES['send_click']}.</p>")


def item_ai_hold(it, lane="marcus"):
    """An AI-added hold, quoted words inline, one-click Release (Maya): no need to open the ticket for a false alarm."""
    r = q.sql("SELECT * FROM a WHERE item_key = ?", [it.item_key], a=q.ai_hold_items(b, lane))
    if not len(r):
        return
    r = r.iloc[0]
    k = it.item_key
    html(f"<span class='tag synth'>AI-added hold</span><p class='line'><b>{esc(r.customer_name)}</b>, "
         f"{esc(r.invoices)} ({money(r.amount)}). Rules alone: would not hold. AI reader: {esc(r.ai_label)}, "
         f"ticket {r.ticket_id}:</p><div class='quote'>\"{esc(r.ai_quote)}\"</div>")
    cols = st.columns([1.2, 2, 3])
    if cols[0].button("Release", key=k + "rel", type="primary",
                      help="False alarm: the quote is not a complaint. Ends only this AI hold; logged under your name."):
        q.release_ai_hold(as_of, r.ticket_id, user, r.invoice_id, r.ai_quote)
        rerun()
    if cols[1].button("Real complaint, keep", key=k + "keep",
                      help="The hold stays until someone releases it on the Held screen. Your call is recorded."):
        q.keep_ai_hold(as_of, r.ticket_id, user, r.invoice_id, r.ai_quote)
        rerun()
    cols[2].markdown("<span class='muted'>Leave it and the hold stays.</span>", unsafe_allow_html=True)


def item_ai_check(it):
    """An AI read that failed the rules' checker after one retry: shown, never a hold."""
    r = q.sql("SELECT * FROM c WHERE item_key = ?", [it.item_key], c=q.ai_check_failures(b))
    if not len(r):
        return
    r = r.iloc[0]
    html(f"<span class='tag warn'>AI read failed check</span><p class='line'>{esc(r.customer_name)}, ticket "
         f"{r.ticket_id}: the AI said {esc(r.ai_signal)} but {esc(r.check_reason)}. No hold was added. Read the "
         "ticket yourself if it matters.</p>")
    if st.button("Noted", key=it.item_key + "ok"):
        q.log_action(as_of, it.item_key, "ai_check_noted", user, None, r.check_reason)
        rerun()


@st.cache_data(show_spinner="Running the AI reader beside the rules...")
def ai_effect_cached(as_of_s: str, assume_read: bool, key: tuple):
    return q.ai_effect(as_of_s, assume_read)


def shadow_section():
    """Shadow: what Holds live would add this morning, judged by Marcus (real complaint or false alarm). Changes
    nothing; the call goes to the labelled examples."""
    eff = ai_effect_cached(str(as_of), False, q.load_key(as_of))
    added = q.sql("""SELECT * FROM a WHERE 'aishadow:' || split_part(tickets, ',', 1) NOT IN (SELECT item_key FROM c)
                     AND NOT coalesce(is_top50, false)""",
                  a=eff["added"].merge(b.unpaid[["invoice_id", "is_top50"]], on="invoice_id", how="left"),
                  c=q.cleared(as_of))
    html(f"#### AI shadow: would have held ({len(added)})")
    html("<span class='muted'>Shadow mode changes nothing. Is the quote a real complaint about the invoice or the "
         "service? Your call is recorded for the go-live decision.</span>")
    for r in added.itertuples():
        tid = r.tickets.split(",")[0]
        with st.container(border=True):
            html(f"<p class='line'><b>{esc(r.customer_name)}</b>, {r.invoice_id} ({money(r.amount)}). Rules: "
                 f"{esc(r.rules_rule)}. AI: {esc(r.ai_label)}, ticket {tid}:</p><div class='quote'>\"{esc(r.ai_quote)}\"</div>")
            c1, c2, _ = st.columns([1.3, 1, 3])
            if c1.button("Real complaint", key=f"aishadow:{tid}:{r.invoice_id}real"):
                q.judge_shadow(as_of, tid, user, True, r.invoice_id, r.ai_quote)
                rerun()
            if c2.button("False alarm", key=f"aishadow:{tid}:{r.invoice_id}false"):
                q.judge_shadow(as_of, tid, user, False, r.invoice_id, r.ai_quote)
                rerun()


def release_queue():
    """Sends approved today, waiting for the release, and what the release did with them."""
    pend = q.pending_sends(as_of)
    later = q.later_sends(as_of)
    if not len(pend) and not len(later):
        return
    rl = q.release_label()
    today_q = q.sql("SELECT * FROM p WHERE status = 'queued'", p=pend)
    # review H, finding 4: an approval after today's release (or after its customer's email went today) is shown
    # here with the day it goes
    waiting = pd.concat([today_q, later], ignore_index=True) if len(later) else today_q
    html(f"#### Queued for {rl} release ({len(waiting)})")
    html(f"<span class='muted'>Nothing goes out before {rl}. One email per customer and reminder: a second Send for the "
         "same customer joins the email already queued and it is rewritten to name only the invoices you approved. "
         "Then each invoice is checked again against the day's receipts (including a receipt from the same payer for "
         "the exact amount); a paid one is dropped from its email, and the email is dropped if none is left. An email "
         "you edited is never rewritten: a plain Send on another invoice of that customer is refused, and if an "
         "invoice in it is paid or held before the release, nothing goes and the rest come back to your list. An "
         "approval after the release has run, or after that customer's email went today, waits for the next "
         "working day's release.</span>")
    if len(waiting):
        st.dataframe(pd.DataFrame({"Invoice": waiting.invoice_id,
                                   "Invoices in this email": [", ".join(k.split(":")[1] for k in (g if isinstance(g, str) and g else ik).split(",") if k)
                                                              for g, ik in zip(waiting.group_keys, waiting.item_key)],
                                   "To": waiting.to_email, "Subject": waiting.subject,
                                   "Approved by": [q.approvers(r) for r in waiting.to_dict("records")],
                                   "Status": ["queued for " + q.release_text(as_of, q.release_day(r))
                                              for r in waiting.to_dict("records")]}),
                     hide_index=True, width="stretch")
    if len(today_q):
        if st.button(f"Run the {rl} release now", key="release_now",
                     help="Demo only. In use the release runs on its own at this hour (python collections/release.py)."):
            r = q.release(as_of, user, via="release button")
            if r["waiting"]:
                st.error("Sending is off, so nothing was released. The queue waits.")
            else:
                rerun()
    done = q.sql("SELECT * FROM p WHERE status <> 'queued' ORDER BY status, invoice_id", p=pend)
    if len(done):
        st.dataframe(pd.DataFrame({"Invoice": done.invoice_id, "To": done.to_email,
                                   "Result": done.status.map({"sent": "sent", "dropped": "dropped, not sent"}),
                                   "Why": done.note.map(plain_why)}), hide_index=True, width="stretch")


def first_run_batches():
    """Day one: the catch-up pile is approved one template group at a time, list in view, still supervised.
    Shown only while nothing has gone out on an earlier morning. Each message is its own .eml and log line."""
    if not (q.setting("supervised") and q.is_first_run(as_of)):
        return
    g = q.batch_groups(b, items)
    if not len(g):
        return
    with st.container(border=True):
        html("**First run: approve a group at once.** <span class='muted'>Nothing has gone out yet, so today's pile is "
             "the catch-up. Read the list, then one click sends that whole group. Still your approval, one group at "
             "a time. To leave one out, press Skip on its line below first.</span>")
        for tid, gg in g.groupby("template_id", sort=True):
            tot = q.count_sum(gg)
            with st.expander(f"{tid.replace('_', ' ').capitalize()}: {len(gg)} messages, {money(tot['amount'])}"):
                st.dataframe(pd.DataFrame({"Customer": gg.customer_name, "Invoice": gg.invoice_id,
                                           "Amount": gg.amount.map(money), "Days late": gg.days_past_due,
                                           "To": gg.to_email}), hide_index=True, width="stretch")
                st.caption(f"Sample, {gg.iloc[0].customer_name}: {gg.iloc[0].subject}")
                st.text(gg.iloc[0].body)
                if st.button(f"Send these {len(gg)} {tid.replace('_', ' ')} reminders at {q.release_label()}", key=f"batch:{tid}", type="primary"):
                    try:
                        q.batch_send(b, items, tid, user)
                    except RuntimeError:
                        st.error("Sending is off. Turn it on in the sidebar first.")
                    except ValueError as e:
                        st.error(str(e).capitalize() + ".")
                    else:
                        rerun()


def item_receipt(it):
    rc = rows(b.receipts, "payment_id", it.payment_id).iloc[0]
    c = q.sql("""SELECT m.invoice_id, u.customer_name, u.amount, u.due_date, u.days_past_due, m.band, m.score, m.reasons
                 FROM mc m LEFT JOIN u USING (invoice_id) WHERE m.payment_id = ? ORDER BY m.score DESC""",
              [it.payment_id], mc=b.match_candidates, u=b.unpaid)
    c = q.sql("SELECT * FROM c WHERE invoice_id IS NOT NULL", c=c)
    html(f"<span class='tag'>Match a payment</span><p class='line'>{esc(rc.payer_name)} paid {money(rc.amount)} on "
         f"{day(rc.received_date)} ({'memo &quot;' + esc(rc.memo) + '&quot;' if esc(rc.memo) else 'no memo'}). "
         f"It could pay {len(c)} invoices: pick one. "
         f"Reminders to them wait until you do.</p>")
    st.dataframe(pd.DataFrame({"Invoice": c.invoice_id, "Customer": c.customer_name, "Amount": c.amount.map(money),
                               "Due": c.due_date.map(day), "Days late": c.days_past_due}),
                 hide_index=True, width="stretch")
    k = it.item_key
    cols = st.columns([4, 1.2, 1.2], gap="small", vertical_alignment="center")
    pick = cols[0].selectbox("Pays invoice", list(c.invoice_id), key=k + "p", label_visibility="collapsed",
                             index=None, placeholder="Pick the invoice")
    if cols[1].button("Confirm match", key=k + "go", type="primary", disabled=not pick,
                      help=None if pick else "Pick the invoice this payment pays first."):
        q.log_action(as_of, k, "match_confirmed", user, pick, f"{it.payment_id} -> {pick}")
        q.append_cash_application(as_of, it.payment_id, pick, rc.amount, user)
        rerun()
    if cols[2].button("None of these", key=k + "no"):
        q.log_action(as_of, k, "match_rejected", user, None, f"{it.payment_id}: none of the candidates")
        rerun()
    html("<span class='muted'>Confirmed matches go on the cash application list, the list you apply in QuickBooks.</span>")

    def scores():
        st.dataframe(c[["invoice_id", "band", "score", "reasons"]], hide_index=True, width="stretch")
    details(extra=scores)


def hold_or_dismiss(it):
    """Hold or dismiss a review item with a reason. Written to the action log, which B's engine reads,
    so the item does not come back tomorrow: hold keeps the invoice held until someone releases it on
    the Held screen; dismiss means no reminder (or call) for this stage, and the next stage brings it back."""
    k = it.item_key
    with st.expander("Hold or dismiss, with a reason"):
        reason = st.text_input("Reason", key=k + "why", placeholder="Why: customer asked for a corrected invoice; "
                               "already spoke to them; contact confirmed elsewhere")
        c1, c2 = st.columns(2)
        act = None
        if c1.button("Hold", key=k + "hold", help="Keeps this invoice held until someone releases it on the Held screen."):
            act = "review_held"
        if c2.button("Dismiss", key=k + "dis", help="Nothing to do this time. The next reminder stage brings it back."):
            act = "review_dismissed"
        if act:
            try:
                q.hold_or_dismiss(as_of, k, it.invoice_id, act, user, reason)
            except ValueError as e:
                st.error(f"Not saved: {e}.")
            else:
                rerun()


def customer_of(inv_id):
    r = rows(b.inv, "invoice_id", inv_id)
    return r.customer_id.iloc[0] if len(r) else None


def customer_of_id(customer_id):
    r = q.sql("SELECT any_value(customer_name) AS n FROM i WHERE customer_id = ?", [customer_id], i=b.inv)
    return r.n.iloc[0] if len(r) and isinstance(r.n.iloc[0], str) else customer_id


def plan_button(inv_id, key, col=None):
    """One click: the whole account goes on hold with the reason "payment plan" (Marcus or Dana only)."""
    target = col or st
    if not q.may_hold_account(user):
        return
    if target.button("Payment plan", key=key + "plan",
                     help="Holds the whole account with the reason \"payment plan\": every reminder and call to this "
                          "customer stops until someone releases it on the Held screen. Logged."):
        try:
            q.hold_account(as_of, customer_of(inv_id), user, q.PLAN_REASON, inv_id)
        except ValueError as e:
            st.error(f"Not saved: {e}.")
        else:
            rerun()


def replace_form(inv_id, key):
    """Marcus marks an invoice "replaced by INV-x": reminders stop on this one, holds move to the new one,
    and the reminder clock restarts from the new invoice's due date."""
    with st.expander("Reissued? Mark this invoice replaced"):
        c1, c2 = st.columns([2, 1])
        new = c1.text_input("Replaced by", key=key + "rnew", placeholder="INV-12345")
        if c2.button("Mark replaced", key=key + "rgo"):
            try:
                q.mark_replaced(b, inv_id, new, user)
            except ValueError as e:
                st.error(f"Not saved: {e}.")
            else:
                rerun()


def account_actions(it):
    plan_button(it.invoice_id, it.item_key)
    replace_form(it.invoice_id, it.item_key)


def item_plan_missed(it):
    d = q.sql("SELECT reason FROM d WHERE plan_item_key = ? LIMIT 1", [it.item_key], d=b.decisions)
    reason = esc(d.reason.iloc[0]) if len(d) else ""
    html(f"<span class='tag warn'>Plan instalment missed</span><p class='line'>{esc(it.customer_name)}: {reason} "
         f"({money(it.amount)} on the account).</p>")
    k = it.item_key
    why = st.text_input("Reason", key=k + "why", placeholder="Spoke to them, paying Friday; or plan broken")
    c1, c2 = st.columns(2)
    for col, keep, label in ((c1, True, "Keep the plan"), (c2, False, "End the plan, reminders resume")):
        if col.button(label, key=k + str(keep), type="primary" if keep else "secondary"):
            try:
                q.review_plan_miss(as_of, k, user, keep, why)
            except ValueError as e:
                st.error(f"Not saved: {e}.")
            else:
                rerun()
    details(it.invoice_id, rule_id=True)


def item_ticket_read(it):
    tid = it.item_key.split(":", 1)[1]
    t = rows(b.ticket_signals, "ticket_id", tid).head(1)
    quote = esc(t.iloc[0].evidence_quote) if len(t) else ""
    html(f"<span class='tag warn'>Read this ticket</span><p class='line'>{esc(it.customer_name)} wrote ticket {tid}"
         f"{': &quot;' + quote + '&quot;' if quote else ''}. Nothing goes to this account until you read it "
         f"({money(it.amount)} paused).</p>")
    if b.ai_mode != "off":
        html(f"<p class='muted'>{ai_line(tid)}</p>")
    k = it.item_key
    cols = st.columns([1, 5], gap="small", vertical_alignment="center")
    if cols[0].button("Mark read", key=k + "go", type="primary",
                      help="Reminders to this account resume. To keep it held, use Hold below on any of its items."):
        q.mark_ticket_read(as_of, tid, user, it.invoice_id)
        rerun()
    cols[1].markdown("<span class='muted'>If it is a real complaint, hold the invoice below with a reason "
                     "before marking it read.</span>", unsafe_allow_html=True)
    hold_or_dismiss(it)
    plan_button(it.invoice_id, it.item_key)
    details(it.invoice_id, rule_id=True)


def item_phone(it):
    html(f"<span class='tag'>Call</span><p class='line'>Call {esc(it.customer_name)} about {it.invoice_id} "
         f"({money(it.amount)}, {int(it.days_past_due)} days late) and offer a payment plan.</p>")
    k = it.item_key
    cols = st.columns([3, 1])
    note = cols[0].text_input("Call note", key=k + "n", placeholder="Who you spoke to, what was agreed",
                              label_visibility="collapsed")
    if cols[1].button("Log call", key=k + "go", type="primary"):
        q.log_action(as_of, k, "call_logged", user, it.invoice_id, note)
        rerun()
    hold_or_dismiss(it)
    account_actions(it)
    details(it.invoice_id, rule_id=True)


def item_review(it):
    d = rows(b.decisions, "invoice_id", it.invoice_id).iloc[0]
    dr = draft_of(it.invoice_id)
    tag = "Fix the wording" if it.kind == "tone_fail" else "Read, then send"
    html(f"<span class='tag'>{tag}</span><p class='line'>{esc(it.customer_name)}, {it.invoice_id} "
         f"({money(it.amount)}): {esc(d.reason)}</p>")
    k = it.item_key
    if dr is None:
        html("<span class='muted'>No draft yet for this one.</span>")
        if st.button("Mark done", key=k + "go", type="primary"):
            q.log_action(as_of, k, "done", user, it.invoice_id)
            rerun()
    else:
        if it.kind == "tone_fail":
            st.warning(f"Tone check flagged: {dr.tone_flags}")
        subj = st.text_input(f"To {dr.to_name} <{dr.to_email}>", dr.subject, key=k + "s")
        body = st.text_area("Message", dr.body, height=180, key=k + "b", label_visibility="collapsed")
        if st.button("Send", key=k + "go", type="primary"):
            edited = (subj, body) != (dr.subject, dr.body)
            try_send(it.invoice_id, dr, subj, body, "edited_and_approved" if edited else "approved", k)
    hold_or_dismiss(it)
    account_actions(it)
    details(it.invoice_id, rule_id=True)


def item_send(it):
    dr = draft_of(it.invoice_id)
    d = rows(b.decisions, "invoice_id", it.invoice_id).iloc[0]
    stage = (text(d.get("stage")) or text(d.rule_id)).replace("_", " ")
    k = it.item_key
    with st.container(border=True):
        cols = st.columns([6, 1, 1, 1.4])
        cols[0].markdown(f"<p class='line'>{esc(stage).capitalize()} reminder to <b>{esc(it.customer_name)}</b>, "
                         f"{it.invoice_id}, {money(it.amount)}, to {esc(dr.to_email)}.</p>", unsafe_allow_html=True)
        if cols[1].button("Send", key=k + "go", type="primary"):
            try_send(it.invoice_id, dr, dr.subject, dr.body, "sent_on_click", k)
        if cols[2].button("Skip", key=k + "sk"):
            q.log_action(as_of, k, "skipped", user, it.invoice_id)
            rerun()
        plan_button(it.invoice_id, k, cols[3])

        def show():
            st.caption(f"Subject: {dr.subject}")
            st.text(dr.body)
            replace_form(it.invoice_id, k)
        details(it.invoice_id, rule_id=True, extra=show)


def item_crossed(it):
    """Crossed-payment note (COO 2026-12-04): one click queues it for the release, like any email."""
    r = q.sql("SELECT * FROM c WHERE item_key = ?", [it.item_key], c=crossed_df)
    if not len(r):
        return
    r = r.iloc[0]
    k = it.item_key
    cols = st.columns([6, 1, 1])
    courtesy = r.get("reminder_kind") == "courtesy"
    what = ("Paid after our courtesy note" if courtesy else "Payment crossed our reminder")
    note = ("Thank-you note for paying" if courtesy else "Thank-you note (our reminder crossed with the payment)")
    cols[0].markdown(f"<p class='line'>{what}: <b>{esc(it.customer_name)}</b>, {it.invoice_id}, "
                     f"{money(it.amount)}. {'Courtesy note' if courtesy else 'Reminder'} sent {day(r.reminder_date)}, "
                     f"payment received {day(r.received_date)} ({esc(r.matched_how)}). {note} to {esc(r.to_email)}.</p>",
                     unsafe_allow_html=True)
    if not bool(r.tone_pass):
        cols[0].error(f"Tone guard: {r.tone_flags}. Not sendable as written.")
    elif cols[1].button("Send", key=k + "go", type="primary"):
        try:
            q.queue_crossed(as_of, r.to_dict(), "sent_on_click", user)
        except RuntimeError:
            st.error("Sending is off. Turn it on in the sidebar first.")
            return
        rerun()
    if cols[2].button("Skip", key=k + "sk"):
        q.log_action(as_of, k, "skipped", user, it.invoice_id)
        rerun()
    with st.expander("Read the note"):
        st.caption(f"Subject: {r.subject}")
        st.text(r.body)


# ------------------------------------------------------------------ Dana
def screen_dana():
    if not sees_top50:
        html("<span class='muted'>This view is for Dana. Top 50 accounts are not shown to Marcus.</span>")
        return
    calls = q.dana_calls(b)
    old = q.dana_old_holds(hold_df)
    escs = q.escalations(b)
    ly = q.overdue_same_day_last_year(as_of)
    cs_old = q.count_sum(old)
    html(f"<p class='line'><b>{len(calls)} calls, {cs_old['n']:.0f} holds over {q.HOLD_TO_DANA_DAYS} days "
         f"({money(cs_old['amount'])}), {len(escs)} escalations.</b> <span class='muted'>Overdue today before matching "
         f"receipts {money(head['overdue_amount'])}; same day last year ({day(ly['day'])} {pd.Timestamp(ly['day']).year}) "
         f"{money(ly['amount'])}.</span></p>")
    me = q.month_end_for(as_of)
    mm = q.maya_metrics(bundle(me))
    ly = bundle(q.month_end_for(me.replace(year=me.year - 1)))
    mly = q.maya_metrics(ly)
    with st.container(border=True):
        html(f"**Month end {me:%d %b %Y}** <span class='muted'>(Maya's measures, after matching receipts)</span>")
        c1, c2, c3 = st.columns(3)
        med = lambda m: f"{m['median_days_late']:.1f}" if pd.notna(m["median_days_late"]) else "n/a"
        c1.metric("Overdue after matching", money(mm["overdue_after_matching"]),
                  help="Unpaid and past due, less invoices that a receipt already paid (auto-band match). Same cut-off every month end.")
        c2.metric("Median days late", med(mm), help="Median days past due over the invoices counted in the first figure.")
        c3.metric("Disputed (own line)", money(mm["disputed"]),
                  help="Part of the first figure that a ticket disputes, whether it is held or escalated. A solved ticket does not release it.")
        html(f"<span class='muted'>Same month end a year earlier ({pd.Timestamp(mly['day']):%d %b %Y}): "
             f"overdue after matching {money(mly['overdue_after_matching'])}, median {med(mly)} days late.</span><br>")
        html(f"<span class='muted'>How it ties: {mm['n_before_matching']:.0f} invoices overdue, "
             f"{money(mm['overdue_before_matching'])} (the overdue or failed list); less "
             f"{mm['n_matched']:.0f} already paid by an unapplied receipt, {money(mm['matched_amount'])}; "
             f"leaves {mm['n_overdue']:.0f} invoices, {money(mm['overdue_after_matching'])}. "
             f"{mm['n_disputed']:.0f} of them are disputed, {money(mm['disputed'])}, shown on its own line and still inside the total. "
             f"{plural(mm['n_pending_receipts'], 'receipt')} worth {money(mm['pending_receipts_amount'])} could pay "
             f"more than one invoice, so they wait for Marcus's pick and are not netted. "
             f"Ticket text starts 1 Jul 2026, so last year's disputed figure is not knowable.</span>")
    since_yesterday(["new_hold", "new_escalate", "released", "paid"])
    html("#### Calls: top 50 accounts")
    if not len(calls):
        html("<span class='muted'>No top 50 account is overdue.</span>")
    for r in calls.itertuples():
        k = f"call:{r.invoice_id}"
        with st.container(border=True):
            html(f"<p class='line'><b>{esc(r.customer_name)}</b> (rank {int(r.arr_rank)}), {r.invoice_id}. "
                 f"{esc(r.point)}</p>")
            cols = st.columns([3, 1, 1])
            note = cols[0].text_input("Call note", key=k + "n", label_visibility="collapsed",
                                      placeholder=f"Call {r.contact_name}, {r.contact_email}")
            if cols[1].button("Log call", key=k + "go", type="primary"):
                q.log_action(as_of, k, "call_logged", user, r.invoice_id, note)
                rerun()
            plan_button(r.invoice_id, k, cols[2])

            def after_call(inv=r.invoice_id, held=r.outcome in ("hold", "escalate")):
                dr = draft_of(inv)
                if dr is not None and not held:
                    st.caption(f"Follow-up draft for after the call, to {dr.to_email}")
                    st.text(dr.body)
            details(r.invoice_id, rule_id=True, extra=after_call)
    big = q.dana_big_calls(b)
    html(f"#### Large calls moved from Marcus ({len(big)})")
    html(f"<span class='muted'>The COO moved calls on invoices of ${q._cfg()['call_to_dana_min_amount']:,.0f} or more to you: no payment "
         "14 days after a reminder. Offer a plan if it helps; "
         "the Payment plan button holds the whole account.</span>")
    for r in big.itertuples():
        k = f"dec:{r.invoice_id}:{r.rule_id}"
        with st.container(border=True):
            html(f"<p class='line'><b>{esc(r.customer_name)}</b>, {r.invoice_id} ({money(r.amount)}, "
                 f"{int(r.days_past_due)} days late). {esc(r.reason)}</p>")
            cols = st.columns([3, 1, 1])
            note = cols[0].text_input("Call note", key=k + "n", label_visibility="collapsed",
                                      placeholder=f"Call {r.contact_name}, {r.contact_email}")
            if cols[1].button("Log call", key=k + "go", type="primary"):
                q.log_action(as_of, k, "call_logged", user, r.invoice_id, note)
                rerun()
            plan_button(r.invoice_id, k, cols[2])
    call_scenarios()
    reads = q.dana_ticket_reads(b)
    if len(reads):
        html("#### Tickets to read: top 50 accounts and tickets unread for 14 days")
        html("<span class='muted'>Nothing goes to these accounts until the ticket is read. A vague ticket never "
             "expires; one unread for 14 days comes to you.</span>")
        for r in reads.itertuples():
            k = f"ticket:{r.ticket_id}"
            with st.container(border=True):
                cols = st.columns([5, 1])
                cols[0].markdown(f"<p class='line'><b>{esc(r.customer_name)}</b>, {r.ticket_id}: {esc(r.reason)}</p>",
                                 unsafe_allow_html=True)
                if cols[1].button("Mark read", key=k + "go"):
                    q.mark_ticket_read(as_of, r.ticket_id, user, r.invoice_id)
                    rerun()
    long_plans = q.dana_plan_approvals(as_of)
    if len(long_plans):
        vp_max = q.plan_vp_max_days()
        html(f"#### Payment plans over {vp_max} days: needs CFO approval ({len(long_plans)})")
        html(f"<span class='muted'>Policy: the VP Finance approves plans up to {vp_max} days; longer needs the CFO role "
             "(held by the CEO). Reminders stay off while the plan runs either way.</span>")
        for r in long_plans.itertuples():
            k = r.item_key
            with st.container(border=True):
                cols = st.columns([4, 2, 1])
                cols[0].markdown(f"<p class='line'><b>{esc(customer_of_id(r.customer_id))}</b> ({r.customer_id}): "
                                 f"{int(r.instalments)} instalments, {money(r.total)}, {day(r.first_due)} to "
                                 f"{day(r.last_due)}. {esc(r.approval_note)}.</p>", unsafe_allow_html=True)
                note = cols[1].text_input("Note", key=k + "n", label_visibility="collapsed",
                                          placeholder="Approved by / CFO sign-off")
                if cols[2].button("Approve", key=k + "go"):
                    try:
                        q.approve_plan(as_of, r.customer_id, user, note)
                    except ValueError as e:
                        st.error(f"Not saved: {e}.")
                    else:
                        rerun()
    dana_ai_holds = q.ai_hold_items(b, "dana")
    if len(dana_ai_holds):
        html(f"#### AI-added holds: top 50 and older than {q.HOLD_TO_DANA_DAYS} days ({len(dana_ai_holds)})")
        for r in dana_ai_holds.itertuples():
            with st.container(border=True):
                item_ai_hold(r, lane="dana")
    ai_bar_panel()
    graduation_section()
    html(f"#### Holds older than {q.HOLD_TO_DANA_DAYS} days")
    html("<span class='muted'>Nobody has released these. Nudge the owner.</span>")
    if len(old):
        st.table(pd.DataFrame({"Customer": old.customer_name, "Invoice": old.invoice_id,
                               "Amount": old.amount.map(money), "Held for": old.age_days.map(lambda n: plural(n, "day")),
                               "Owner": old.owner.map(owner_name),
                               "Released when": [release_short(w, c) for w, c in
                                                 zip(old.reason_group, old.release_condition)]}),
                 hide_index=True)   # a static table wraps, so the release condition shows in full
    html("#### Held dollars by reason and age")
    t = q.holds_by_reason_age(hold_df)
    if len(t):
        t["Held"] = t.dollars.map(money)
        t["Over 30 days, $"] = t.dollars_over_30.map(money)
        st.dataframe(t.drop(columns=["dollars", "dollars_over_30"]), hide_index=True, width="stretch")
    html("#### Escalated")
    for r in escs.itertuples():
        k = f"dec:{r.invoice_id}:{r.rule_id}"
        with st.container(border=True):
            cols = st.columns([5, 1])
            cols[0].markdown(f"<p class='line'><b>{esc(r.customer_name)}</b>, {r.invoice_id} ({money(r.amount)}): "
                             f"{esc(r.reason)} With {esc(r.owner)}.</p>", unsafe_allow_html=True)
            if cols[1].button("Handled", key=k):
                q.log_action(as_of, k, "handed_over", user, r.invoice_id, f"with {r.owner}")
                rerun()


def call_scenarios():
    """Maya's call routing, replayed July to October (eval/run_eval.py outputs, read-only): what each split of the
    calls does to Marcus's week and Dana's. Every figure is a DuckDB query over the saved replay."""
    sc, daily, weekly = eval_file("eval_call_scenarios"), eval_file("eval_marcus_daily"), eval_file("eval_marcus_weekly")
    if sc is None:
        with st.container(border=True):
            html("**Call routing scenarios: July to October replay**")
            st.info(EVAL_PENDING)
        return
    t = q.sql("""SELECT regexp_replace(regexp_replace(scenario, '^[0-9]+ ', ''), '^BUILT: ', '') AS "Calls go",
                        CASE WHEN scenario LIKE '%BUILT%' THEN 'built' ELSE '' END AS "In the desk",
                        marcus_avg_h_week AS "Marcus, hours a week", marcus_worst_week_h AS "Marcus, worst week",
                        weeks_over_2_5h || ' of ' || weeks AS "Weeks over 2.5 h",
                        dana_added_h_week AS "Dana, added hours a week",
                        CAST(calls_to_dana AS INTEGER) AS "Calls to Dana",
                        CAST(calls_to_email AS INTEGER) AS "Calls made a second email"
                 FROM sc ORDER BY scenario""", sc=sc)
    with st.container(border=True):
        html("**Call routing scenarios: July to October replay** <span class='muted'>Read-only. What each way of "
             "splitting the calls does to Marcus's week (cash application included) and to Dana's.</span>")
        num = t.select_dtypes("float").columns   # st.table prints floats as 2.3400; show 2.34, as the grid did
        st.table(t.assign(**{c: t[c].map(lambda v: "" if pd.isna(v) else f"{v:g}") for c in num}),
                 hide_index=True)   # a static table wraps, so every column shows in full
        if daily is not None and weekly is not None:
            d = q.sql("SELECT avg_items, workdays FROM d WHERE policy = 'tool_rules'", d=daily)
            w = q.sql("""SELECT total_h_week_high, median_week_h, weeks_over_2_5h, weeks, worst_week_h, worst_week_of
                         FROM w WHERE policy = 'tool_rules'""", w=weekly)
            if len(d) and len(w):
                d, w = d.iloc[0], w.iloc[0]
                html(f"<span class='muted'>As built: Marcus averages {d.avg_items:.2f} items a working day over "
                     f"{int(d.workdays)} working days, and {w.total_h_week_high:.2f} hours a week (median week "
                     f"{w.median_week_h:.2f} h). {int(w.weeks_over_2_5h)} of {int(w.weeks)} weeks go over 2.5 hours; "
                     f"the worst is the week of {pd.Timestamp(w.worst_week_of):%d %b} ({w.worst_week_h:.2f} h), when "
                     "the July backlog's calls fell due.</span>")


def ai_bar_panel():
    """Read-only: the go-live bar for the AI reader, written in config before the shadow quarter (Maya), the shadow
    period, the calls so far, and the labelled examples (Dana may delete one; every deletion is logged)."""
    bar = ai_reader.shadow_bar(q._cfg())
    sh = q.shadow_status(as_of)
    with st.container(border=True):
        html("#### AI ticket reader: go-live bar (read-only)")
        state = ai_reader.MODE_LABELS[q.ai_mode()]
        html(f"<p class='muted'>Switch: <b>{esc(state)}</b>. "
             + ("Legal has signed off the data agreement." if q.ai_legal_cleared()
                else f"The switch {q.AI_WAITS}.") + "</p>")
        if bar:
            html("<div class='ev'>"
                 f"<p><b>Real complaint:</b> {esc(bar.get('real_complaint'))}.</p>"
                 f"<p><b>Judged by</b> {esc(bar.get('judged_by'))}; <b>checked by</b> {esc(bar.get('checked_by'))}.</p>"
                 f"<p><b>Weekly:</b> {esc(bar.get('weekly_review'))}</p>"
                 f"<p><b>Go-live rule:</b> {esc(bar.get('rule'))}</p>"
                 f"<p><b>Shadow period:</b> {int(sh['days'])} days. <b>Decision:</b> {esc(bar.get('decided'))} "
                 f"{esc(bar.get('zero_catches'))}</p></div>")
        started = sh.get("started")
        if started is not None and not pd.isna(started):
            html(f"<p class='muted'>Shadow started {day(started)} {pd.Timestamp(started).year}, decision due "
                 f"{day(sh['ends'])} {pd.Timestamp(sh['ends']).year}. So far: "
                 f"{plural(sh['real_catches'], 'real catch', 'real catches')} the rules missed, "
                 f"{plural(sh['false_alarms'], 'false alarm')}; bar met so far: "
                 f"{'yes' if sh['bar_met_so_far'] else 'no'}.</p>")
        else:
            html("<p class='muted'>Shadow has not started.</p>")
        ex = q.judgments()
        html(f"**Labelled examples ({len(ex)})** <span class='muted'>Ticket id, quoted sentence, call, who, when. "
             f"Never fed back into the reader; used only after the go-live decision, under Legal's sign-off. Kept "
             f"{q.retention_days()} days or until the ticket leaves the tickets export.</span>")
        for r in ex.itertuples():
            c1, c2 = st.columns([6, 1])
            c1.markdown(f"<p class='muted'>{r.ticket_id}: \"{esc(r.quote)}\" {esc(r.call)}, {esc(r.judged_by)}, "
                        f"{esc(r.judged_at)}</p>", unsafe_allow_html=True)
            if q.is_dana(user) and c2.button("Delete", key=f"aiexample:{r.example_id}"):
                try:
                    q.delete_judgment(as_of, r.example_id, user)
                except ValueError as e:
                    st.error(f"Not deleted: {e}.")
                else:
                    rerun()


def graduation_section():
    """Graduation to auto-send, per template (COO 2026-12-04; Maya: 30 clean sends, $25,000 cap)."""
    tr = q.graduation_tracker(b)
    cap = q.sql("SELECT CAST(? AS BIGINT) AS c", [q.graduation_cap()]).c.iloc[0]
    html("#### Graduation to auto-send")
    html(f"<span class='muted'>A template can go automatic after {int(tr.min_clean_sends.iloc[0]) if len(tr) else 30} "
         f"clean sends over 4 straight weeks in which every send was approved without an edit or a skip, with no "
         f"payer or disputer chased and no tone-check failure. Your click turns it on for that template only; auto "
         f"sends still wait for the {q.release_label()} release and its recheck. A reminder over {money(cap)} always "
         f"waits for Marcus's click. Any later wrong chase switches the template back to supervised on its own.</span>")
    if RETURNING:
        html(f"<div class='status pilot'>{esc(RETURNING)}</div>")
    for r in tr.itertuples():
        name = r.template_id.replace("_", " ")
        with st.container(border=True):
            if not r.eligible_template:
                cols = st.columns([6, 2])
                why = q.never_eligible_reason(r.template_id)
                cols[0].markdown(f"<p class='line'><b>{esc(name.capitalize())}</b>: never eligible"
                                 f"{' (' + esc(why) + ')' if why else ''}. Always supervised.</p>",
                                 unsafe_allow_html=True)
                continue
            cols = st.columns([6, 2])
            chased = f"{int(r.chased)} payers or disputers chased" + (f" ({esc(r.chased_cases)})" if r.chased else "")
            cols[0].markdown(
                f"<p class='line'><b>{esc(name.capitalize())}</b>: {int(r.weeks_in_row)} of 4 clean weeks in a row, "
                f"{int(r.clean_sends)} of {int(r.min_clean_sends)} clean sends, {chased}, "
                f"{int(r.tone_failures)} tone-check failures. <b>{esc(r.status)}</b>"
                + (f" <span class='muted'>Holiday week, not counted: w/c {esc(r.holiday_weeks)}.</span>"
                   if isinstance(r.holiday_weeks, str) and r.holiday_weeks else "")
                + (f"<br><span class='tag warn'>Returning owner</span> {esc(r.rewatch)}"
                   if isinstance(r.rewatch, str) and r.rewatch else "") + "</p>", unsafe_allow_html=True)
            if getattr(r, "rewatch_state", None) == "waiting for Dana":
                if cols[1].button("Sign off re-watch", key=f"rw:{r.template_id}", type="primary",
                                  help=f"Sent unchanged: {name} comes off the click again and keeps its count. Logged under your name."):
                    try:
                        q.rewatch_sign_off(as_of, r.template_id, user)
                    except ValueError as e:
                        st.error(f"Not saved: {e}.")
                    else:
                        rerun()
            elif r.can_approve:
                if cols[1].button("Approve auto-send", key=f"grad:{r.template_id}", type="primary",
                                  help=f"Turns on auto-send for {name} only. Logged under your name."):
                    try:
                        q.approve_auto(b, r.template_id, user)
                    except ValueError as e:
                        st.error(f"Not saved: {e}.")
                    else:
                        rerun()
            elif r.auto_on:
                if cols[1].button("Back to supervised", key=f"grad_off:{r.template_id}"):
                    try:
                        q.stop_auto(as_of, r.template_id, user)
                    except ValueError as e:
                        st.error(f"Not saved: {e}.")
                    else:
                        rerun()


# ------------------------------------------------------------------ Account managers
def screen_am():
    asks = q.am_asks(hold_df, as_of)
    html(f"<p class='line'><b>{len(asks)} yes/no questions about disputed invoices.</b> "
         f"<span class='muted'>A closed support ticket does not settle a dispute. Yes releases the hold; "
         f"No keeps it and asks again tomorrow. Ana Duarte is copied.</span></p>")
    for am, g in asks.groupby("account_manager", sort=True):
        html(f"#### {esc(am)} ({len(g)})")
        for r in g.itertuples():
            first = q.sql("""SELECT s.ticket_id, s.evidence_quote, t.created_at FROM s JOIN t USING (ticket_id)
                             WHERE s.invoice_id = ? ORDER BY t.created_at LIMIT 1""",
                          [r.invoice_id], s=b.ticket_signals, t=b.tickets)
            said = (f" on {day(first.iloc[0].created_at)}: \"{esc(first.iloc[0].evidence_quote)}\"" if len(first) else "")
            with st.container(border=True):
                html(f"<p class='line'><b>{esc(r.customer_name)}</b> disputed {r.invoice_id} ({money(r.amount)}){said} "
                     f"Held {int(r.age_days)} days. <b>Has it been corrected, or has the customer accepted it?</b></p>")
                if b.ai_mode != "off" and len(first):
                    html(f"<p class='muted'>{ai_line(first.iloc[0].ticket_id)}</p>")
                cols = st.columns([1.2, 1.6, 4], gap="small")
                if cols[0].button("Yes, release", key="amy" + r.invoice_id, type="primary"):
                    q.log_action(as_of, f"dec:{r.invoice_id}:{r.rule_id}", "hold_released", user, r.invoice_id,
                                 f"AM confirmed corrected or accepted (for {am})")
                    rerun()
                if cols[1].button("No, still disputed", key="amn" + r.invoice_id):
                    q.log_action(as_of, f"am:{r.invoice_id}:{as_of}", "am_still_disputed", user, r.invoice_id,
                                 f"answer for {am}")
                    rerun()


# ------------------------------------------------------------------ Sent log
HOW = {"sent_on_click": "One click", "batch_approved": "Day-one group click", "approved": "Read, then sent",
       "edited_and_approved": "Edited, then sent", "auto_sent": "Automatic", "crossed_note_sent": "Thank-you note"}


def sent_table(day_) -> int:
    s = q.sent_log(day_)
    if not len(s):
        return 0
    s = q.sql("""SELECT s.ts, u.customer_name, s.invoice_id, u.amount, s.action, s.user, s.note
                 FROM s LEFT JOIN u USING (invoice_id) ORDER BY s.ts""", s=s, u=b.inv)
    st.dataframe(pd.DataFrame({"Time": pd.to_datetime(s.ts).dt.strftime("%H:%M"), "Customer": s.customer_name,
                               "Invoice": s.invoice_id, "Amount": s.amount.map(money),
                               "How": s.action.map(lambda a: HOW.get(a, a.replace("_", " "))), "Approved by": s.user,
                               "Note": s.note}), hide_index=True, width="stretch", height=table_height(len(s)))
    return len(s)


def open_emails(df, title):
    """Each email as it was approved: to, subject, body (the text the release wrote to the outbox)."""
    if not len(df):
        return
    with st.expander(title):
        for r in df.itertuples():
            st.caption(f"{r.invoice_id} to {r.to_email}. Subject: {r.subject}")
            st.text(r.body)


def screen_sent():
    rl = q.release_label()
    html(f"<span class='muted'>Every email that left the desk, saved as an email file in the outbox. Spot-check and "
         f"flag anything wrong. Emails leave at the {rl} release; one paid during the day is dropped there and listed "
         "below.</span>")
    yd = as_of - dt.timedelta(days=1)
    st.subheader(f"Sent yesterday ({yd:%d %b})", anchor=False)
    n_y = sent_table(yd)
    if not n_y:
        html(f"<span class='muted'>Nothing was sent on {yd:%d %b}.</span>")
    open_emails(q.pending_sends(yd, "sent"), "Open an email sent yesterday")
    st.subheader(f"Sent today ({as_of:%d %b})", anchor=False)
    n_t = sent_table(as_of)
    queued = q.pending_sends(as_of, "queued")
    if not n_t:
        ready = int((items.kind == "send_click").sum()) if items is not None and len(items) else 0
        html(f"<span class='muted'>Nothing has left the desk yet today. "
             + (f"{plural(len(queued), 'email')} queued for the {rl} release (below)." if len(queued) else
                f"Nothing is queued for the {rl} release yet: {plural(ready, 'reminder')} "
                f"{'waits' if ready == 1 else 'wait'} for a click on Marcus: today.") + "</span>")
    open_emails(q.pending_sends(as_of, "sent"), "Open an email sent today")
    if len(queued):
        st.subheader(f"Queued for the {rl} release ({len(queued)})", anchor=False)
        st.dataframe(pd.DataFrame({"Invoice": queued.invoice_id, "To": queued.to_email, "Subject": queued.subject,
                                   "Approved by": [q.approvers(r) for r in queued.to_dict("records")]}),
                     hide_index=True, width="stretch", height=table_height(len(queued)))
        open_emails(queued, "Open a queued email")
    drp = q.pending_sends(as_of, "dropped")
    if len(drp):
        st.subheader(f"Dropped at the {rl} release today ({len(drp)})", anchor=False)
        st.dataframe(pd.DataFrame({"Invoice": drp.invoice_id, "To": drp.to_email, "Why": drp.note.map(plain_why)}),
                     hide_index=True, width="stretch")
    st_ = q.supervised_stats(as_of)
    html(f"<p class='muted'>Supervised mode so far: {st_['sent_as_is']:.0f} sent as drafted, {st_['edited']:.0f} edited, "
         f"{st_['skipped']:.0f} skipped. Dana reads this before switching sends to automatic.</p>")
    with st.form("flag"):
        cols = st.columns([1, 3, 1], vertical_alignment="bottom")
        inv = cols[0].text_input("Invoice")
        note = cols[1].text_input("What is wrong with it")
        if cols[2].form_submit_button("Flag") and inv and note:
            q.log_action(as_of, f"send:{inv}", "flagged", user, inv, note)
            st.success("Flagged in the action log.")
    log = q.actions()
    if len(log):
        with st.expander(f"Full action log ({len(log)})"):
            st.dataframe(pd.DataFrame({
                "When": pd.to_datetime(log.ts, errors="coerce").dt.strftime("%d %b %H:%M"),
                "Morning": pd.to_datetime(log.as_of, errors="coerce").dt.strftime("%d %b"),
                "Invoice": log.invoice_id, "Action": log.action.str.replace("_", " ").str.capitalize(),
                "Who": log.user, "Covering for": log.covering_for, "Note": log.note}),
                hide_index=True, width="stretch")


# ------------------------------------------------------------------ Held
RELEASE_SHORT = {"Account paused: ticket not read": "Someone reads the ticket",
                 "Dispute": "Finance confirms the fix, or the customer accepts the invoice",
                 "Account paused: dispute": "The linked dispute is settled or paid",
                 "Possible payment": "The receipt is applied, or the match is rejected",
                 "Payment plan": "Someone releases the plan on this screen",
                 "Held by a person": "The person who held it releases it"}


def release_short(why, condition) -> str:
    """The release condition in a few words for the table (the full sentence is in the expander below)."""
    import re  # noqa: PLC0415
    return RELEASE_SHORT.get(why) or re.sub(r"\s*\((?:action|ticket_read)[^)]*\)", "", text(condition))


def owner_name(o) -> str:
    """ "Marcus Bell (copy Ana Duarte)" -> "Marcus Bell": the copy is in the expander's sentence."""
    return text(o).split(" (")[0]


def table_height(n: int) -> int:
    """A dataframe exactly n rows tall: no empty trailing row and no scroll bar (35 px a row plus the header)."""
    return 35 * (n + 1) + 3


def dispute_tickets(inv_id) -> list[str]:
    """The ticket behind a disputed invoice, with the customer's own words (the ticket text from the support
    export), its status and its tag: a solved How-to ticket can still be an open dispute."""
    sg = rows(b.ticket_signals, "invoice_id", inv_id)
    sg = sg[sg.signal == "dispute"] if len(sg) else sg
    out = []
    for tid in dict.fromkeys(sg.ticket_id if len(sg) else []):
        t = rows(b.tickets, "ticket_id", tid)
        if not len(t):
            continue
        t = t.iloc[0]
        words = text(t.body).strip()
        words = words if len(words) <= 400 else words[:400].rsplit(" ", 1)[0] + " ..."
        out.append(f"<div class='quote'>Ticket {esc(tid)}, {day(t.created_at)}, marked {esc(t.status_asof)}, tagged "
                   f"{esc(t.category)}. The customer wrote: \"{esc(words)}\"</div>")
    return out

def screen_held():
    cs = q.count_sum(hold_df)
    html(f"<p class='line'><b>{cs['n']:.0f} invoices held, {money(cs['amount'])}.</b> <span class='muted'>"
         f"Nothing goes to these until the release condition is met. Holds over {q.HOLD_TO_DANA_DAYS} days "
         f"also appear on Dana's list.</span></p>")
    since_yesterday(["new_hold", "released", "paid"], "Changed since yesterday")
    if not len(hold_df):
        return
    rows_ = q.sql("""SELECT customer_name AS "Customer", invoice_id AS "Invoice", amount, age_days,
                           reason_group AS "Why", owner AS "Owner", release_condition AS "Released when",
                           coalesce(released_by, '') AS "Released by", coalesce(linked_dispute, '') AS linked,
                           reason, is_synthetic, rule_id
                    FROM h ORDER BY age_days DESC, amount DESC""", h=hold_df)
    view = pd.DataFrame({"Customer": rows_.Customer, "Invoice": rows_.Invoice, "Amount": rows_.amount.map(money),
                         "Held for": rows_.age_days.map(lambda n: plural(n, "day")), "Why": rows_.Why,
                         "Owner": rows_.Owner.map(owner_name), "Linked dispute": rows_.linked.map(text),
                         "Released when": [release_short(w, c) for w, c in zip(rows_.Why, rows_["Released when"])]})
    if rows_["Released by"].astype(bool).any():
        view["Released by"] = rows_["Released by"]
    if rows_.is_synthetic.astype(bool).any():
        view["Synthetic"] = rows_.is_synthetic
    st.table(view, hide_index=True)   # a static table wraps, so names and release conditions show in full
    with st.expander("Why each one is held, with the customer's own words"):
        for r in rows_.itertuples():
            html(f"<p><b>{esc(r.Customer)}</b> {r.Invoice}: {esc(r.reason)}</p>")
            if r.Why == "Dispute":
                for t in dispute_tickets(r.Invoice):
                    html(t)
    with st.form("release"):
        html("**Release a hold.** Records who released it and why.")
        cols = st.columns([1, 1, 2])
        inv = cols[0].selectbox("Invoice", hold_df.invoice_id)
        cols[1].text_input("Released by", value=user, disabled=True,
                           help="The signed-in user. Switch users in the sidebar.")
        who = user
        note = cols[2].text_input("What changed", placeholder="Corrected and reissued; customer accepted")
        if st.form_submit_button("Release"):
            hr = q.sql("SELECT rule_id, customer_id FROM h WHERE invoice_id = ?", [inv], h=hold_df).iloc[0]
            if hr.rule_id == "HOLD_PAYMENT_PLAN":  # a plan holds the account, so the release does too
                q.release_account(as_of, hr.customer_id, who, note)
            else:
                q.log_action(as_of, f"dec:{inv}:{hr.rule_id}", "hold_released", who, inv, note)
            rerun()
    with st.form("reissue"):
        html("**Invoice reissued.** Reminders stop on the old invoice, its hold moves to the new one, and the "
             "reminder clock restarts from the new invoice's due date.")
        cols = st.columns([1, 1, 2])
        old = cols[0].selectbox("Old invoice", hold_df.invoice_id, key="reold")
        new = cols[1].text_input("Replaced by", placeholder="INV-12345", key="renew")
        note = cols[2].text_input("Note", placeholder="Corrected seats; credit note to follow", key="renote")
        if st.form_submit_button("Mark replaced"):
            try:
                q.mark_replaced(b, old, new, user, note)
            except ValueError as e:
                st.error(f"Not saved: {e}.")
            else:
                rerun()


# ------------------------------------------------------------------ AI replay (read-only, anyone)
ROUTE = {"send": "Send", "hold": "Hold", "human_review": "Needs review", "escalate": "Escalate"}


def first_three(ids) -> str:
    """ "INV-1, INV-2, INV-3 +3 more" """
    xs = [x.strip() for x in text(ids).split(",") if x.strip()]
    return ", ".join(xs[:3]) + (f" +{len(xs) - 3} more" if len(xs) > 3 else "")


def rule_words(rule_id) -> str:
    """A rule id in words: SEND_DAY_7 -> "send day 7"."""
    return text(rule_id).replace("_", " ").lower().capitalize()


HOLD_WORDS = {"HOLD_POSSIBLE_PAYMENT": "a payment may cover it", "HOLD_DISPUTE": "open dispute",
              "HOLD_ACCOUNT_DISPUTE": "account paused by a dispute", "HOLD_PAYMENT_PLAN": "payment plan",
              "HOLD_OPEN_ESCALATION": "open escalation", "HOLD_CARD_RETRY_WINDOW": "card retry still running",
              "HOLD_BY_PERSON": "held by a person", "HOLD_TICKET_UNREAD": "ticket not read yet",
              "HOLD_SENDS_PAUSED": "sending paused", "ESCALATE_LEGAL_CHARGEBACK_CANCEL": "legal, chargeback or cancel",
              "ESCALATE_CARD_WRITEOFF_RISK": "card write-off risk", "ESCALATE_90_DAYS": "90 or more days late",
              "REVIEW_TOP50": "top 50 account", "REVIEW_CALL_DANA": "call for Dana",
              "REVIEW_PLAN_MISSED": "missed payment plan", "REVIEW_NO_VALID_CONTACT": "no valid contact",
              "PAID_IN_LEDGER": "paid in the ledger"}


def plain_why(note) -> str:
    """A Sent log reason for a COO: "held before send: HOLD_DISPUTE (T881039)" -> "held before send: open dispute,
    ticket T881039". Display only; the stored note keeps the rule id."""
    def one(m):
        words = HOLD_WORDS.get(m.group(1)) or rule_words(m.group(1)).lower()
        ev = m.group(2)
        if not ev:
            return words
        if not re.fullmatch(r"T\d+(, ?T\d+)*", ev):
            return f"{words} ({ev})"
        return f"{words}, {'tickets' if ',' in ev else 'ticket'} {ev}"
    return re.sub(r"\b((?:HOLD|REVIEW|ESCALATE|SEND|NO_ACTION|PAID)_[A-Z0-9_]+)\b(?: \(([^()]*)\))?", one, text(note))


EVAL_PENDING = "Being built in the background on first start (6 to 14 minutes); refresh after."


def eval_file(name):
    pth = q.OUT / f"{name}.parquet"
    return pd.read_parquet(pth) if pth.exists() else None


def screen_ai_replay():
    """Saved Claude labels beside the rules, and what Holds live would add. Read-only: changes no decision."""
    html(f"<div class='status ai'>Read-only test results. AI reader saved labels from {esc(AI_DATE)}; live AI waits "
         "for Legal sign-off on the data agreement. Nothing on this page changes a decision.</div>")
    # v2 (reviewer feedback on the data limit): say plainly where the saved labels came from
    html("<p class='policy'><b>Where these labels came from.</b> They were made while the tool was being built: the AI "
         "coding session read the case's tickets and wrote them down. That data room is fictional, but the step still "
         "ran ahead of the Legal sign-off this desk asks for, and on Ledgerline's real tickets it would have broken "
         "the rule. In the tool itself no ticket text can leave the machine until <code>ai_legal_cleared</code> is "
         "true and the provider agreement flag is set; <code>tests/test_v2_data_gate.py</code> checks that.</p>")
    cfg = q._cfg()
    labs = q.ai_label_table(as_of, b.tickets, b.ticket_signals)
    # 1. what Holds live would add this morning, with today's log and with every ticket read (the eval's assumption)
    html("#### What AI-on would add this morning")
    rows = []
    for label, assume in (("with today's action log", False), ("if every ticket before today had been read", True)):
        e = ai_effect_cached(str(as_of), assume, q.load_key(as_of))
        f = e["effect"]
        rows.append({"Scenario": label, "Extra holds": f["extra_holds"], "Extra pauses": f["extra_pauses"],
                     "Reminders stopped": f["sends_stopped"], "Customers": f["customers"], "Amount": money(f["amount"]),
                     "Rules holds the AI removed": f["rules_care_removed"]})
        if assume:
            added_all = e["added"]
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
    html("<span class='muted'>Under the rules an unread vague ticket already pauses its account, so the AI adds holds "
         "mainly after a person has read the ticket and reminders would resume. Rules holds the AI removed is always 0: "
         "the AI cannot release anything.</span>")
    if len(added_all):
        st.dataframe(pd.DataFrame({"Invoice": added_all.invoice_id, "Customer": added_all.customer_name,
                                   "Amount": added_all.amount.map(money),
                                   "Rules decision": added_all.rules_rule.map(rule_words),
                                   "AI reading": added_all.ai_label.map(text), "Ticket": added_all.tickets,
                                   "Customer's words": added_all.ai_quote}), hide_index=True, width="stretch")
    # 2. AI vs rules, ticket by ticket (DuckDB over the saved labels and the rules reader)
    html("#### AI vs rules, ticket by ticket (tickets up to this morning)")
    agree = q.sql("""
      SELECT CASE WHEN ai_signal = rule_signal THEN 'Both agree'
                  WHEN ai_signal = 'unrelated' AND rule_signal = 'unclassified' THEN 'Rules: a person reads it. AI: not about the bill'
                  WHEN ai_signal <> 'unrelated' AND rule_signal = 'unclassified' THEN 'Rules: a person reads it. AI: ' || ai_signal
                  WHEN ai_signal <> 'unrelated' AND rule_signal = 'unrelated' THEN 'AI flags it, rules say not about the bill'
                  WHEN ai_signal = 'unrelated' THEN 'Rules flag it, AI says not about the bill'
                  ELSE 'Both flag it, different label' END AS "Where",
             count(*) AS "Tickets", count(*) FILTER (WHERE NOT check_ok) AS "Failed check"
      FROM l GROUP BY 1 ORDER BY 2 DESC""", l=labs)
    st.dataframe(agree, hide_index=True, width="stretch")
    with st.expander("Every ticket the AI or the rules flag: rules label beside the AI label, with the quote"):
        flagged = q.sql("""SELECT ticket_id AS "Ticket", customer_name AS "Customer",
                                  strftime(CAST(created_at AS DATE), '%d %b') AS "Created", rule_signal AS "Rules",
                                  CAST(round(100 * rule_confidence) AS INTEGER) || '%' AS "Rules sure",
                                  ai_signal AS "AI (Claude)", CAST(round(100 * ai_confidence) AS INTEGER) || '%' AS "AI sure",
                                  CASE WHEN check_ok THEN 'yes' ELSE 'no' END AS "AI passed the check",
                                  ai_quote AS "Customer's words"
                           FROM l WHERE ai_signal <> 'unrelated' OR rule_signal <> 'unrelated' ORDER BY created_at""",
                        l=labs)
        st.dataframe(flagged, hide_index=True, width="stretch")
    # 3. the replay (eval/run_eval.py outputs): agree, caught, wrong
    html("#### AI vs rules on the July to October replay")
    gold = eval_file("eval_signals_vs_gold")
    dec_diff = eval_file("eval_ai_vs_rules_decisions")
    soft = eval_file("eval_soft_complainer_sends")
    verdict = eval_file("eval_ai_verdict")
    if gold is None or dec_diff is None or soft is None:
        st.info(EVAL_PENDING)
        return
    g = q.sql("""SELECT CASE method WHEN 'B rules' THEN 'Rules' ELSE 'AI (Claude)' END AS "Reader",
                        labelled_tickets AS "Labelled tickets", gold_positive AS "Real complaints",
                        caught AS "Caught", false_holds AS "Held with nothing wrong",
                        precision_pct AS "Holds that were right, %"
                 FROM g WHERE method IN ('B rules', 'B llm') ORDER BY method DESC""", g=gold)
    st.dataframe(g, hide_index=True, width="stretch")
    d = q.sql("""SELECT rules_route, ai_route, step_events AS "Reminder steps",
                        where_gold_says_complaint AS "AI right (real complaint)",
                        where_gold_says_nothing AS "AI wrong (nothing there)", invoices
                 FROM d ORDER BY step_events DESC""", d=dec_diff)
    st.dataframe(pd.DataFrame({"Rules said, AI said": [f"{ROUTE.get(a, a)} \u2192 {ROUTE.get(c, c)}"
                                                      for a, c in zip(d.rules_route, d.ai_route)],
                               **d[["Reminder steps", "AI right (real complaint)", "AI wrong (nothing there)"]],
                               "Invoices": d.invoices.map(first_three)}), hide_index=True, width="stretch")
    s3 = q.sql("""SELECT sum(where_gold_says_complaint) AS caught, sum(where_gold_says_nothing) AS wrong,
                         sum(step_events) AS steps FROM d""", d=dec_diff).iloc[0]
    html(f"<p class='line'>Where they differ on a reminder step ({int(s3.steps)} steps): the AI was right on "
         f"{int(s3.caught)} and wrong on {int(s3.wrong)}. Everywhere else they routed the same.</p>")
    # the real case: the customer the rules chased as a soft complainer and the AI did not
    case = q.sql("""
      WITH r AS (SELECT trim(unnest(string_split(customers, ';'))) AS c FROM s WHERE policy = 'tool_rules'),
           a AS (SELECT trim(unnest(string_split(customers, ';'))) AS c FROM s WHERE policy = 'tool_ai')
      SELECT r.c AS customer,
             (SELECT sends FROM s WHERE policy = 'tool_rules') - (SELECT sends FROM s WHERE policy = 'tool_ai') AS fewer
      FROM r WHERE r.c NOT IN (SELECT c FROM a)""", s=soft)
    if len(case):
        cust = case.customer.iloc[0]
        t = q.sql("""SELECT * FROM l WHERE customer_name = ? AND list_contains($sig, ai_signal)
                     AND ai_confidence >= $hold AND rule_confidence < $hold ORDER BY created_at LIMIT 1""".replace(
                     "$sig", "?").replace("$hold", "?"),
                  [cust, list(ai_reader.AI_HOLD_SIGNALS), cfg["hold_min_confidence"], cfg["hold_min_confidence"]],
                  l=labs)
        with st.container(border=True):
            html(f"**The real case: AI caught one more soft complaint.** {esc(cust)}"
                 + (f", ticket {t.ticket_id.iloc[0]} ({day(t.created_at.iloc[0])}):<div class='quote'>\""
                    f"{esc(t.ai_quote.iloc[0])}\"</div>The rules read it as {esc(t.rule_signal.iloc[0])} "
                    f"({float(t.rule_confidence.iloc[0]):.0%} sure), a vague ticket: the account paused until Marcus "
                    f"read it, then reminders resumed. Claude read it as {esc(t.ai_signal.iloc[0])} "
                    f"({float(t.ai_confidence.iloc[0]):.0%} sure), a hold." if len(t) else ".")
                 + f" On the replay the rules sent {plural(case.fewer.iloc[0], 'more reminder')} to soft complainers "
                 "than the AI; this customer is the difference.")
    if verdict is not None and len(verdict):
        v = verdict.iloc[0]
        html(f"<p class='muted'>Verdict: {esc(sentence(v.verdict))} Reminders sent with no one touching them: "
             f"{v.rules_auto_pct}% with rules, {v.ai_auto_pct}% with AI. Reminders to soft complainers: "
             f"{int(v.rules_soft_sends)} with rules, {int(v.ai_soft_sends)} with AI.</p>")


# ------------------------------------------------------------------ Disputes to fix (Maya 4 Dec 2026, rules only)
def dispute_line(r) -> str:
    solved = (f"Ticket {esc(r.ticket_ids)} solved {day(r.solved_on)}" + (f" by {esc(r.solved_by)}" if isinstance(r.solved_by, str) else "")
              if pd.notna(r.solved_on) else f"Ticket {esc(r.ticket_ids)} still open with Support")
    return (f"<p class='line'><b>{esc(r.customer_name)}</b>, {r.invoice_id}, {money(r.amount)}. {solved}"
            + (f", handed over {day(r.handoff_on)}" if pd.notna(r.handoff_on) and r.state == "to fix" else "") + ".</p>")


def dispute_tags(r) -> str:
    t = [f"<span class='tag'>likely cause: {esc(r.cause)}</span>"]
    if r.state == "to fix" and pd.notna(r.clock_day):
        t.append(f"<span class='tag{' warn' if r.past_clock else ''}'>{plural(r.clock_day, 'day')} (limit "
                 f"{int(r.clock_days)})" + (": with Dana too" if r.past_clock else "") + "</span>")
    if getattr(r, "backlog", False):
        t.append("<span class='tag'>start-up batch: clock from go-live, Dana only if top 50</span>")
    if r.is_top50:
        t.append("<span class='tag warn'>top 50: with Dana from day one</span>")
    if r.off_list:
        ppl = q.dispute_people()
        t.append(f"<span class='tag warn'>off-list promise: {esc(ppl['coo'])} and {esc(ppl['head_of_sales'])}</span>")
    return " ".join(t)


def screen_disputes():
    dq = q.dispute_queue(as_of)
    ppl = q.dispute_people()
    owner = q.desk_owner(as_of)
    hidden = None
    if not sees_top50:
        hidden = q.sql("SELECT count(*) AS n, coalesce(sum(amount), 0) AS a FROM d WHERE is_top50 AND state = 'to fix'",
                       d=dq).iloc[0]
        dq = q.sql("SELECT * FROM d WHERE NOT is_top50", d=dq)
    sm = q.dispute_summary(dq, as_of)
    todo = q.sql("SELECT * FROM d WHERE state = 'to fix' ORDER BY past_clock DESC, amount DESC", d=dq)
    clock = int(q._cfg().get('dispute_clock_days', 14))
    n_fix, n_past, n_top = int(sm['n_to_fix']), int(sm['n_past_clock']), int(sm['n_top50'])
    also = (f"All {n_fix} are past {clock} days, so {esc(ppl['vp_finance'])} sees them too." if n_fix and n_past == n_fix
            else (f"{n_past} past {clock} days" + (f" and {n_top} top 50" if n_top else "") +
                  f" also go to {esc(ppl['vp_finance'])}." if n_past or n_top else ""))
    html(f"<p class='line'><b>{plural(n_fix, 'dispute')} to fix, {money(sm['to_fix_amount'])}.</b> "
         f"<span class='muted'>{also} Desk owner this morning: {esc(owner)}. "
         f"{int(sm['n_with_support'])} still open with Support, {int(sm['n_fixed'])} fixed.</span></p>")
    with st.expander("How this list works"):
        html("<div class='policy'>A billing ticket (one that names an unpaid invoice) marked solved while the invoice is "
         "unchanged (no credit note or fix, no reissue, no payment) comes here the next working morning, for whoever "
         f"runs the desk, on a {int(q._cfg().get('dispute_clock_days', 14))}-day clock. Past it, and from day one for a "
         f"top 50 account, it goes to {esc(ppl['vp_finance'])} too. A promise outside the price list is flagged for "
         f"{esc(ppl['coo'])} and {esc(ppl['head_of_sales'])}, with no automatic credit. Rules and keywords only, no AI. "
         "Reminders stay paused on a disputed invoice. Marking it fixed releases the pause, so reminders restart on the "
         "next run; after a reissue (marked \"replaced by\") the pause stays on the old invoice and the corrected one "
         "runs its own reminder schedule from its due date. "
         f"Only {esc(' or '.join(q.dispute_fixers(as_of)))} can mark one fixed; an off-list promise needs "
         f"{esc(ppl['coo'])} or {esc(ppl['head_of_sales'])} recorded as the approver. Disputes already waiting at go-live "
         "are the start-up batch: their clock starts on go-live day.</div>")
    if hidden is not None and int(hidden.n):
        html(f"<span class='muted'>{plural(hidden.n, 'top 50 item')}, {money(hidden.a)}, are with the desk owner and "
             f"{esc(ppl['vp_finance'])}; top 50 accounts are not shown on this screen.</span>")
    if not len(todo):
        st.success("No solved dispute is waiting on an unchanged invoice this morning.")
    for r in todo.itertuples():
        k = f"dsp:{r.invoice_id}"
        with st.container(border=True):
            html(dispute_line(r))
            html(dispute_tags(r))
            html(f"<div class='policy'>{esc(r.subject)}</div>")
            if r.off_list:
                html(f"<span class='muted'>Off-list: the ticket names {esc(r.off_list_why)} (per the price list). "
                     f"{esc(ppl['coo'])} and {esc(ppl['head_of_sales'])} decide; no automatic credit.</span>")
            fixers = q.dispute_fixers(as_of, r.owner)
            may = any(" ".join(str(user or "").split()).lower() == f.lower() for f in fixers)
            cols = st.columns([2, 3, 1])
            how = cols[0].selectbox("How", q.dispute_fix_kinds(), key=k + "h", label_visibility="collapsed")
            note = cols[1].text_input("Note", key=k + "n", label_visibility="collapsed",
                                      placeholder="Credit note or new invoice number (optional)")
            approver = None
            if r.off_list:
                approver = st.selectbox("Approved by", [ppl["coo"], ppl["head_of_sales"]], index=None, key=k + "a",
                                        placeholder=f"Approved by ({ppl['coo']} or {ppl['head_of_sales']})",
                                        disabled=not may)
            if cols[2].button("Fixed", key=k + "go", type="primary", disabled=not may,
                              help=("Takes it off this list and releases the reminder pause from the next run. Logged "
                                    "under your name. For a reissue, also mark the old invoice \"replaced by\": the "
                                    "new one then runs its own reminder schedule.") if may else
                                   f"Only {' or '.join(fixers)} can mark this fixed."):
                try:
                    q.fix_dispute(as_of, r.invoice_id, how, user, note, approver)
                except ValueError as e:
                    st.error(f"Not saved: {e}.")
                else:
                    rerun()
    rest = q.sql("SELECT * FROM d WHERE state <> 'to fix' ORDER BY state, amount DESC", d=dq)
    if len(rest):
        html("#### Not on the clock yet")
        html("<span class='muted'>Still open with Support, arriving on a later morning, or already fixed.</span>")
        for r in rest.itertuples():
            with st.container(border=True):
                html(dispute_line(r))
                html(f"<span class='tag'>{esc(r.state)}</span> " + dispute_tags(r)
                     + (f" <span class='muted'>{esc(r.changed_by)}</span>" if isinstance(r.changed_by, str) else ""))
    rp = q.dispute_replay(as_of)
    m, e = rp["morning"], rp["export"]
    with st.container(border=True):
        html("**Check against the earlier dispute analysis**")
        c1, c2, c3 = st.columns(3)
        c1.metric(f"Disputed at the 08:00 run ({plural(m['n_disputed'], 'invoice')})", money(m['disputed_amount']))
        c2.metric(f"Solved, invoice unchanged ({plural(m['n_solved_unchanged'], 'invoice')})",
                  money(m['solved_unchanged_amount']))
        c3.metric(f"Whole ticket export ({plural(e['n_disputed'], 'invoice')})", money(e['disputed_amount']),
                  help=f"Of these, {int(e['n_solved_unchanged'])} are solved with the invoice unchanged, "
                       f"{money(e['solved_unchanged_amount'])}. Same queries as the dispute analysis (part3/sql d01, d06).")
        for r in rp["diff"].itertuples():
            html(f"<span class='muted'>{r.invoice_id} ({esc(r.customer_name)}, {money(r.amount)}): ticket "
                 f"{esc(r.ticket_ids)} is in the export but not in this morning's 08:00 view ({esc(r.morning_state)}); "
                 f"solved {day(r.solved_on)}, it reaches the queue {day(r.handoff_on)}.</span><br>")
        html(f"<span class='muted'>Median {plural(round(e['median_days_since_ticket']), 'day')} since the ticket, "
             f"{plural(round(e['median_days_to_solve']), 'day')} to solve, over the solved and unchanged ones in the "
             "export.</span>")


# ------------------------------------------------------------------ Renewals (pilot, Dana only, read-only)
def screen_renewals():
    if not q.renewals_tab_visible(user):
        html("<span class='muted'>Renewals is a pilot on Dana's view only.</span>")
        return
    import desk_tab  # noqa: PLC0415
    html("<div class='status pilot'>Pilot: held back from the account managers until collections runs cleanly "
         "(Maya, COO). A pilot would keep a held-back group of accounts to measure against.</div>")
    d, src = desk_tab.desk(as_of)
    mgrs = desk_tab.managers(d)
    am = st.selectbox("Account manager", ["All"] + mgrs, key="renew_am")
    rows_ = desk_tab.rows(d, None if am == "All" else am)
    bc = desk_tab.band_counts(desk_tab.rows(d, None if am == "All" else am))
    html(f"<p class='line'><b>{len(rows_)} renewals in the next 90 days</b>: "
         + ", ".join(f"{int(r.renewals)} {r.band}" for r in bc.itertuples())
         + ". <span class='muted'>Red first, then by size. Read-only: nothing here contacts anyone.</span></p>")
    band = {"red": "\U0001F534 Red", "amber": "\U0001F7E0 Amber", "green": "\U0001F7E2 Green"}
    pct = lambda x: "" if pd.isna(x) else f"{x:.0%}"   # noqa: E731
    st.dataframe(pd.DataFrame({
        "Customer": rows_.customer_name, "Band": rows_.band.map(lambda x: band.get(x, x)),
        "Renews": pd.to_datetime(rows_.renewal_date).map(lambda t: f"{t.day} {t:%b %Y}"), "ARR": rows_.arr.map(money),
        "Seats in use": [f"{int(a)} of {int(s_)} ({pct(u)}, was {pct(u3)})" if pd.notna(a) else "no data"
                         for a, s_, u, u3 in zip(rows_.active_users, rows_.seats_licensed, rows_.util, rows_.util_3m_ago)],
        "Fell 10+ points": rows_.fell_10pt.map(lambda x: "" if x is None or pd.isna(x) else ("yes" if x else "no")),
        "Overdue invoices": [plural(n, "invoice") + f", {money(a)}" if n else "" for n, a in
                             zip(rows_.overdue_n.fillna(0), rows_.overdue_amt)],
        "Disputes": rows_.disputes_n.fillna(0).astype(int), "Open tickets": rows_.open_tickets.fillna(0).astype(int),
        "Account manager": rows_.account_manager, "Suggested step": rows_.next_step}),
        hide_index=True, width="stretch", height=table_height(min(len(rows_), 10)),
        column_config={"Customer": st.column_config.TextColumn(width="medium", pinned=True),
                       "Band": st.column_config.TextColumn(width="small"),
                       "Renews": st.column_config.TextColumn(width=100),
                       "ARR": st.column_config.TextColumn(width="small"),
                       "Seats in use": st.column_config.TextColumn(
                           width="medium", help="Active users of seats licensed; usage now, and three months ago."),
                       "Disputes": st.column_config.NumberColumn(width="small"),
                       "Open tickets": st.column_config.NumberColumn(width="small"),
                       "Suggested step": st.column_config.TextColumn(width="large")})
    html(f"<span class='muted'>The first 10 of {len(rows_)} are shown; scroll the table for the rest.</span>"
         if len(rows_) > 10 else "")
    rb, rsrc = desk_tab.replay_box()
    with st.container(border=True):
        html("**Replay, every month end June 2025 to May 2026, scored 60 to 90 days ahead**")
        if rb is None:
            html(f"<span class='muted'>{esc(rsrc)}</span>")
        else:
            c1, c2, c3, c4 = st.columns(4)
            c1.metric("Churned renewals caught red", f"{int(rb['churned_caught_red'])} of {int(rb['churned'])}")
            c2.metric("Green renewals that churned", f"{int(rb['green_churned'])} of {int(rb['green'])}")
            c3.metric("Red flags that renewed anyway", f"{int(rb['red_renewed'])} of {int(rb['red_flags'])}")
            c4.metric("Reds that fell 10+ points: churned", f"{int(rb['fell_10pt_churned'])} of {int(rb['fell_10pt_flagged'])}",
                      help="In-sample: see the caveat below.")
            import replay  # noqa: PLC0415
            import re  # noqa: PLC0415
            cav = re.sub(r"\s*\([^()]*(?:\.sql|\.py|\.parquet|/)[^()]*\)", "", replay.fall_caveat(rb))
            html(f"<p class='line'><b>Caveat on the 10-point fall.</b> {esc(cav)}</p>")


LANE_WORDS = {"link": ("booking link", "booking links"), "hold_for_jules": ("held for Jules", "held for Jules"),
              "route_to_account_manager": ("to an account manager", "to account managers"),
              "reject_with_reason": ("rejected", "rejected"), "repeat": ("repeat", "repeats")}
MARK_TYPE_WORDS = {"existing_customer": "existing customer"}


def when(ts) -> str:
    """A Lead Desk time in plain English: "Sat 31 Oct 12:09"."""
    if ts is None or (not isinstance(ts, str) and pd.isna(ts)) or ts == "" or ts == "NaT":
        return ""
    return pd.Timestamp(ts).strftime("%a %d %b %H:%M").replace(" 0", " ", 1)


def sentence(s) -> str:
    s = "" if s is None or (isinstance(s, float) and pd.isna(s)) else str(s).strip()
    return (s[:1].upper() + s[1:] + ("" if s.endswith((".", "?", "!")) else ".")) if s else ""


def lead_clock() -> pd.Timestamp:
    """The Lead Desk's clock inside a replay: the replay morning's date with the time of day now. Every click is
    logged, judged and shown at this moment, so a demo on 31 Oct never shows a December date."""
    return pd.Timestamp.combine(as_of, dt.datetime.now().time()).floor("s")


def _marks_version() -> tuple:
    import lead_tab  # noqa: PLC0415
    p = Path(lead_tab.marks.DB)
    try:
        s_ = p.stat()
        return (str(p), s_.st_mtime_ns, s_.st_size)
    except OSError:
        return (str(p), None, None)


@st.cache_data(show_spinner=False, max_entries=8)
def leads_replay_box(cfg_key: str, out_stamp: tuple):
    import lead_tab  # noqa: PLC0415
    return lead_tab.replay_box(lead_tab.rules.load_config())


@st.cache_data(show_spinner=False, max_entries=8)
def leads_backlog(marks_key: tuple):
    import lead_tab  # noqa: PLC0415
    bl, bc = lead_tab.backlog()
    return bl, bc, lead_tab.backlog_by_partner(bl), lead_tab.partner_pipeline()


@st.cache_data(show_spinner=False, max_entries=8)
def leads_days(as_of_s: str):
    import lead_tab  # noqa: PLC0415
    return lead_tab.lead_days(as_of_s)


def screen_leads():
    try:   # a Lead Desk config error shows here, on this tab only (REVIEW_J M4)
        import lead_tab  # noqa: PLC0415
        cfg = lead_tab.rules.load_config()
    except Exception as e:  # noqa: BLE001
        st.error(f"The Lead Desk cannot start: leads/config.toml has a problem ({e}). Collections is not affected.")
        return
    jules, owner = cfg["people"]["sdr"], cfg["bar"]["owner"]
    aes = cfg["routing"]["small_team"] + cfg["routing"]["large_team"]
    now = lead_clock()
    paused_all = bool(q.setting("sending_paused"))
    html(f"<div class='status pilot' title='Name checks run on the server (leads/marks.py). Drafts go to "
         f"tool/outbox/leads/.'>Goes live {esc(lead_tab.go_live(cfg))} (Collections: Monday 7 December). "
         f"Supervised: {esc(jules)} clicks every booking link. Demo: nothing is sent; an approved link is saved as a "
         f"draft. Clock: {when(now)}.</div>")
    if paused_all:
        html("<div class='status paused'>Sending is OFF app-wide: no booking link can be approved until someone turns "
             "it back on in the sidebar.</div>")
    back = lead_tab.marks.jules_out(cfg, now)
    if back:
        html(f"<div class='status paused'>{esc(jules)} is out until {esc(back)}: links are paused. Every new form gets "
             f"an acknowledgement giving {esc(back)} as the reply date, and the week's cover account executive gets a "
             f"daily list with no booking click.</div>")
    days = leads_days(str(as_of))
    if not len(days):
        html("<span class='muted'>No leads on or before this morning.</span>")
        return
    lday = st.selectbox("Leads received on", list(days.day), format_func=lambda d: pd.Timestamp(d).strftime("%a %d %b %Y"),
                        key="lead_day")
    df, bst = lead_tab.queue(lday, at=now)     # judged now: a trip this morning pulls yesterday's unclicked links
    counts = lead_tab.lanes(df)
    html(f"<p class='line'><b>{plural(len(df), 'lead')}</b>: " + ", ".join(
        f"{int(r.leads)} {LANE_WORDS.get(r.lane, (r.lane.replace('_', ' '),) * 2)[int(r.leads) != 1]}"
        for r in counts.itertuples()) + ".</p>")

    # ---- Jules's queue
    st.subheader(f"{jules.split()[0]}'s queue", anchor=False)
    is_jules = lead_tab.marks.same_person(user, jules)
    if not is_jules:
        html(f"<span class='muted'>Only {esc(jules)} approves links and rejects held leads.</span>")
    links = lead_tab.lane_rows(df, "link")
    html(f"**Links awaiting {esc(jules.split()[0])}'s click ({int((links.approved_by.isna()).sum()) if len(links) else 0} "
         f"of {len(links)})**")
    for r in links.itertuples():
        c1, c2 = st.columns([5, 1.4], gap="small", vertical_alignment="center")
        c1.markdown(f"{esc(r.at)} {esc(r.name)}, {esc(r.job_title)} at {esc(r.company)} ({esc(r.size)}). "
                    f"AE: **{esc(r.assignee)}**. {esc(sentence(r.reason))}", unsafe_allow_html=True)
        if pd.notna(r.approved_by):
            c2.markdown(f"<span class='tag ok'>Approved {esc(when(r.approved_at))} by {esc(r.approved_by)}</span>",
                        unsafe_allow_html=True)
        elif c2.button("Approve link", key=f"ap_{r.lead_id}", type="primary",
                       disabled=not is_jules or paused_all or not bst["links_on"]):
            try:   # re-checked on the server at this moment (lead_tab.approve -> marks.approve_link)
                lead_tab.approve(df[df.lead_id == r.lead_id].iloc[0].to_dict(), user, lead_clock())
            except (PermissionError, ValueError) as e:
                st.error(f"Not done: {e}.")
            else:
                rerun()
    holds = lead_tab.lane_rows(df, "hold_for_jules")
    html(f"**Held for {esc(jules.split()[0])}, with the reason ({len(holds)})**")
    for r in holds.itertuples():
        with st.container(border=True):
            html(f"{esc(r.at)} {esc(r.name)}, {esc(r.job_title)} at {esc(r.company)} ({esc(r.size) or 'size blank'}). "
                 f"<b>Held because:</b> {esc(sentence(r.reason))}"
                 + (f" <span class='muted'>Rejected by {esc(r.rejected_by)}: {esc(r.jules_reason)}</span>"
                    if pd.notna(r.jules_reason) else ""))
            if r.form == "partner_referral":
                html(f"<span class='muted'>Referring partner: <b>{esc(r.referring_partner)}</b> (required on every "
                     "partner referral)</span>")
                pn = st.text_input("Referring partner", key=f"rp_txt_{r.lead_id}", disabled=not is_jules,
                                   placeholder="Partner's name")
                if st.button("Save partner", key=f"rp_{r.lead_id}", disabled=not is_jules):
                    try:
                        lead_tab.record_partner(r.lead_id, pn, user, lead_clock(), source_form=r.form)
                    except (PermissionError, ValueError) as e:
                        st.error(f"Not saved: {e}.")
                    else:
                        rerun()
            if pd.isna(r.jules_reason):
                why = st.text_input("Reason (required to reject)", key=f"rj_txt_{r.lead_id}", disabled=not is_jules)
                if st.button("Reject", key=f"rj_{r.lead_id}", disabled=not is_jules):
                    try:
                        lead_tab.reject(r.lead_id, why, user, lead_clock(), source_form=r.form)
                    except (PermissionError, ValueError) as e:
                        st.error(f"Not rejected: {e}.")
                    else:
                        rerun()
    lead_cols = {"at": "Time", "name": "Name", "company": "Company", "job_title": "Job title", "assignee": "Goes to",
                 "form": "Form", "reason": "Reason"}
    with st.expander(f"Routed to the account manager ({int((df.lane == 'route_to_account_manager').sum())})"):
        am = lead_tab.lane_rows(df, "route_to_account_manager")
        st.table(am[["at", "name", "company", "job_title", "assignee", "reason"]].assign(
            reason=am.reason.map(sentence)).rename(columns=lead_cols).set_index("Time"))
    with st.expander(f"Rejected, each with its reason ({int(df.lane.isin(['reject_with_reason', 'repeat']).sum())})"):
        rj = pd.concat([lead_tab.lane_rows(df, "reject_with_reason"), lead_tab.lane_rows(df, "repeat")])
        st.table(rj[["at", "name", "company", "job_title", "form", "reason"]].assign(
            form=rj.form.str.replace("_", " "), reason=rj.reason.map(sentence)).rename(columns=lead_cols).set_index("Time"))

    # ---- AE marks
    st.subheader("Account executives: was the call a fit?", anchor=False)
    me = next((a for a in aes if lead_tab.marks.same_person(user, a)), None)
    calls = lead_tab.calls(me)
    if me is None:
        html(f"<span class='muted'>Only the call's AE marks it ({esc(', '.join(aes))}). Showing every booked call.</span>")
    if not len(calls):
        html(f"<span class='muted'>No calls booked yet. In this demo a call is booked when {esc(jules.split()[0])} "
             "approves a link.</span>")
    who_ = lead_tab.lead_names(calls.lead_id) if len(calls) else None
    for r in calls.itertuples():
        c1, c2, c3, c4 = st.columns([5, 2, 1, 1], gap="small", vertical_alignment="center")
        mt = MARK_TYPE_WORDS.get(r.mark_type, r.mark_type) if pd.notna(r.mark_type) and r.mark_type else ""
        done = (f"{r.mark.replace('_', '-')}{' (' + mt + ')' if mt else ''}, by {r.marked_by}"
                if pd.notna(r.mark) else "unmarked")
        n = who_[who_.lead_id == r.lead_id]
        label = f"{n.company.iloc[0]} ({n.name.iloc[0]})" if len(n) else str(r.lead_id)
        c1.markdown(f"{esc(label)} with {esc(r.ae)}, meeting {esc(when(r.meeting_at))}: **{esc(done)}**")
        typ = c2.selectbox("Type (if not fit)", list(cfg["bar"]["mark_types"]), index=None, key=f"mt_{r.call_id}",
                           placeholder="Type (if not fit)", label_visibility="collapsed", disabled=me is None,
                           format_func=lambda t: MARK_TYPE_WORDS.get(t, t).capitalize(),
                           help="A not-fit with no type counts as a student, vendor or existing customer (links off) "
                                "until you add the type.")
        early = pd.Timestamp(r.meeting_at) > lead_clock()      # REVIEW_K M6: marks only after the meeting
        for col, m_, lab in ((c3, "fit", "Fit"), (c4, "not_fit", "Not fit")):
            if col.button(lab, key=f"mk_{m_}_{r.call_id}", disabled=me is None or early,
                          help="Mark the call after the meeting." if early else None):
                try:
                    lead_tab.mark(r.call_id, m_, user, lead_clock(), typ or None)
                except (PermissionError, ValueError, KeyError) as e:
                    st.error(f"Not marked: {e}.")
                else:
                    rerun()

    # ---- bar and Renata's switch
    bs = lead_tab.bar_status(now)
    st.subheader("The bar", anchor=False)
    st.markdown(f"Links are **{'ON' if bs['links_on'] else 'OFF'}**."
                + ("" if bs["links_on"] else f" Off from {when(bs['off_from'])}: {sentence(bs['reason'])} New links, "
                   f"and links still waiting for {jules.split()[0]}'s click from any day, become holds."))
    c1, c2, c3 = st.columns(3)
    c1.metric(f"Not-fit (last {bs['window']} calls)", f"{bs['not_fit']} of {bs['decided']}",
              help=f"Calls decided since links were last turned on. Trips above {bs['max_not_fit']} in "
                   f"{bs['window']}. A call unmarked {cfg['bar']['unmarked_days']} days after the meeting counts as "
                   "not-fit.")
    c2.metric("Unmarked, counted as not-fit", f"{bs['unmarked_counted']}")
    c3.metric("Zero-tolerance bookings", f"{bs['zero_tolerance']}",
              help="Student, vendor or existing customer, or a not-fit with no type yet. One is enough to turn links off.")
    if bs["since_on"] is not None:
        html(f"<span class='muted'>Counting calls decided since {esc(bs['owner'])} turned links on at "
             f"{esc(when(bs['since_on']))}, whenever they were booked.</span><br>")
    if len(bs["needs_type"]):
        nt = len(bs["needs_type"])
        html(f"<span class='muted'>{plural(nt, 'not-fit mark')} {'needs' if nt == 1 else 'need'} a type; until "
             f"typed, {'it counts' if nt == 1 else 'each counts'} as zero tolerance.</span><br>")
    pr = bs["proven"]
    html(f"<span class='muted'>{pr['marked']} of {pr['needed']} marked calls since links were last turned on "
         + ("needed before Jules's click can come off. Time passing never counts." if not pr["proven"]
            else "reached: the bar has held long enough for Jules's click to come off.") + "</span>")
    if len(bs["unmarked"]):
        with st.expander(f"{owner.split()[0]}'s daily list: {plural(len(bs['unmarked']), 'call')} unmarked past the "
                         "deadline"):
            um = bs["unmarked"]
            nm = lead_tab.lead_names(um.lead_id)
            st.table(pd.DataFrame({"Call": [f"{x.company.iloc[0]} ({x.name.iloc[0]})" if len(x) else lid for lid, x in
                                            ((lid, nm[nm.lead_id == lid]) for lid in um.lead_id)],
                                   "Meeting": um.meeting_at.map(when)}).set_index("Call"))
    if not bs["links_on"]:
        is_owner = lead_tab.marks.same_person(user, owner)
        note = st.text_input(f"Note (required). Only {owner} can turn links back on.", key="bar_note",
                             disabled=not is_owner)
        if st.button("Turn links back on", disabled=not is_owner):
            try:
                lead_tab.links_back_on(user, lead_clock(), note)
            except (PermissionError, ValueError) as e:
                st.error(f"Not changed: {e}.")
            else:
                rerun()
    if len(bs["log"]):
        with st.expander("Switch log"):
            lg = bs["log"]
            st.table(pd.DataFrame({"When": lg["at"].map(when),
                                   "Who": lg.who.map(lambda w: "Automatic (the bar)" if w == "bar" else w),
                                   "Change": lg.action.map({"off": "Links off", "on": "Links on"}),
                                   "Note": lg.reason.map(sentence)}).set_index("When"))

    # ---- replay box (read-only)
    rp = lead_tab._replay()
    rb, rsrc = leads_replay_box(lead_tab.rules.CONFIG.read_text(), _stat_tuple(rp.OUT))
    with st.container(border=True):
        html("**Replay: Jan to Aug 2026 inbound forms (read-only)**")
        if rb is None:
            html(f"<span class='muted'>The replay has not been built yet ({esc(rsrc)}).</span>")
        else:
            c1, c2, c3 = st.columns(3)
            c1.metric("First response with the desk", f"{rb['sup_median']:.1f} h",
                      help=f"Median. 90th percentile {rb['sup_p90']:.1f} h. Jules clicks every link.")
            c2.metric("First response today", f"{rb['today_median']:.1f} h",
                      help=f"Median, same leads. 90th percentile {rb['today_p90']:.1f} h.")
            c3.metric("Bad links on this data", f"{rb['known_bad']} of {rb['links']}",
                      help=f"Honest range {rb['low_pct']:.0f} to {rb['high_pct']:.1f}%: {rb['unexplained']} links went "
                           "to leads disqualified with no reason.")
            html(f"<span class='muted'>Medians. 90th percentile: {rb['sup_p90']:.1f} h with the desk, "
                 f"{rb['today_p90']:.1f} h today.</span>")
            html(f"<p class='line'>Bad links: {rb['known_bad']} on this data, but the honest range is "
                 f"{rb['low_pct']:.0f} to {rb['high_pct']:.1f}% ({rb['unexplained']} of {rb['links']} links went to leads "
                 "Jules disqualified without a reason). <b>The data is synthetic:</b> every spam, student and competitor "
                 "lead has a blank company size and vendors use four job titles, so the 0 comes from how the data was "
                 "made. Real leads will be messier; the AE marks and the bar are the real check.</p>")
            # v2 (reviewer feedback: "real" versus "synthetic" was never answered to the COO)
            html("<p class='line'><b>Real or synthetic, in one line:</b> the 630 form texts are every inbound form since "
                 "1 September in the case data room, so they are the real records of that data room; the data room "
                 "itself describes a fictional company, so every number here is measured on synthetic data. "
                 f"<b>What {rb['high_pct']:.1f}% means:</b> of {rb['links']} booking links, none went to a known bad type "
                 f"of lead, but {rb['unexplained']} went to leads Jules later turned down without saying why, so up to "
                 f"about 1 in {round(rb['links'] / max(rb['unexplained'], 1))} links could have gone to the wrong "
                 "person.</p>")

    # ---- backlog
    bl, bc, bp, pipe = leads_backlog(_marks_version())
    with st.container(border=True):
        tot = int(bc[bc.source == "total"].leads.iloc[0])
        html(f"**Backlog: {tot} partner referrals and event scans never answered** "
             + ", ".join(f"{int(r.leads)} {r.source.replace('_', ' ')}s" for r in bc[bc.source != 'total'].itertuples())
             + ". <span class='muted'>They pass the rules and are still open.</span>")
        html(f"<p class='line'><b>The bar, written before she starts:</b> {esc(lead_tab.BACKLOG_BAR)}</p>")
        html("**Partner referrals by referring partner** <span class='muted'>The data room has no partner names, so "
             "every historic referral is \"not recorded\", its own group. Jules records the partner on each new one.</span>")
        st.dataframe(bp.rename(columns={"referring_partner": "Referring partner", "leads": "Leads",
                                        "under_90_days": "Under 90 days old"}), hide_index=True, width="stretch")
        st.dataframe(bl.assign(source_form=bl.source_form.str.replace("_", " ")).rename(columns={
            "lead_id": "Lead", "source_form": "Source", "created": "Received", "age_days": "Days waiting",
            "name": "Name", "company": "Company", "job_title": "Job title", "size": "Size", "status": "Status",
            "referring_partner": "Referring partner"}), hide_index=True, width="stretch", height=240)
    with st.container(border=True):
        html("**Pipeline by referring partner (all partner referrals)** <span class='muted'>Leads, opportunities and "
             "won business from every partner referral, by the partner Jules recorded.</span>")
        st.dataframe(pipe.rename(columns={
            "referring_partner": "Referring partner", "referrals": "Referrals", "opportunities": "Opportunities",
            "open_opportunities": "Open", "open_pipeline_arr": "Open pipeline (ARR)", "won": "Won",
            "won_arr": "Won ARR"}), hide_index=True, width="stretch",
            column_config={"Open pipeline (ARR)": st.column_config.NumberColumn(format="dollar"),
                           "Won ARR": st.column_config.NumberColumn(format="dollar")})


SCREEN_FNS = {"marcus": screen_marcus, "dana": screen_dana, "am": screen_am, "sent": screen_sent, "held": screen_held,
              "disputes": screen_disputes, "ai_replay": screen_ai_replay, "renewals": screen_renewals,
              "leads": screen_leads}


@st.fragment
def screen_fragment(name: str):
    """One screen. A click inside it reruns only this function (st.rerun(scope="fragment")), not the sidebar, the
    header or the footer. On those reruns the collections data is rebuilt first; the cache key (q.load_key) moves with
    every write, so the screen never shows the state from before the click."""
    global _fresh
    if name in COLLECTIONS and not _fresh:
        refresh()
    _fresh = False
    SCREEN_FNS[name]()


screen_fragment(screen)

# ------------------------------------------------------------------ footer (collections screens)
if screen in COLLECTIONS:
    rs = q.recon_summary(b.recon)
    if rs["n_fail"]:
        status = f"{plural(rs['n_fail'], 'reconciliation check')} FAIL. Do not trust today's queue."
    else:
        status = "Books tie."
    warn = f", {rs['n_warn']:.0f} warning" if rs["n_warn"] else ""
    html(f"<div class='footer'><b>{status}</b> {rs['n_pass']:.0f} of {rs['n']:.0f} reconciliation checks pass{warn} "
         f"(data built as of {day(rs['as_of'])} {pd.Timestamp(rs['as_of']).year}). All unpaid this morning, including "
         f"invoices not yet due: {money(head['unpaid_amount'])} across {int(head['n_unpaid'])} invoices.</div>")
    with st.expander("Reconciliation checks and data sources"):
        rc_ = q.sql("""SELECT name AS "Check", result AS "Result", actual AS "Actual", expected AS "Expected",
                              description AS "What it checks" FROM rc WHERE severity <> 'info' ORDER BY check_id""",
                    rc=b.recon)
        st.dataframe(rc_, hide_index=True, width="stretch")
        st.caption(f"Checked {rs['checked_at']}. Data sources (for the builder): "
                   + "; ".join(f"{k}: {v}" for k, v in b.sources.items()) + ".")
else:
    html("<div class='footer'>A replay on Ledgerline's own records, which end 31 October 2026. Nothing leaves this "
         "machine.</div>")
