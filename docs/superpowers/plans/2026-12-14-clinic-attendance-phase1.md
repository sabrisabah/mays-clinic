# Clinic Attendance — Phase 1 (Foundation) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `ClinicVisit` as an independent per-visit record. All existing appointment and booking writes go through one service, which keeps `Assessment` mirrored, plus a staff visits API. There are no visible UI changes in this phase.

**Architecture:** New model in `clinic`, written to only through `clinic/visits.py`. All service functions run inside `transaction.atomic` and lock the patient's visit rows with `select_for_update`. Existing views (`AppointmentView`, follow-up interval, `StaffBookingActionView._book/do_cancel`) call the service instead of writing `Assessment` directly. The service keeps writing `Assessment`, so reminders, conflict checks and old screens keep working.

**Tech Stack:** Django 5.2 + DRF, SQLite (tests/dev) and PostgreSQL (prod).

**Spec:** `docs/superpowers/specs/2026-12-14-clinic-attendance-design.md` (+ requirements file beside it).

## Global Constraints

- Branch `feature/clinic-attendance-management`. Never push to `main` (Procfile auto-migrates prod).
- Migrations are additive only: `clinic/0041_*`, `booking/0003_*`. Earlier migrations are never edited.
- `TIME_ZONE` stays `"UTC"`.
- `scheduled_at` uses the wall-clock convention of `booking.services.clinic_datetime` (Baghdad clock stored as UTC). Event timestamps use real `timezone.now()`.
- Unchanged:
  - Public booking API, `tracking_code`, payment verification, conflict check.
  - `reminders/`.
  - All invoice code.
- Existing response keys of `AppointmentView` keep their names. Only `visit_id` is added.
- Permissions are checked server-side:
  - Secretary and doctor: schedule, check_in, no_show, cancel, walk_in.
  - Doctor only: start, complete, correct.
- Status strings: `confirmed checked_in in_progress completed no_show cancelled rescheduled needs_review`.
- Source strings: `website manual walk_in historical`.
- Visit type strings: `clinic online unknown`.

## Review Focus

1. **Late-night check-in:** a check-in at 23:30 Baghdad (20:30Z) must count on that Baghdad day, not the next. Appointments at 00:30 wall-clock stay on their own date. → Task 2 test `test_event_day_bounds_late_night`.
2. **Appointments booked before deploy** (only `Assessment.appointment_booked=True`, no `ClinicVisit`): "المريض وصل" must still work, via the bridge. → Task 3 `test_check_in_bridges_legacy_assessment_appointment`.
3. **Rebooking a patient whose previous confirmed visit is already past and unresolved** must turn it into `needs_review`, not `rescheduled`. → Task 3 `test_schedule_over_past_unresolved_marks_needs_review`.
4. **Cancelling an online booking whose patient already checked in** must be refused, leaving the booking and the visit intact. → Task 4 `test_booking_cancel_refused_after_check_in`.
5. **Manual reschedule from the patient file of a booking-originated visit,** then cancel of that booking: the booking cancel must not cancel the new manual visit or un-book `Assessment`. → Task 4 `test_booking_cancel_after_manual_reschedule_leaves_new_visit`.

---

### Task 1: `ClinicVisit` model, constraints, settings fields

**Files:**
- Modify: `backend/clinic/models.py` (append `ClinicVisit` after `TreatmentRecord`)
- Modify: `backend/booking/models.py` (`BookingSettings`)
- Create: `backend/clinic/migrations/0041_clinicvisit.py`, `backend/booking/migrations/0003_noshow_settings.py` (via makemigrations)
- Test: `backend/clinic/tests_visits.py` (new file; Django discovers `tests*.py`)

**Interfaces:**
- Produces:
  - `ClinicVisit` with constants `CONFIRMED, CHECKED_IN, IN_PROGRESS, COMPLETED, NO_SHOW, CANCELLED, RESCHEDULED, NEEDS_REVIEW`, `ATTENDED = (CHECKED_IN, IN_PROGRESS, COMPLETED)`, `OPEN_ATTENDANCE = (CHECKED_IN, IN_PROGRESS)`, `SOURCE_*`, `TYPE_*`.
  - Fields as in design §3 plus `status_note`. FK `related_name`s: `patient → "visits"`, `booking_request → "visits"`, `previous_visit → "next_visits"`, user FKs `"+"`.
  - Constraints `visit_one_confirmed_per_patient`, `visit_one_open_attendance_per_patient`, `visit_one_live_per_booking`. Indexes `(status, scheduled_at)`, `(status, checked_in_at)`, `(patient, scheduled_at)`.
  - `BookingSettings.no_show_grace_minutes` (PositiveSmallInteger, default 30) and `auto_no_show_enabled` (Boolean, default False).

- [ ] **Step 1: Write failing tests** in `clinic/tests_visits.py`, class `VisitConstraintTests`:
  - `test_second_confirmed_visit_for_same_patient_rejected`: create two `confirmed` → `IntegrityError` (wrap in `transaction.atomic()`).
  - `test_second_open_attendance_rejected`: `checked_in` + `in_progress` for the same patient → `IntegrityError`.
  - `test_patient_can_have_many_completed_visits`: 3 × `completed` → count 3.
  - `test_booking_request_one_live_visit_but_rescheduled_history_allowed`: visit A (`rescheduled`, req) + visit B (`confirmed`, req) OK; visit C (`completed`, req) → `IntegrityError`.
- [ ] **Step 2: Run** `python manage.py test clinic.tests_visits` → FAIL (import error).
- [ ] **Step 3: Implement** the model and settings fields. Then run `python manage.py makemigrations clinic booking` and check that `0041` depends on `('booking', '0002_private_storage_callable')`.
- [ ] **Step 4: Run** the tests → PASS. Then `makemigrations --check --dry-run` → "No changes detected".
- [ ] **Step 5: Commit** `clinic: add ClinicVisit model with duplicate-visit constraints`.

### Task 2: Baghdad day/period helpers

**Files:** Create `backend/clinic/visit_time.py`; Test `backend/clinic/tests_visits.py` (`VisitTimeTests`).

**Interfaces:**
- Produces:
  - `period_dates(period: str, today: date | None = None) -> tuple[date, date]`, where `period ∈ {"today","week","month","year"}`. The range is inclusive. The week starts **Saturday**. `today` defaults to `booking.services.baghdad_today()`.
  - `scheduled_bounds(d_from: date, d_to: date) -> tuple[datetime, datetime]`: `[d_from 00:00 UTC, d_to+1 00:00 UTC)`, for the wall-clock `scheduled_at`.
  - `event_bounds(d_from: date, d_to: date) -> tuple[datetime, datetime]`: `[d_from 00:00 Baghdad, d_to+1 00:00 Baghdad)`, as aware datetimes, for real timestamps.
  - `event_day(dt: datetime) -> date`: the Baghdad date of a real timestamp.

- [ ] **Step 1: Failing tests**
  - `test_month_period_is_calendar_month`: `period_dates("month", date(2026,12,14)) == (date(2026,12,1), date(2026,12,31))`.
  - `test_week_starts_saturday`: Mon 2026-12-14 → `(date(2026,12,12), date(2026,12,18))`.
  - `test_event_day_bounds_late_night`: `event_day(datetime(2026,11,30,20,30,tzinfo=UTC)) == date(2026,11,30)`. Also `datetime(2026,11,30,21,30,UTC)` is ≥ `event_bounds(date(2026,12,1), date(2026,12,31))[0]`.
  - `test_scheduled_bounds_use_wall_clock`: wall-clock `2026-12-01 00:30Z` is inside `scheduled_bounds(date(2026,12,1), date(2026,12,1))`.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement with `zoneinfo`.
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Commit** `clinic: Baghdad day/period helpers for visits`.

### Task 3: Visit service `clinic/visits.py`

**Files:** Create `backend/clinic/visits.py`; Test `backend/clinic/tests_visits.py` (`VisitServiceTests`).

**Interfaces:**
- Consumes: Task 1 model, Task 2 helpers, `clinic.utils.log_action`.
- Produces (every function is `transaction.atomic`, raises DRF `ValidationError` / `PermissionDenied` with Arabic messages, and writes `log_action(by, "visit_<verb>", detail=...)`):
  - `schedule_visit(patient, scheduled_at, *, by, source="manual", visit_type="clinic", booking_request=None) -> ClinicVisit`
  - `check_in(patient, *, by, visit_id=None) -> ClinicVisit`: idempotent; uses the bridge when no visit exists.
  - `register_walk_in(patient, *, by, visit_type="clinic") -> ClinicVisit`
  - `mark_no_show(visit, *, by) -> ClinicVisit`: only after `scheduled_at + grace`. "Now" is compared as wall-clock: `clinic_datetime(baghdad_today(), localtime-baghdad time)`.
  - `cancel_visit(visit, *, by, reason="") -> ClinicVisit`: refused for `ATTENDED`.
  - `start_visit(visit, *, by)` / `complete_visit(visit, *, by)`: doctor only.
  - `correct_status(visit, new_status, *, by, reason) -> ClinicVisit`:
    - Doctor: any status → any status.
    - Secretary: only `no_show → checked_in`.
    - `reason` is required and is stored in `status_note`.
  - `sync_assessment(patient)`: private helper. It mirrors the patient's single `confirmed` visit into `Assessment` (`visit_date`, `appointment_booked=True`, `checked_in=False`). When there is none, it sets `appointment_booked=False` only if `Assessment.visit_date` equals the visit just closed (today's `do_cancel` rule). Check-in sets `checked_in=True`.

- [ ] **Step 1: Failing tests** (create users and patients like `MounjaroDoseEditTests.setUp`):
  - `test_schedule_creates_confirmed_visit_and_mirrors_assessment`
  - `test_reschedule_future_visit_keeps_history`: old → `rescheduled`; new `previous_visit == old`; 2 rows.
  - `test_schedule_over_past_unresolved_marks_needs_review`
  - `test_schedule_after_completed_visit_does_not_touch_it` (requirement #10)
  - `test_check_in_sets_timestamps_and_assessment` (requirement #4: no invoice needed)
  - `test_repeated_check_in_is_idempotent` (requirement #11): the same id, `checked_in_at` unchanged, 1 attended row.
  - `test_check_in_bridges_legacy_assessment_appointment`
  - `test_check_in_without_any_appointment_refused`
  - `test_walk_in_creates_checked_in_visit` (requirement #8) and `test_walk_in_refused_when_already_open`
  - `test_no_show_refused_before_grace`, `test_no_show_after_grace`, `test_late_arrival_correction_requires_reason`
  - `test_cancel_refused_after_attendance`
  - `test_start_and_complete_doctor_only` (requirement #17)
  - `test_multiple_visits_same_month_counted_separately` (requirement #9): 3 completed → 3 rows, 1 distinct patient.
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement. Lock with `ClinicVisit.objects.select_for_update().filter(patient=patient)` and `Assessment.objects.select_for_update().get_or_create(patient=patient)`. On an `IntegrityError` from a concurrent check-in, re-read and return the existing open visit (requirement #12).
- [ ] **Step 4:** Run → PASS.
- [ ] **Step 5: Commit** `clinic: visit service (schedule, check-in, walk-in, no-show, cancel, start/complete, correct)`.

### Task 4: Route existing writers through the service

**Files:** Modify:
- `backend/clinic/views.py` (`AppointmentView.put/post`, the follow-up interval block ~L1093)
- `backend/booking/views.py` (`_book`, `do_cancel`)

Test: `backend/clinic/tests_visits.py` (`VisitIntegrationTests`), plus the existing `booking/tests.py` unchanged.

**Interfaces:**
- Consumes: `schedule_visit`, `check_in`, `cancel_visit`.
- `AppointmentView.put` keeps its existing `make_aware(datetime.combine(...))` value, passed as `scheduled_at`. The response adds `"visit_id"`.
- `AppointmentView.post` accepts an optional `visit_id`. The response adds `"visit_id"`.
- `_book`:
  - Keeps the conflict and payment checks as they are.
  - Replaces the Assessment write with `schedule_visit(..., source="website", visit_type=req.visit_type, booking_request=req)`.
  - Still sets `req.appointment = assessment`.
- `do_cancel`:
  - Before changing anything, if a visit linked to `req` is in `ATTENDED` → `ValidationError`.
  - Otherwise it calls `cancel_visit` on the live linked visit, if any. Assessment un-booking happens through the service rule.

- [ ] **Step 1: Failing tests**
  - `test_patient_registration_creates_no_visit` (requirement #1)
  - `test_booking_confirm_creates_confirmed_visit_not_attendance` (requirement #2)
  - `test_online_booking_paid_but_not_attended_has_no_attendance` (requirements #5, #15)
  - `test_booking_reschedule_keeps_old_visit_as_rescheduled` (requirement #7)
  - `test_booking_cancel_cancels_linked_visit` (requirement #6)
  - `test_booking_cancel_refused_after_check_in`
  - `test_booking_cancel_after_manual_reschedule_leaves_new_visit`
  - `test_followup_interval_schedules_visit`
  - `test_appointment_put_post_keep_old_response_keys`
- [ ] **Step 2:** Run → FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `python manage.py test clinic booking reminders` → all PASS (requirement #18: existing booking/reminder tests stay green).
- [ ] **Step 5: Commit** `clinic/booking: route appointment writes through the visit service`.

### Task 5: Staff visits API

**Files:** Modify:
- `backend/clinic/serializers.py` (`ClinicVisitSerializer`)
- `backend/clinic/views.py` (`VisitListView`, `VisitOverdueView`, `VisitWalkInView`, `VisitActionView`)
- `backend/clinic/urls.py`

Test: `tests_visits.py` (`VisitApiTests`).

**Interfaces:**
- `GET /api/visits`:
  - Params: `period` | `date_from`+`date_to`, `status`, `visit_type`, `q`.
  - Returns `{"results": [...], "summary": {"total","confirmed","attended","no_show","cancelled","waiting","in_progress","completed"}}`.
  - Scheduled visits are filtered by `scheduled_bounds`. Walk-ins (`scheduled_at` null) are filtered by `event_bounds` on `checked_in_at`.
- `GET /api/visits/overdue`: `confirmed` with `scheduled_at + grace < wall-clock now`, plus `needs_review` where source ≠ historical.
- `POST /api/visits/walk-in` `{patient_id, visit_type}` → 201.
- `POST /api/visits/<id>/action` `{action, reason?, scheduled_date?, scheduled_time?}`, where `action ∈ check_in|no_show|cancel|start|complete|reschedule|correct` (`correct` also takes `status`).
- Serializer fields:
  - All model fields.
  - `patient_name`, `patient_file_number`, `patient_phone`.
  - `scheduled_date` / `scheduled_time` (wall-clock strings via `clinic_wallclock`).
  - `booking_tracking_code`.
- Permissions: `[IsAuthenticated, IsClinicStaff]`; role rules live in the service.

- [ ] **Step 1: Failing tests:**
  - `test_list_today_summary_counts`
  - `test_list_search_by_phone_and_file_number`
  - `test_action_endpoint_check_in_then_doctor_completes`
  - `test_secretary_cannot_complete_via_api` (403)
  - `test_patient_role_gets_403`
  - `test_overdue_lists_past_unresolved_only`
  - `test_walk_in_endpoint`
- [ ] **Step 2–4:** Run → FAIL, implement, then run → PASS.
- [ ] **Step 5: Commit** `clinic: staff visits API (list, overdue, walk-in, actions)`.

### Task 6: Optional auto no-show command + full verification

**Files:** Create `backend/clinic/management/commands/mark_no_shows.py`; Test `tests_visits.py`.

- [ ] **Step 1:** Write failing tests `test_mark_no_shows_does_nothing_when_disabled` and `test_mark_no_shows_marks_overdue_when_enabled` (use `call_command`).
- [ ] **Step 2–4:** Implement the command: it exits early unless `BookingSettings.load().auto_no_show_enabled`. Then run → PASS.
- [ ] **Step 5:** Run `check`, `makemigrations --check --dry-run`, `migrate --plan`, and `test clinic booking reminders` → all clean. Then commit `clinic: opt-in mark_no_shows command (disabled by default)`.
