# Clinic Attendance — Phase 2 (Secretary dashboard + Doctor queue) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Give the secretary a daily attendance board on her dashboard: the 7 cards, the action buttons, filters, an overdue list and walk-ins.
- Give the doctor a patient queue (arrived / waiting / in progress / completed) with start and complete buttons.
- Both read from the Phase 1 visits API.

**Architecture:**
- **Shared front-end module `frontend/js/visits.js`:**
  - `VisitBoard` holds the pure logic: which actions a role sees for a visit, the card list, and the filter → query-string mapping. This logic is unit-tested with `node --test`.
  - It also holds a small DOM renderer and a modal used by both dashboards.
- **Backend:** one new endpoint, `GET /api/visits/queue`, for the doctor.
- **Existing behaviour kept:** the existing patient list and upcoming-follow-ups box on the secretary dashboard stay as they are, as an independent list.

**Tech Stack:** Vanilla JS (no build step), Django/DRF, Node 18+ `node:test` for the pure functions.

**Spec:** `docs/superpowers/specs/2026-12-14-clinic-attendance-design.md` §5–6 (phase 2), requirements §6 and §8.

## Global Constraints

- Branch `feature/clinic-attendance-management`. Never push to `main`.
- Every user-supplied string inserted into HTML goes through `escapeHtml`.
- Appointment times are displayed in the wall-clock convention: `scheduled_date` / `scheduled_time` from the API. Real timestamps (`checked_in_at`, …) are shown via `Intl` with `timeZone: "Asia/Baghdad"`.
- Buttons are only a convenience; the server enforces permissions.
- Secretary buttons: وصل، لم يحضر، تأجيل، إلغاء، زيارة بدون حجز، فتح الملف، فتح الفاتورة.
- Doctor queue: بدء المعاينة، إنهاء الزيارة، فتح الملف.
- Visits from an online booking:
  - تأجيل / إلغاء link to `bookings`' detail page (`secretary/booking.html?id=<booking_id>`) instead of calling the API.
  - "Open invoice" opens `doctor/patient.html?id=<pid>&tab=invoices`. There is no invoice↔visit link until Phase 4.
- Refresh after every successful action, plus every 60 s while the page is open. No WebSocket.
- The payment-status filter is deferred to Phase 4. It needs `Invoice.visit`.

## Review Focus

1. **Names with HTML characters** (e.g. `<b>`) must render as text, not markup. → Task 2 test `escapes_patient_name`.
2. **Overdue rule:** a confirmed visit becomes eligible for «لم يحضر» only after `scheduled + grace`. Before that the button is hidden, so the secretary isn't shown a button that will 400. → Task 2 test `no_show_hidden_before_grace`.
3. **Booking-linked visits:** they never show the in-page تأجيل/إلغاء buttons, only the link to the booking page. → Task 2 test `booking_visit_links_to_booking_page`.
4. **Stale open visits:** a patient checked in yesterday and never completed must still appear in the doctor's queue today, not vanish. → Task 1 test `test_queue_includes_open_visit_from_yesterday`.
5. **Role leakage:** the secretary must never see بدء/إنهاء, and the doctor sees every secretary action too (design §3 table). → Task 2 test `actions_by_role`.

---

### Task 1: Doctor queue endpoint

**Files:**
- Modify: `backend/clinic/views.py` (`VisitQueueView`), `backend/clinic/urls.py`
- Test: `backend/clinic/tests_visits.py` (`VisitQueueTests`)

**Interfaces:**
- Produces `GET /api/visits/queue` → `{"waiting": [...], "in_progress": [...], "completed": [...]}` (`ClinicVisitSerializer` rows):
  - `waiting` = `checked_in` from any day.
  - `in_progress` = `in_progress` from any day.
  - `completed` = completed today (Baghdad `event_bounds` on `completed_at`).
  - Ordered by `checked_in_at`.
- Permissions: `[IsAuthenticated, IsClinicStaff]`.

- [ ] **Step 1: Failing tests**
  - `test_queue_groups_by_status`: one checked_in, one in_progress, one completed now → one row in each list.
  - `test_queue_includes_open_visit_from_yesterday`: checked_in with `checked_in_at` = now − 1 day → in `waiting`.
  - `test_queue_excludes_completed_yesterday`.
  - `test_queue_patient_forbidden` (403).
- [ ] **Step 2:** Run `python manage.py test clinic.tests_visits.VisitQueueTests` → FAIL (404).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Commit** `clinic: doctor patient-queue endpoint`.

### Task 2: `frontend/js/visits.js` — pure logic + renderer

**Files:** Create `frontend/js/visits.js`, `frontend/js/visits.test.mjs`.

**Interfaces:**
- Produces global `VisitBoard`. It also sets `module.exports` when `module` exists, so node can import it via `createRequire`.
  - `VisitBoard.actionsFor(visit, role, nowWallMs, graceMinutes) -> string[]`. Action keys, in display order:
    - `confirmed`: `check_in`. Also `no_show` once `scheduled+grace <= now`. Then `reschedule`, `cancel` if there is no `booking_id`, else `open_booking`.
    - `needs_review`: `check_in`, `no_show`. Then `cancel` if there is no `booking_id`, else `open_booking`.
    - `no_show`: `late_arrival` (`correct` → `checked_in`).
    - `checked_in`: doctor gets `start`, `complete`.
    - `in_progress`: doctor gets `complete`.
    - Every visit gets `open_file` and `open_invoice` appended.
    - The doctor also gets `correct` on every visit.
  - `VisitBoard.cards(summary) -> {key,label,value}[]`, the 7 cards in this order:
    - `total` إجمالي مواعيد اليوم
    - `confirmed` المؤكدة
    - `attended` حضروا
    - `no_show` لم يحضروا
    - `cancelled` الملغاة
    - `waiting` بانتظار المعاينة
    - `completed` الزيارات المكتملة
  - `VisitBoard.queryFor(filters) -> string`: builds `?period=…|date_from=…&date_to=…&status=…&visit_type=…&q=…`, skipping empty values.
  - `VisitBoard.wallNowMs() -> number`: Baghdad wall clock as UTC ms, matching `scheduled_at`.
  - `VisitBoard.escapeHtml(s)`.
  - `VisitBoard.rowHtml(visit, role, nowWallMs, grace) -> string`.
  - `VisitBoard.mount(el, {role, onChanged})`: wires the buttons via event delegation. Calls `/api/visits/<id>/action`, prompts for reasons and dates in a small modal, then calls `onChanged`.

- [ ] **Step 1: Failing tests** in `visits.test.mjs`:
  - `actions_by_role`
  - `no_show_hidden_before_grace`
  - `booking_visit_links_to_booking_page`
  - `cards_order_and_labels`
  - `query_skips_empty`
  - `escapes_patient_name` (`rowHtml` with name `<b>x</b>` contains `&lt;b&gt;`)
- [ ] **Step 2:** Run `node --test frontend/js/visits.test.mjs` → FAIL (module missing).
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS. Syntax-check with `new Function`.
- [ ] **Step 5: Commit** `frontend: shared VisitBoard module for attendance screens`.

### Task 3: Secretary dashboard board

**Files:** Modify `frontend/secretary/dashboard.html` (add `<script src="../js/visits.js">`).

**Interfaces:**
- Consumes `VisitBoard`, `/api/visits`, `/api/visits/overdue`, `/api/visits/walk-in`, `/api/patients?search=`, and `/api/booking/staff/settings` (for the grace minutes; fall back to 30).
- New cards appear above the existing ones:
  1. **"مواعيد اليوم":** the 7 summary cards, then filters (period select today/week/month/year/custom + two dates, status select, visit type select, search box), then the table via `VisitBoard`.
  2. **"مواعيد متأخرة لم تُحسم":** the overdue list, same rows.
  3. **"تسجيل زيارة بدون حجز":** patient search → result rows with a "تسجيل الحضور الآن" button → POST walk-in.
- The existing "متابعة المراجعين" box and patient list stay unchanged below. The old "المريض وصل" button keeps working through the compat endpoint.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Verify: all `<script>` blocks pass `new Function`; div balance is equal.
- [ ] **Step 3:** Commit `secretary: daily attendance board, overdue list and walk-in registration`.

### Task 4: Doctor dashboard queue

**Files:** Modify `frontend/doctor/dashboard.html`.

- **New card "طابور المرضى اليوم":**
  - Three columns: بانتظار المعاينة (with count), قيد المعاينة, مكتملة اليوم.
  - Each row: name, file number, arrival time (Baghdad), and buttons from `VisitBoard.actionsFor(..., "doctor")` limited to `start`, `complete`, `open_file`.
  - It refreshes every 60 s.
- The existing patient list stays below.

- [ ] **Step 1:** Implement.
- [ ] **Step 2:** Same verification as Task 3.
- [ ] **Step 3:** Commit `doctor: patient queue on the dashboard`.

### Task 5: Screenshots + full verification

- [ ] **Step 1:** Run the backend suites (two halves + booking/reminders) → all PASS. Run `node --test` → PASS.
- [ ] **Step 2:** In the cloud workspace:
  - Copy of the branch, fresh SQLite, **synthetic data only** (no production data): 1 doctor, 1 secretary, ~8 fake patients, visits in every status.
  - Run the Django dev server and take Playwright screenshots of the secretary board and the doctor queue at 1366×900.
  - Send them to the user.
- [ ] **Step 3:** Commit the ledger and finish. Do not push.
