"""Tone guard: a deterministic checker for every draft (template or AI).

    import sys; sys.path.insert(0, "tool/collections")
    import tone
    flags = tone.check(subject, body, ctx)   # [] means pass
    tone.passes(subject, body, ctx)          # bool

Each failed check is a Flag(rule, detail). Rules:

  T1 threat            suspension, agency, legal, final notice, penalties, ultimatums
  T2 caps_subject      shouting subject line
  F1 amount_mismatch   a dollar figure that is not an amount on the invoice record
  F2 date_mismatch     a date that is not a date on the record
  F3 invoice_unknown   an invoice id that is not in this message's record set
  F4 days_mismatch     "N days past due" where N is not the record's days past due
  S1 settings_path     a settings path other than "Settings > Billing engine"
  S2 stale_billing     behaviour the 16 March 2026 billing engine no longer has
  E1 em_dash           em dash, en dash or "--"
  C1 wrong_name        greeting name is not the contact on the record
  C2 stale_contact     names or addresses a contact who has left the firm
  C3 recipient         To address is not the active contact on the record
  P1 placeholder       an unfilled {{placeholder}} survived
  R1 person_required   top 50, disputed, held or escalated: never auto-send

Text is normalised first (number words to digits, "N dollars" read as an
amount, dash look-alikes U+2010 to U+2015 and U+2212 mapped), and the dash
look-alikes themselves are blocked by E1.

The guard never rewrites a draft. A fail routes the draft to a person.

ctx keys (all optional except where a check needs them):
  audience            "customer" (default) or "internal"
  invoices            list of dicts: invoice_id, amount, due_date, issue_date,
                      days_past_due, card_retry_until (dates as date/datetime/str)
  customer_names      names to ignore in the threat scan (a firm called
                      "Fairbanks Legal" is not a legal threat)
  expected_first_name first name the greeting must use
  contact_email       the active contact's address; to_email must equal it
  to_email            address the draft goes to
  stale_contacts      list of (name, email) for contacts who left the firm
  extra_amounts       other figures the record allows (ARR, totals)
  extra_dates         other dates the record allows (renewal, ticket dates)
  extra_days          other day counts the record allows (pay history)
  is_top50, is_disputed, decision_outcome   routing facts for R1

Lines that start with ">" are quotations of customer text (ticket evidence in
internal notices) and are skipped by the threat and figure checks.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

ALLOWED_SETTINGS_PATH = "Settings > Billing engine"


@dataclass(frozen=True)
class Flag:
    rule: str
    detail: str

    def __str__(self) -> str:
        return f"{self.rule}: {self.detail}"


# ---------------------------------------------------------------- block lists

THREAT_PATTERNS = [
    (r"\bsuspen(d|ds|ded|ding|sion)\b", "suspension"),
    (r"\bcollections?\s+agenc(y|ies)\b", "collections agency"),
    (r"\bdebt\s+collect\w*", "debt collection"),
    (r"\bthird[- ]party\s+collect\w*", "third-party collection"),
    (r"\blegal\b", "legal"),
    (r"\b(attorney|lawyer|solicitor)s?\b", "lawyer"),
    (r"\b(court|lawsuit|litigation|sue|suing)\b", "court action"),
    (r"\bfinal\s+(notice|demand|warning|reminder)\b", "final notice"),
    (r"\bcosts?\s+of\s+collection\b", "costs of collection"),
    (r"\bno\s+(other\s+)?choice\b", "no choice"),
    (r"\bcredit\s+(bureau|agenc\w+|rating|report\w*|score)\b", "credit reporting"),
    (r"\blate\s+(fee|charge|penalt\w+)s?\b", "late fee"),
    (r"\binterest\s+(will|may)\s+be\s+(added|charged)\b", "interest penalty"),
    (r"\bterminat\w*", "termination"),
    (r"\bcut\s+off\b", "cut off"),
    (r"\b(disable|revoke|lose|remove|block|restrict)\w*\s+(your\s+|all\s+)?(user\s+)?access\b", "loss of access"),
    (r"\bfailure\s+to\s+pay\b", "failure to pay"),
    (r"\b(immediate|urgent)\s+(action|payment)\b", "urgent demand"),
    (r"\bwithin\s+\d+\s+(business\s+|working\s+)?days\b", "deadline ultimatum"),
    (r"\bescalat\w+\s+(this\s+)?(to|further)\b", "escalation threat"),
    # polite threats (REVIEW_D finding 1)
    (r"\b(paus\w*|hold|freez\w*|limit\w*|interrupt\w*|restrict\w*|review\w*|deactivat\w*|lock\w*)\b[^.\n]{0,40}?\b(account|access|service|subscription|portal|users?)\b",
     "pause, hold or review of account or service"),
    (r"\b(account|access|service|subscription)\s+(on\s+hold|status|review)\b", "account status or hold"),
    (r"\bon\s+hold\b", "hold on account"),
    (r"\b(recovery|debt)\s+(firm|partner|agenc\w+|specialist|service)s?\b", "debt recovery firm"),
    (r"\boutside\s+(firm|agenc\w+|party|parties|recovery|collector)\b", "outside firm"),
    (r"\bcounsel\b", "counsel"),
    (r"\breserve\w*\s+(our|its|all|the)\s+(\w+\s+)?rights\b", "reserve our rights"),
    (r"\bfurther\s+(steps|action|actions|measures)\b", "further steps"),
    (r"\b(forced|obliged|compelled)\s+to\b", "forced to"),
    (r"\brenewal\s+(terms|pricing|discount)\b", "renewal leverage"),
    (r"\bdisappoint\w*", "shaming"),
    (r"\bexpect\w*\s+(full\s+)?(payment|this|it)\s+(immediately|now|today|at once)\b", "pay-now demand"),
    (r"\bimmediately\b", "pay-now demand"),
    (r"\bconsequences?\b", "consequences"),
]

STALE_BILLING_PATTERNS = [
    (r"\bonce\s+more\s+in\s+(3|three)\s+days\b", "one retry in 3 days (now 3 retries over 7 days)"),
    (r"\bone\s+retry\b", "one retry (now 3 retries over 7 days)"),
    (r"\b(try|retry)\s+the\s+card\s+once\b", "single retry (now 3 retries over 7 days)"),
    (r"\bcharge\w*\s+(it\s+)?on\s+the\s+due\s+date\b", "card charged on the due date (policy: invoice date)"),
    (r"\btreated\s+as\s+30\s+days\b", "30-day proration (now exact days)"),
    (r"\bdivide\s+it\s+by\s+30\b", "30-day proration (now exact days)"),
    (r"\bvoid\s+(it|the\s+invoice)\s+and\s+(create|issue)\b", "void and reissue (now new version plus credit note)"),
    (r"\bUS\s+Central\s+time\b", "due dates in US Central (now firm's time zone)"),
    (r"\bno\s+email\b.*\bretr", "silent retries (now an email after each)"),
    (r"\b(again|once\s+more|retry|retried|re-?attempt\w*|try)\b[^.\n]{0,40}?\bin\s+\d+\s+(business\s+|working\s+)?days\b",
     "retry in N days (now 3 retries over 7 days)"),
    (r"\b(one|single|second|another)\s+(more\s+)?(attempt|try|retry)\b", "one more try (now 3 retries over 7 days)"),
    (r"\bcharg\w*\b[^.\n]{0,40}?\b(on\s+the\s+due\s+date|when\s+(the\s+invoice|it)\s+(falls|is|becomes)\s+due|when\s+due|at\s+the\s+due\s+date|on\s+its\s+due\s+date)\b",
     "card charged when due (policy: invoice date)"),
    (r"\b(?!3\b)(\d+)\s+(automatic\s+)?(retries|retry\s+attempts|attempts|tries)\b", "retry count other than three"),
]

MONTHS = {m.lower(): i for i, m in enumerate(
    ["January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"], 1)}
MONTHS.update({k[:3]: v for k, v in list(MONTHS.items())})
MONTHS["sept"] = 9

_ONES = ["zero", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten",
         "eleven", "twelve", "thirteen", "fourteen", "fifteen", "sixteen", "seventeen", "eighteen", "nineteen"]
_TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90}
NUM_WORDS = {w: i for i, w in enumerate(_ONES)}
NUM_WORDS.update(_TENS)
_NUM_TOKEN = r"(?:" + "|".join(sorted(list(NUM_WORDS) + ["hundred", "thousand", "and"], key=len, reverse=True)) + r")"
_NUM_PHRASE = re.compile(r"\b" + _NUM_TOKEN + r"(?:[\s-]+" + _NUM_TOKEN + r")*\b", re.I)

# dash look-alikes: U+2010..U+2015, U+2212 minus, U+2E3A/U+2E3B, U+FE58, U+FE63, U+FF0D
DASH_LOOKALIKES = re.compile("[\u2010-\u2015\u2212\u2e3a\u2e3b\ufe58\ufe63\uff0d]")

_MONTH_RE = r"(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?"
DATE_MDY = re.compile(_MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?", re.I)
DATE_DMY = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+" + _MONTH_RE + r"(?:,?\s+(\d{4}))?", re.I)
DATE_ISO = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
DATE_NUM = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2,4})\b")
AMOUNT_RE = re.compile(r"(?:\$|USD\s?)\s?(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s?([kKmM]\b)?")
AMOUNT_WORD_RE = re.compile(r"\b(\d{1,3}(?:,\d{3})+|\d+)(?:\.(\d{1,2}))?\s*(dollars?|usd|bucks)\b", re.I)
INV_RE = re.compile(r"\bINV-\d{5}\b")
DAYS_RE = re.compile(r"\b(\d+|[a-z]+(?:-[a-z]+)?)\s+days?\s+(?:past\s+due|overdue|late)\b", re.I)
GREETING_RE = re.compile(r"^\s*(?:hi|hello|dear|hey|good\s+morning)\s+([A-Z][\w'\-]+)", re.I)
BARE_NAME_RE = re.compile(r"^\s*([A-Z][\w'\-]+),\s*$")


# ---------------------------------------------------------------- helpers

def _to_date(v):
    if v is None or v == "":
        return None
    try:
        import pandas as pd
        if v is pd.NaT or (isinstance(v, float) and v != v):
            return None
        if isinstance(v, pd.Timestamp):
            return v.date()
    except ImportError:  # pragma: no cover
        pass
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def _words_to_int(phrase: str):
    total, cur, seen = 0, 0, False
    for tok in re.split(r"[\s-]+", phrase.lower()):
        if tok == "and" or not tok:
            continue
        seen = True
        if tok in NUM_WORDS:
            cur += NUM_WORDS[tok]
        elif tok == "hundred":
            cur = max(cur, 1) * 100
        elif tok == "thousand":
            total += max(cur, 1) * 1000
            cur = 0
    return total + cur if seen else None


def normalise(text: str) -> str:
    """Spelled-out numbers to digits ("seventeen" -> "17", "one thousand twenty" -> "1020")
    and dash look-alikes to "-" before the figure and phrase checks. The em dash
    check (E1) runs on the raw text, so look-alikes are still blocked in output."""
    text = DASH_LOOKALIKES.sub("-", text)

    def rep(m):
        ph = m.group(0)
        if ph.strip().lower() in ("and", "one"):  # "one" alone is too often a pronoun
            return ph
        n = _words_to_int(ph)
        return str(n) if n is not None else ph
    return _NUM_PHRASE.sub(rep, text)


def _unquoted(text: str) -> str:
    return "\n".join(l for l in text.splitlines() if not l.lstrip().startswith(">"))


def _strip_names(text: str, names) -> str:
    out = re.sub(r"\S+@\S+", " ", text)  # addresses like x@fairbankslegal.example
    for n in sorted({n for n in names if n}, key=len, reverse=True):
        out = re.sub(re.escape(n), " ", out, flags=re.I)
    return out


def _dates_in(text: str):
    """Yield (matched_text, year_or_None, month, day)."""
    taken = []
    for m in DATE_MDY.finditer(text):
        mon = MONTHS.get(m.group(1).lower().rstrip("."), MONTHS.get(m.group(1).lower()[:3]))
        taken.append(m.span())
        yield m.group(0), (int(m.group(3)) if m.group(3) else None), mon, int(m.group(2))
    for m in DATE_DMY.finditer(text):
        if any(a <= m.start() < b for a, b in taken):
            continue
        mon = MONTHS.get(m.group(2).lower().rstrip("."), MONTHS.get(m.group(2).lower()[:3]))
        yield m.group(0), (int(m.group(3)) if m.group(3) else None), mon, int(m.group(1))
    for m in DATE_ISO.finditer(text):
        yield m.group(0), int(m.group(1)), int(m.group(2)), int(m.group(3))
    for m in DATE_NUM.finditer(text):
        y = int(m.group(3))
        y = y + 2000 if y < 100 else y
        yield m.group(0), y, int(m.group(1)), int(m.group(2))


def _amounts_in(text: str):
    for m in AMOUNT_WORD_RE.finditer(text):
        yield m.group(0).strip(), float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
    for m in AMOUNT_RE.finditer(text):
        v = float(m.group(1).replace(",", "") + ("." + m.group(2) if m.group(2) else ""))
        if m.group(3):
            v *= 1_000 if m.group(3).lower() == "k" else 1_000_000
        yield m.group(0).strip(), v


# ---------------------------------------------------------------- checks

def check_threat(subject, body, ctx):
    names = list(ctx.get("customer_names") or [])
    text = _strip_names(normalise(subject + "\n" + _unquoted(body)), names)
    flags = []
    for pat, label in THREAT_PATTERNS:
        m = re.search(pat, text, re.I)
        if m:
            flags.append(Flag("T1 threat", f"{label}: '{m.group(0)}'"))
    return flags


def check_caps_subject(subject, body, ctx):
    subject = _strip_names(subject, ctx.get("customer_names") or [])
    ok = {"INV", "USD", "FYI", "LLP", "LLC", "CPA", "CPAS", "VAT", "ACH", "ARR"}
    words = [w for w in re.findall(r"[A-Za-z]{3,}", subject) if w.upper() not in ok]
    caps = [w for w in words if w.isupper()]
    if words and (len(caps) >= 2 or len(caps) == len(words)):
        return [Flag("T2 caps_subject", f"capitals in subject: {' '.join(caps)}")]
    return []


def _allowed_dates(ctx):
    out = set()
    for inv in ctx.get("invoices") or []:
        for k in ("due_date", "issue_date", "card_retry_until"):
            d = _to_date(inv.get(k))
            if d:
                out.add(d)
    for d in ctx.get("extra_dates") or []:
        d = _to_date(d)
        if d:
            out.add(d)
    return out


def check_amounts(subject, body, ctx):
    invs = ctx.get("invoices") or []
    allowed = {round(float(i["amount"]), 2) for i in invs if i.get("amount") is not None}
    # totals are not summed here: drafting computes them in DuckDB and passes
    # them in extra_amounts (all math in DuckDB, A_HANDOFF hard rule)
    allowed |={round(float(a), 2) for a in ctx.get("extra_amounts") or []}
    flags = []
    for raw, v in _amounts_in(normalise(subject + "\n" + _unquoted(body))):
        if round(v, 2) not in allowed:
            flags.append(Flag("F1 amount_mismatch", f"'{raw}' is not an amount on the record"))
    return flags


def check_dates(subject, body, ctx):
    allowed = _allowed_dates(ctx)
    flags = []
    for raw, y, mth, d in _dates_in(subject + "\n" + _unquoted(body)):
        ok = any(a.month == mth and a.day == d and (y is None or a.year == y) for a in allowed)
        if not ok:
            flags.append(Flag("F2 date_mismatch", f"'{raw}' is not a date on the record"))
    return flags


def check_invoice_ids(subject, body, ctx):
    known = {i["invoice_id"] for i in ctx.get("invoices") or []}
    found = set(INV_RE.findall(subject + "\n" + _unquoted(body)))
    return [Flag("F3 invoice_unknown", f"{x} is not in this message's record")
            for x in sorted(found - known)]


def check_days(subject, body, ctx):
    allowed = {int(i["days_past_due"]) for i in ctx.get("invoices") or []
               if i.get("days_past_due") is not None}
    allowed |= {int(x) for x in ctx.get("extra_days") or []}
    flags = []
    for m in DAYS_RE.finditer(normalise(subject + "\n" + _unquoted(body))):
        tok = m.group(1).lower()
        n = int(tok) if tok.isdigit() else NUM_WORDS.get(tok)
        if n is None:
            continue
        if n not in allowed:
            flags.append(Flag("F4 days_mismatch", f"'{m.group(0)}' but the record says {sorted(allowed) or 'none'}"))
    return flags


def check_settings_path(subject, body, ctx):
    text = normalise(subject + "\n" + _unquoted(body)).replace(ALLOWED_SETTINGS_PATH, "")
    m = (re.search(r"\b(Settings|Billing|Preferences|Payments?)\b[^.\n@]{0,25}?(->|=>|\u2192|>|/|\bthen\b|\bPayment\s+methods?\b|\bPreferences\b)", text)
         or re.search(r"\b(Account|Admin|Billing|Company|Firm)\s+Settings\b", text, re.I)
         or re.search(r"\b(->|=>|\u2192)\s*(Billing|Payment|Card|Settings)", text))
    if m:
        return [Flag("S1 settings_path", f"'{m.group(0)}' (since 16 March 2026 the path is '{ALLOWED_SETTINGS_PATH}')")]
    return []


def check_stale_billing(subject, body, ctx):
    text = normalise(subject + "\n" + _unquoted(body))
    return [Flag("S2 stale_billing", f"{label}: '{m.group(0)}'")
            for pat, label in STALE_BILLING_PATTERNS
            for m in [re.search(pat, text, re.I)] if m]


def check_em_dash(subject, body, ctx):
    text = subject + "\n" + body
    for ch, name in (("\u2014", "em dash"), ("\u2013", "en dash"), ("--", "double hyphen")):
        if ch in text:
            return [Flag("E1 em_dash", f"{name} found")]
    m = DASH_LOOKALIKES.search(text)
    if m:
        return [Flag("E1 em_dash", f"dash look-alike U+{ord(m.group(0)):04X} found")]
    # a spaced hyphen inside customer quotes ("> " lines or "...") is their wording
    if re.search(r"\w \- \w", re.sub(r'"[^"\n]*"', "", _unquoted(text))):
        return [Flag("E1 em_dash", "' - ' used as a dash")]
    return []


def _greeting_name(body: str):
    for line in body.splitlines():
        if not line.strip():
            continue
        m = GREETING_RE.match(line) or BARE_NAME_RE.match(line)
        return m.group(1) if m else None
    return None


def check_contacts(subject, body, ctx):
    flags = []
    want = ctx.get("expected_first_name")
    got = _greeting_name(body)
    if want and got and got.lower() != str(want).lower():
        flags.append(Flag("C1 wrong_name", f"greets '{got}', record contact is '{want}'"))
    if want and not got and ctx.get("audience", "customer") == "customer":
        flags.append(Flag("C1 wrong_name", "no greeting by name"))
    to = (ctx.get("to_email") or "").lower()
    text = (subject + "\n" + body).lower()
    for name, email in ctx.get("stale_contacts") or []:
        if email and (email.lower() == to or email.lower() in text):
            flags.append(Flag("C2 stale_contact", f"{email} left the firm"))
        elif name and name.lower() in text:
            flags.append(Flag("C2 stale_contact", f"{name} left the firm"))
        elif name and got and got.lower() == name.split()[0].lower() and (not want or got.lower() != str(want).lower()):
            flags.append(Flag("C2 stale_contact", f"greets {got}, who left the firm"))
    if ctx.get("audience", "customer") == "customer" and ctx.get("contact_email") is not None:
        if to != str(ctx["contact_email"]).lower():
            flags.append(Flag("C3 recipient", f"To '{to or 'none'}' is not the active contact {ctx['contact_email']}"))
    return flags


def check_placeholder(subject, body, ctx):
    m = re.search(r"\{\{[^}]*\}\}|\{\{|\}\}|\[(first name|name|amount|date|company)\]|<first_name>", subject + "\n" + body, re.I)
    return [Flag("P1 placeholder", f"'{m.group(0)}' left in the draft")] if m else []


def check_routing(subject, body, ctx):
    """R1: a top 50, disputed, held or escalated invoice can never go out unread,
    whatever the decision engine said. Fires only when the draft is meant for
    the customer; internal notices about these accounts are expected."""
    if ctx.get("audience", "customer") != "customer":
        return []
    why = []
    if ctx.get("is_top50"):
        why.append("top 50 account")
    if ctx.get("is_disputed"):
        why.append("invoice disputed in a ticket")
    if ctx.get("decision_outcome") in ("hold", "escalate"):
        why.append(f"decision is {ctx['decision_outcome']}")
    return [Flag("R1 person_required", "; ".join(why))] if why else []


CHECKS = [check_routing, check_placeholder, check_threat, check_caps_subject, check_amounts, check_dates,
          check_invoice_ids, check_days, check_settings_path, check_stale_billing,
          check_em_dash, check_contacts]


def check(subject: str, body: str, ctx: dict | None = None) -> list[Flag]:
    """All failed rules for a draft. Empty list = pass."""
    ctx = ctx or {}
    subject, body = subject or "", body or ""
    flags: list[Flag] = []
    for fn in CHECKS:
        flags.extend(fn(subject, body, ctx))
    return flags


def passes(subject: str, body: str, ctx: dict | None = None) -> bool:
    return not check(subject, body, ctx)


def rules_failed(flags) -> list[str]:
    return sorted({f.rule for f in flags})
