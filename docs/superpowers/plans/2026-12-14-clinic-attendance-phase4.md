# Clinic Attendance — Phase 4 (Invoice ↔ visit + payment ledger) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Let an invoice optionally belong to one visit.
- Record every payment and refund as its own dated, idempotent transaction.
- Use both to fill the dashboard's paid / partial / unpaid visit indicators, the board's payment filter, and a "collected this period" revenue figure.

**Architecture:**
- `Invoice.visit` is a nullable FK. The existing `patient` FK is kept.
- New `PaymentTransaction` model. It is written inside `InvoiceActionView`'s `record_payment` and `refund` branches, in the same `transaction.atomic`, with the invoice row locked.
- `Invoice.amount_paid` stays the compatible cumulative value.
- Collected revenue comes from the ledger only. No historical payment dates are invented: the ledger starts empty.

**Spec:** design §6 phase 4; requirements §9, §10.

## Global Constraints

- **Unchanged:**
  - `Invoice.total_due()`, `compute_discount()`
  - `InvoiceItem`, `Service`, `ServiceVariant`, offers, discounts, free follow-up
  - WhatsApp invoice sending, the locking rules
  - Locked-invoice correction permissions
  - Doctor-only cancel/refund
  - The Arabic status strings
- **Linking a visit:**
  - The patient on a visit-linked invoice must equal the visit's patient, otherwise 400.
  - Standalone invoices (`visit` = null) keep working.
  - Reusing an already-open invoice never silently re-attributes it to a visit.
- **Payment idempotency:**
  - The client sends `idempotency_key`. A repeat with the same key adds nothing and returns 200 with the current invoice.
  - Without a key, the server generates one, so there is no dedupe.
- **Online booking fee:** an online-booking fee already verified is not recorded again automatically. The invoice for that visit shows `online_fee_paid_iqd` so staff don't charge it twice.
- **Branch:** `feature/clinic-attendance-management`. Never push to `main`.

## Review Focus

1. **Double click:** the same payment form submitted twice must not double `amount_paid`. → `test_same_idempotency_key_counts_once`.
2. **Full refund:** a refund leaves `amount_paid` as is (compat) but nets the collected revenue to 0. → `test_refund_nets_collected_revenue`.
3. **Patient mismatch:** linking a visit of patient A to an invoice of patient B → 400. → `test_link_visit_patient_mismatch`.
4. **Reused open invoice:** a reused open invoice keeps its visit (or none), and the response flags it. → `test_open_invoice_reuse_does_not_relink`.
5. **Collected vs invoiced:** an invoice created last month and paid today counts in today's collected revenue, and in last month's invoiced value. → `test_collected_vs_invoiced_periods`.

---

### Task 1: Models

**Files:** `clinic/models.py`, migration `0042`, `clinic/tests_payments.py`.

**Interfaces:**
- `Invoice.visit`: FK to `ClinicVisit`, null, `SET_NULL`, `related_name="invoices"`.
- `PaymentTransaction`:
  - Fields: `invoice` (FK, PROTECT, `related_name="transactions"`), `amount` (Float, > 0), `transaction_type` (`payment` | `refund`), `payment_method`, `transaction_at` (default `now`), `recorded_by` (FK User, null), `idempotency_key` (CharField 64, unique), `note`.
  - Constants: `PAYMENT`, `REFUND`.

**Tests:**
- `test_idempotency_key_unique`
- `test_invoice_visit_nullable`

**Commit:** `clinic: Invoice.visit link and PaymentTransaction ledger model`.

### Task 2: Ledger writes in `record_payment` / `refund`

- `record_payment` runs inside `transaction.atomic()`: lock the invoice, then check the key.
  - If the key exists, return early. The response is the current invoice.
  - Otherwise apply the existing cumulative logic unchanged, then create a `PaymentTransaction(payment)`. Amount must be > 0 to create a row; a 0-amount submit keeps the old behaviour and records no txn.
- `refund`: inside atomic, create a `PaymentTransaction(refund, amount=invoice.amount_paid)` when the amount is > 0, then apply the existing logic.

**Tests:**
- `test_payment_creates_transaction`
- `test_same_idempotency_key_counts_once`
- `test_refund_records_refund_transaction`
- `test_cancel_creates_no_transaction`
- Existing invoice tests must stay green.

**Commit:** `clinic: record payments and refunds in an idempotent ledger`.

### Task 3: Invoice ↔ visit

- `POST /api/invoices` accepts `visit`:
  - Validates that the visit exists and that `visit.patient_id == patient.id`.
  - When it returns an existing open invoice, it does not relink and adds `"visit_not_linked": true` if a visit was asked for and the invoice's visit differs.
- New `InvoiceActionView` action `link_visit` `{visit: id|null}`:
  - Staff only (secretary or doctor), same patient.
  - Not for cancelled or refunded invoices.
  - Writes `log_action(..., "invoice_visit_linked")`.
- `InvoiceSerializer` adds:
  - `visit`, `visit_summary` (`{id, status_label, scheduled_date, scheduled_time, checked_in_at}` | null)
  - `online_fee_paid_iqd`: the booking's `fee_iqd` when the visit's booking has `payment_status == verified`, else 0.

**Tests:**
- `test_create_invoice_for_visit`
- `test_link_visit_patient_mismatch`
- `test_standalone_invoice_still_works`
- `test_open_invoice_reuse_does_not_relink`
- `test_link_visit_action`
- `test_online_fee_shown_for_paid_booking_visit`

**Commit:** `clinic: link invoices to visits`.

### Task 4: Payment state of visits

**Files:** `clinic/visit_stats.py`, `clinic/serializers.py`, `clinic/views.py`.

- **Payment-state rule** for a visit's linked invoices, excluding cancelled and refunded:
  - `none`: no linked invoice.
  - `paid`: every linked invoice is paid.
  - `partial`: any partially paid, or a mix of paid and unpaid.
  - `unpaid`: all linked invoices unpaid.
- **New helper:** `payment_state_q(kind) -> Q` for ClinicVisit querysets, returns a Q built from Exists subqueries.
- **Stats:** `attendance_stats` fills `paid_visits`, `partially_paid_visits` and `unpaid_visits` for attended visits, plus the new key `visits_without_invoice`.
- **Visits API:** `GET /api/visits` takes `payment=paid|partial|unpaid|none`.
- **Visit rows:** `ClinicVisitSerializer` adds `payment_state` and `invoice_id` (latest non-cancelled linked invoice or null).

**Tests:**
- `test_visit_payment_states`
- `test_stats_paid_partial_unpaid`
- `test_unpaid_visit_still_attended`
- `test_visits_payment_filter`

**Commit:** `clinic: visit payment state from linked invoices`.

### Task 5: Revenue report — collected vs invoiced

- `RevenueReportView` keeps the `totals` key unchanged (legacy, by invoice creation).
- New `collected` block: `{today, this_week, this_month, this_year}`.
  - Values are net payments minus refunds, by `transaction_at` on Baghdad calendar periods.
- New `collected_in_range`: net collected for `date_from` / `date_to` (when given).
- New `invoiced_in_range`: sum of `total_due()` of non-cancelled invoices created in the range.
- New `ledger_since`: date of the first transaction, or null.

**Tests:**
- `test_collected_vs_invoiced_periods`
- `test_refund_nets_collected_revenue`
- `test_legacy_totals_unchanged`

**Commit:** `clinic: revenue report separates collected (ledger) from invoiced`.

### Task 6: Front end

- **`visits.js`:**
  - `open_invoice` opens `invoice.html?id=<invoice_id>` when linked, else `patient.html?id=<pid>&tab=invoices&visit=<vid>`.
  - Rows show a payment badge.
  - Node tests updated: `open_invoice_links_to_linked_invoice`, `payment_badge`.
- **Secretary board:** a payment filter select; the "deferred" note is removed.
- **`patient.html`:** "new invoice" passes `visit` from the URL `visit` param, shows a note when `visit_not_linked`, and passes the visit id when present.
- **`invoice.html`:**
  - Shows the linked visit (or "غير مرتبطة بزيارة") with a "ربط بزيارة" select of that patient's attended visits (`/api/visits?...`).
  - Shows the online fee warning.
  - Payment submit sends a per-attempt `idempotency_key` (`crypto.randomUUID()`), regenerated after success.
- **`reports.html`:** a new row of 4 "المحصّل فعلياً" cards plus `ledger_since` note; existing cards relabelled "حسب تاريخ إنشاء الفاتورة".
- **`summary.html`:** payment cards now show values, the note is removed, and «بدون فاتورة» is added.

**Commit:** `frontend: invoices linked to visits, payment ledger in reports`.

### Task 7: Verification + screenshots (synthetic data)
