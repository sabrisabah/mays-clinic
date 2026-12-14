# Clinic Attendance — Phase 5 (Historical data backfill) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A management command `backfill_clinic_visits` that turns appointments recorded before `ClinicVisit` existed into visit rows.
- Clear evidence only: unprovable history becomes `needs_review`.
- Dry-run by default, with a report.
- Idempotent, and reversible with `--rollback`.

**Architecture:**
- Pure planning function `plan_backfill(now_wall)` → list of planned rows plus report counters.
- `apply_plan(plan)` writes inside one `transaction.atomic`.
- `rollback()` deletes only untouched `source=historical` rows.
- The command never edits `Assessment`, `BookingRequest` or invoices, except invoice links, and only with `--link-invoices`.

**Spec:** design §6 phase 5; requirements §13.

## Global Constraints

- **Production database:** SQLite on the Railway volume (`MAYS_DB_PATH`), not PostgreSQL. Every deploy already runs `backup_db` (a verified copy in `MAYS_DB_BACKUP_DIR`) before `migrate`. Before `--apply` on production: take a fresh `backup_db --label pre-backfill` and download a copy off the server.
- **Never infer attendance:**
  - `ProgressEntry`, invoices or registration alone never create attended rows.
  - `Assessment.checked_in=True` marks only *that one* `visit_date` as `needs_review` (reported as "checked-in flag").
  - Past appointments are never set to `no_show`.
- **Duplicate checks:**
  - A booking is already migrated if any `ClinicVisit` has `booking_request=req`.
  - An Assessment appointment is already migrated if a `ClinicVisit` exists for the same patient and `scheduled_at`.
- **Rollback scope:** deletes `source=historical` rows still in their backfilled status (`confirmed` or `needs_review`). Rows that staff have since checked in or resolved are kept and reported.
- **Privacy:** report lines show visit or booking ids and file numbers, never names or phones.

## Review Focus

1. Re-running `--apply` creates nothing new. → `test_idempotent_second_run_creates_nothing`
2. A patient with two future confirmed bookings produces one `confirmed` row and one `needs_review` row, reported as a duplicate. The unique constraint must not crash the run. → `test_duplicate_future_bookings_reported`
3. Rollback after a backfilled appointment was checked in keeps that row. → `test_rollback_keeps_rows_touched_since`
4. A registration-default `visit_date` (`appointment_booked=False`) creates nothing. → `test_registration_default_ignored`
5. An invoice is linked only with `--link-invoices`, only when the same patient has exactly one candidate visit that Baghdad day, and never to a cancelled invoice. → `test_link_invoices_rules`

### Task 1: Planner, apply, rollback, link + command

**Files:**
- `backend/clinic/visit_backfill.py`
- `backend/clinic/management/commands/backfill_clinic_visits.py`
- `backend/clinic/tests_backfill.py`

**Tests:**
- `test_dry_run_writes_nothing`
- `test_future_booked_appointment_becomes_confirmed`
- `test_future_booking_request_linked`
- `test_past_booking_needs_review_not_no_show`
- `test_checked_in_flag_is_needs_review_not_attendance`
- `test_registration_default_ignored`
- `test_existing_visit_not_duplicated`
- `test_idempotent_second_run_creates_nothing`
- `test_duplicate_future_bookings_reported`
- `test_rollback_keeps_rows_touched_since`
- `test_link_invoices_rules`
- `test_report_has_no_names`

### Task 2: Docs

Correct the design doc's backup and rollback section (SQLite + `backup_db`). Add `docs/superpowers/specs/2026-12-14-clinic-attendance-rollout.md`: deploy order, backup, dry-run review, apply, verify, rollback.

### Task 3: Verify

Run the full suite in parts, plus `check`, `makemigrations --check` and `migrate --plan`. Then dry-run the command against a copy of the local dev DB, if one exists, to see a realistic report.
