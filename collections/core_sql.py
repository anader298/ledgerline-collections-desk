"""SQL for the four contract objects (schema `core`), as DuckDB table macros.

Every macro takes one argument, `as_of` (a DATE or 'YYYY-MM-DD' string), and
reads only rows dated on or before it. Fields that have no history in the
data room (account manager, country, contact list, customer name) are the
2026-10-31 snapshot; see tool/WORKLOG.md section A.

Import note: this folder is called `collections`, which is also a standard
library package. Never `import collections.core_sql`; put
tool/collections on sys.path and `import core_sql`.
"""

AS_OF_DEFAULT = "2026-10-31"
TOP_N = 50  # "the 50 largest accounts"; measure = ARR of the contract in force

# Roles that receive invoices, in order of preference.
BILLING_ROLES = ("Billing contact", "Account admin and billing")
STALE_STATUS = "left the firm; still on invoice emails"

INVOICE_STATE = f"""
CREATE OR REPLACE MACRO core.invoice_state(as_of) AS TABLE
WITH p AS (SELECT CAST(as_of AS DATE) AS d),
inv AS (
    SELECT i.* FROM raw.finance_invoices i, p WHERE i.issue_date <= p.d
),
inforce AS (
    SELECT k.customer_id, k.arr, k.plan, k.term_start, k.term_end,
           row_number() OVER (ORDER BY k.arr DESC, k.customer_id) AS arr_rank
    FROM raw.customers_contracts k, p
    WHERE p.d BETWEEN k.term_start AND k.term_end
),
last_term AS (
    SELECT k.customer_id, arg_max(k.plan, k.term_start) AS plan,
           arg_max(k.arr, k.term_start) AS arr, max(k.term_end) AS term_end
    FROM raw.customers_contracts k, p
    WHERE k.term_start <= p.d
    GROUP BY 1
),
bill AS (
    SELECT customer_id, contact_id, first_name, last_name, email, role,
           row_number() OVER (
               PARTITION BY customer_id
               ORDER BY CASE role WHEN '{BILLING_ROLES[0]}' THEN 1 ELSE 2 END,
                        contact_id) AS rn
    FROM raw.customers_contacts
    WHERE status = 'active' AND role IN ('{BILLING_ROLES[0]}', '{BILLING_ROLES[1]}')
),
fallback AS (
    SELECT customer_id, contact_id, first_name, last_name, email, role,
           row_number() OVER (PARTITION BY customer_id ORDER BY contact_id) AS rn
    FROM raw.customers_contacts
    WHERE status = 'active' AND role = 'Account admin'
),
stale AS (
    SELECT customer_id, count(*) AS n_stale,
           string_agg(first_name || ' ' || last_name || ' <' || email || '>', '; '
                      ORDER BY contact_id) AS stale_contacts
    FROM raw.customers_contacts
    WHERE status = '{STALE_STATUS}' AND role IN ('{BILLING_ROLES[0]}', '{BILLING_ROLES[1]}')
    GROUP BY 1
),
base AS (
    SELECT
        i.invoice_id,
        i.customer_id,
        i.customer_name,
        c.name AS customer_name_master,
        i.type,
        i.issue_date,
        i.due_date,
        i.service_period_months,
        i.amount,
        i.currency,
        i.payment_method,
        (i.paid_date IS NULL OR i.paid_date > p.d) AS is_unpaid_ledger,
        CAST(p.d - i.due_date AS INTEGER) AS days_past_due,
        CAST(p.d - i.issue_date AS INTEGER) AS days_since_issue,
        CASE WHEN i.paid_date <= p.d THEN i.paid_date END AS closed_date_asof,
        CASE
            WHEN i.paid_date IS NOT NULL AND i.paid_date <= p.d
                THEN CASE WHEN i.status = 'written_off' THEN 'written_off' ELSE 'paid' END
            WHEN p.d - i.due_date <= 0 THEN 'open'
            WHEN i.payment_method = 'card' THEN 'payment_failed'
            ELSE 'overdue'
        END AS status_asof,
        coalesce(f.plan, lt.plan) AS plan,
        f.arr AS arr_asof,
        f.arr_rank,
        coalesce(f.arr_rank <= {TOP_N}, false) AS is_top50,
        CASE WHEN f.customer_id IS NOT NULL THEN 'active'
             WHEN lt.customer_id IS NOT NULL THEN 'churned'
             ELSE 'no_contract' END AS customer_status_asof,
        lt.arr AS last_arr,
        c.account_manager,
        c.country,
        c.billing_frequency,
        coalesce(b.first_name, fb.first_name) AS contact_first_name,
        coalesce(b.first_name || ' ' || b.last_name,
                 fb.first_name || ' ' || fb.last_name) AS contact_name,
        coalesce(b.email, fb.email) AS contact_email,
        coalesce(b.role, fb.role) AS contact_role,
        coalesce(b.contact_id, fb.contact_id) AS contact_id,
        (b.contact_id IS NULL AND fb.contact_id IS NOT NULL) AS contact_is_fallback,
        coalesce(s.n_stale, 0) > 0 AS contact_is_stale,
        s.stale_contacts,
        CASE WHEN f.customer_id IS NOT NULL THEN f.term_end + 1 END AS renewal_date,
        CASE WHEN i.payment_method = 'card' AND i.issue_date >= DATE '2026-03-16'
             THEN i.issue_date + 7 END AS card_retry_until,
        false AS is_synthetic,
        p.d AS as_of
    FROM inv i
    CROSS JOIN p
    LEFT JOIN raw.customers_customers c ON c.customer_id = i.customer_id
    LEFT JOIN inforce f ON f.customer_id = i.customer_id
    LEFT JOIN last_term lt ON lt.customer_id = i.customer_id
    LEFT JOIN bill b ON b.customer_id = i.customer_id AND b.rn = 1
    LEFT JOIN fallback fb ON fb.customer_id = i.customer_id AND fb.rn = 1
    LEFT JOIN stale s ON s.customer_id = i.customer_id
)
SELECT *,
    (is_unpaid_ledger AND days_past_due > 0) AS is_overdue,
    CASE WHEN NOT is_unpaid_ledger THEN NULL
         WHEN days_past_due <= 0 THEN 'Not yet due'
         WHEN days_past_due <= 30 THEN '1-30 days'
         WHEN days_past_due <= 60 THEN '31-60 days'
         WHEN days_past_due <= 90 THEN '61-90 days'
         ELSE 'Over 90 days' END AS aging_bucket
FROM base
"""

UNAPPLIED_RECEIPTS = """
CREATE OR REPLACE MACRO core.unapplied_receipts(as_of) AS TABLE
WITH p AS (SELECT CAST(as_of AS DATE) AS d)
SELECT y.payment_id, y.received_date, y.amount, y.method, y.payer_name, y.memo,
       CAST(p.d - y.received_date AS INTEGER) AS days_unapplied,
       false AS is_synthetic,
       p.d AS as_of
FROM raw.finance_payments y, p
WHERE y.received_date <= p.d
  AND (y.applied_date IS NULL OR y.applied_date > p.d)
"""

TICKETS = r"""
CREATE OR REPLACE MACRO core.tickets(as_of) AS TABLE
WITH p AS (SELECT CAST(as_of AS DATE) AS d)
SELECT t.ticket_id, t.customer_id, t.customer_name, t.created_at,
       CASE WHEN t.resolved_at IS NOT NULL AND t.resolved_at < p.d + INTERVAL 1 DAY
            THEN 'solved' ELSE 'open' END AS status_asof,
       t.category, t.priority, t.subject, t.body,
       list_sort(list_distinct(regexp_extract_all(
           coalesce(t.subject, '') || ' ' || coalesce(t.body, ''), 'INV-\d{5}')))
           AS invoice_ids_mentioned,
       t.channel, t.requester_name, t.requester_email, t.assignee,
       CASE WHEN t.first_response_at < p.d + INTERVAL 1 DAY THEN t.first_response_at END
           AS first_response_at_asof,
       CASE WHEN t.resolved_at < p.d + INTERVAL 1 DAY THEN t.resolved_at END
           AS resolved_at_asof,
       false AS is_synthetic,
       p.d AS as_of
FROM raw.support_tickets t, p
WHERE t.created_at < p.d + INTERVAL 1 DAY
"""

CUSTOMER_PAY_HISTORY = """
CREATE OR REPLACE MACRO core.customer_pay_history(as_of) AS TABLE
WITH p AS (SELECT CAST(as_of AS DATE) AS d),
pay AS (
    SELECT i.customer_id, i.invoice_id, i.payment_method, i.due_date,
           y.received_date, y.applied_date,
           CAST(y.received_date - i.due_date AS INTEGER) AS days_late
    FROM raw.finance_payments y
    JOIN raw.finance_invoices i ON i.invoice_id = y.invoice_id, p
    WHERE y.applied_date <= p.d
),
wo AS (
    SELECT i.customer_id, count(*) AS n_written_off, sum(i.amount) AS amt_written_off
    FROM raw.finance_invoices i, p
    WHERE i.status = 'written_off' AND i.paid_date <= p.d
    GROUP BY 1
)
SELECT c.customer_id,
       count(pay.invoice_id) AS n_paid,
       median(pay.days_late) AS median_days_late,
       round(100.0 * avg(CASE WHEN pay.days_late > 0 THEN 1.0 ELSE 0.0 END), 1) AS pct_late,
       max(pay.received_date) AS last_payment_date,
       count(pay.invoice_id) FILTER (WHERE pay.payment_method <> 'card') AS n_paid_noncard,
       median(pay.days_late) FILTER (WHERE pay.payment_method <> 'card') AS median_days_late_noncard,
       quantile_cont(pay.days_late, 0.9) AS p90_days_late,
       max(pay.days_late) AS max_days_late,
       count(pay.invoice_id) FILTER (WHERE pay.days_late >= 21) AS n_paid_21plus_late,
       coalesce(any_value(wo.n_written_off), 0) AS n_written_off,
       coalesce(any_value(wo.amt_written_off), 0) AS amt_written_off,
       false AS is_synthetic,
       any_value(p.d) AS as_of
FROM raw.customers_customers c
CROSS JOIN p
LEFT JOIN pay ON pay.customer_id = c.customer_id
LEFT JOIN wo ON wo.customer_id = c.customer_id
WHERE c.signup_date <= p.d
GROUP BY c.customer_id
"""

MACROS = {
    "invoice_state": INVOICE_STATE,
    "unapplied_receipts": UNAPPLIED_RECEIPTS,
    "tickets": TICKETS,
    "customer_pay_history": CUSTOMER_PAY_HISTORY,
}


def create_core(con) -> None:
    """Create schema `core` and the four macros. Expects schema `raw` in `con`."""
    con.execute("CREATE SCHEMA IF NOT EXISTS core")
    for sql in MACROS.values():
        con.execute(sql)
