# Clinic Attendance — Phase 3 (Doctor dashboard indicators) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:**
- Make `DoctorDashboardStatsView` report real attendance from `ClinicVisit`: unique attended patients, actual visits, new vs returning patients, appointment outcomes, and attendance / no-show rates.
- Keep "registered patients" as a separate administrative number.
- Restrict BMI / goals / treatment counts to patients who actually attended.
- Keep every old API key.

**Architecture:**
- Pure aggregation lives in a new `clinic/visit_stats.py` (`attendance_stats(...)`), unit-tested against fixed-date fixtures.
- The view resolves the period into a `StatsWindow` and merges legacy keys with the new ones.
- `doctor/summary.html` shows the new indicators and offers both calendar periods and the old rolling ones.

**Tech Stack:** Django ORM aggregates, vanilla JS.

**Spec:** design §6 phase 3; requirements §7, §12, §16.

## Global Constraints

- **Branch:** `feature/clinic-attendance-management`. Never push to `main`.
- **Attended:**
  - Status ∈ `ATTENDED` (`checked_in`, `in_progress`, `completed`), counted by **`visit_at`**, which is real UTC.
  - Opening a file, `ProgressEntry`, an invoice, a confirmed booking or a paid online fee never count.
- **Appointment outcomes** (`confirmed` / `no_show` / `cancelled` / `rescheduled`): counted by **`scheduled_at`**, which is wall-clock.
- **Registered patients:** counted by `Patient.created_at`.
- **Rates:**
  - `attendance_rate = attended_booked / (attended_booked + no_show)`.
  - `no_show_rate = no_show / (…)`.
  - Denominator: booked appointments with `scheduled_at` in the window (walk-ins, upcoming, cancelled and rescheduled are excluded).
  - Values are percentages rounded to 2 decimals; `null` when the denominator is 0.
- **Periods:**
  - Legacy `week` / `month` / `year` stay **rolling** 7 / 30 / 365 days (old behaviour).
  - New `today`, `this_week`, `this_month`, `this_year` are Baghdad calendar periods via `visit_time.period_dates`.
  - `date_from` / `date_to` give a custom range.
- **Legacy keys stay present:**
  - `period`, `total_patients` (= registered), `obese`, `overweight`, `normal`, `underweight`, `goal_*`, `bookings`, `followups`, `mounjaro`, `ozempic`, `diet`, `fat_burning`.
  - BMI and goal keys now describe **attended patients by their latest assessment** (`bmi_basis: "attended_latest_assessment"`).
- **Payment-linked indicators** (`paid_visits`, `partially_paid_visits`, `unpaid_visits`) return `null` until Phase 4 links invoices to visits.

## Review Focus

1. **Month boundary in Baghdad:** a visit at 00:30 Baghdad on 1 Dec (21:30Z on 30 Nov) counts in December, not November. → `test_month_boundary_uses_baghdad_time`.
2. **Visit counted in its own month:** a patient attended in December and booked a new appointment in January; December still counts that visit. → `test_attendance_stays_in_month_of_visit`.
3. **Patient seen 3 times:** counts as 1 patient and 3 visits. → `test_three_visits_one_patient`.
4. **Empty window:** rates are `null`, not a division error. → `test_rates_null_when_no_resolved_appointments`.
5. **Patients who never attended:** a registered patient with no visits is excluded from BMI / goals / diet counts. → `test_bmi_and_goals_only_for_attended_patients`.

---

### Task 1: `clinic/visit_stats.py`

**Files:** Create `backend/clinic/visit_stats.py`. Test: `backend/clinic/tests_visit_stats.py`.

**Interfaces:**
- `StatsWindow(event_lo, event_hi, sched_lo, sched_hi, d_from, d_to, label)`: a dataclass.
- `window_for(params, now=None) -> StatsWindow`:
  - Legacy `week` / `month` / `year`: rolling. `event = [now − N days, now]`; `sched = the same span shifted to wall-clock`.
  - `today`, `this_week`, `this_month`, `this_year`: calendar via `period_dates` + `event_bounds` / `scheduled_bounds`.
  - Custom: from `date_from` / `date_to`.
  - Default: `month`.
- `attendance_stats(w) -> dict` with keys:
  - `registered_patients`, `unique_attended_patients`, `actual_visits`, `clinic_visits`, `online_completed_visits`
  - `new_attended_patients`, `returning_patients`
  - `confirmed_appointments`, `pending_booking_requests` (current pending count, regardless of period)
  - `completed_visits`, `in_progress_visits`, `no_show_appointments`, `cancelled_appointments`, `rescheduled_appointments`
  - `walk_in_visits`, `paid_visits`, `partially_paid_visits`, `unpaid_visits`
  - `attendance_rate`, `no_show_rate`
- `attended_patient_ids(w) -> QuerySet[int]`

- [ ] **Step 1: Failing tests:**
  - `test_acceptance_100_bookings`: requirements §16. Expect 50 visits, 40 patients, 66.67, 33.33, pending 5, confirmed 10, cancelled 10.
  - `test_three_visits_one_patient`
  - `test_new_vs_returning`
  - `test_month_boundary_uses_baghdad_time`
  - `test_attendance_stays_in_month_of_visit`
  - `test_rates_null_when_no_resolved_appointments`
  - `test_walk_in_and_online_split`
  - `test_legacy_month_is_rolling_30_days`
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5:** Commit `clinic: attendance statistics from ClinicVisit`.

### Task 2: `DoctorDashboardStatsView` uses it

**Files:** Modify `backend/clinic/views.py`. Test: `tests_visit_stats.py` (`DashboardStatsApiTests`).

- BMI / goals:
  - Population: `attended_patient_ids(w)`.
  - BMI source: latest `ProgressEntry.bmi`, else `Assessment.bmi`.
- `followups`: distinct attended patients whose visit was not their first. This was `ProgressEntry`-based before; now it is `returning_patients`, which keeps the key.
- `bookings`: confirmed + attended + no_show visits scheduled in the window.
- Treatment counts:
  - `mounjaro`: distinct patients with `MounjaroDose` `dose_mg > 0` in the window (unchanged source).
  - `ozempic`: the same from `OzempicDose`.
  - `retatrutide` (new key): from `RetatrutideDose`.
  - `diet`: attended patients whose `FollowUpRecord.diet_type` is set.
  - `fat_burning`: attended patients with fat-dissolving injections in their FollowUpRecord, or a completed `ContourSession` in the window.
  - `body_contouring` (new key): distinct patients with a completed `ContourSession` with `session_date` in `[d_from, d_to]`.
- **Tests:**
  - `test_api_keeps_legacy_keys`
  - `test_bmi_and_goals_only_for_attended_patients`
  - `test_registered_patient_without_visit_not_attended`
  - `test_diet_requires_attendance`
  - `test_period_this_month_calendar`
  - `test_secretary_allowed_patient_forbidden`
- Commit `clinic: dashboard stats count real attendance, keep legacy keys`.

### Task 3: `doctor/summary.html`

- **Period toggle:**
  - Calendar: اليوم / الأسبوع الحالي / الشهر الحالي / السنة الحالية / فترة مخصصة.
  - Rolling: آخر 7 أيام / آخر 30 يوماً / آخر سنة.
  - Default: الشهر الحالي.
- **Sections:**
  - "الحضور الفعلي": unique attended, actual visits, clinic, online, new, returning, walk-in, attendance rate, no-show rate.
  - "المواعيد": confirmed, pending booking requests, completed, in progress, no-show, cancelled, rescheduled.
  - "إداري": registered patients, labelled as not attendance.
  - "حسب أحدث تقييم طبي — للمرضى الذين حضروا": BMI + goals.
  - "العلاجات": Mounjaro, Ozempic, Retatrutide, diet, fat-dissolving, body contouring.
  - Payment cards: shown as "—" with the note «بعد ربط الفواتير بالزيارات».
- Verify the script parses and divs are balanced. Take a screenshot with synthetic data.
- Commit `doctor: summary page shows real attendance indicators`.

### Task 4: Verification

- Run `clinic.tests`, `clinic.tests_visits`, `clinic.tests_visit_stats`, `booking`, `reminders`, `bodycontour`, `ivtherapy`, `node --test` → all PASS.
- Run `check` and `makemigrations --check` → clean.
