"""Tests for ClinicVisit — the per-visit attendance record (design:
docs/superpowers/specs/2026-12-14-clinic-attendance-design.md)."""
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone

from .models import ClinicVisit, Patient, User


def make_patient(n=1, phone=None):
    u = User.objects.create_user(f"p{n}@test.local", "x", full_name=f"Pat {n}", role="patient", phone=phone or f"0770000000{n}")
    return Patient.objects.create(user=u, file_number=f"T-{n}")


class VisitConstraintTests(TestCase):
    def setUp(self):
        self.patient = make_patient()

    def _visit(self, status, **kw):
        return ClinicVisit.objects.create(patient=self.patient, status=status, **kw)

    def test_second_confirmed_visit_for_same_patient_rejected(self):
        self._visit(ClinicVisit.CONFIRMED, scheduled_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._visit(ClinicVisit.CONFIRMED, scheduled_at=timezone.now() + timedelta(days=1))

    def test_second_open_attendance_rejected(self):
        self._visit(ClinicVisit.CHECKED_IN, checked_in_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._visit(ClinicVisit.IN_PROGRESS, checked_in_at=timezone.now())

    def test_patient_can_have_many_completed_visits(self):
        for _ in range(3):
            self._visit(ClinicVisit.COMPLETED, checked_in_at=timezone.now())
        self.assertEqual(ClinicVisit.objects.filter(patient=self.patient).count(), 3)

    def test_booking_request_one_live_visit_but_rescheduled_history_allowed(self):
        from booking.models import BookingRequest
        req = BookingRequest.objects.create(
            idempotency_key="k1", full_name="x", age=30, phone="+9647700000001", governorate="بغداد",
            area="x", requested_date=date.today(), visit_type="clinic", payment_status="not_required",
            patient=self.patient,
        )
        self._visit(ClinicVisit.RESCHEDULED, booking_request=req)
        self._visit(ClinicVisit.CONFIRMED, booking_request=req, scheduled_at=timezone.now())
        with self.assertRaises(IntegrityError), transaction.atomic():
            other = make_patient(2)
            ClinicVisit.objects.create(patient=other, status=ClinicVisit.COMPLETED, booking_request=req)


class VisitTimeTests(TestCase):
    def test_month_period_is_calendar_month(self):
        from .visit_time import period_dates
        self.assertEqual(period_dates("month", date(2026, 12, 14)), (date(2026, 12, 1), date(2026, 12, 31)))

    def test_week_starts_saturday(self):
        from .visit_time import period_dates
        self.assertEqual(period_dates("week", date(2026, 12, 14)), (date(2026, 12, 12), date(2026, 12, 18)))

    def test_year_and_today(self):
        from .visit_time import period_dates
        self.assertEqual(period_dates("year", date(2026, 12, 14)), (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(period_dates("today", date(2026, 12, 14)), (date(2026, 12, 14), date(2026, 12, 14)))

    def test_event_day_bounds_late_night(self):
        from .visit_time import event_bounds, event_day
        # 23:30 Baghdad on Nov 30 is 20:30Z — still Nov 30 for the clinic.
        self.assertEqual(event_day(datetime(2026, 11, 30, 20, 30, tzinfo=dt_timezone.utc)), date(2026, 11, 30))
        start, end = event_bounds(date(2026, 12, 1), date(2026, 12, 31))
        # 00:30 Baghdad on Dec 1 (= 21:30Z Nov 30) belongs to December.
        self.assertGreaterEqual(datetime(2026, 11, 30, 21, 30, tzinfo=dt_timezone.utc), start)
        self.assertLess(datetime(2026, 11, 30, 20, 30, tzinfo=dt_timezone.utc), start)
        self.assertEqual(end, datetime(2026, 12, 31, 21, 0, tzinfo=dt_timezone.utc))

    def test_scheduled_bounds_use_wall_clock(self):
        from .visit_time import scheduled_bounds
        start, end = scheduled_bounds(date(2026, 12, 1), date(2026, 12, 1))
        wall = datetime(2026, 12, 1, 0, 30, tzinfo=dt_timezone.utc)
        self.assertTrue(start <= wall < end)
        self.assertFalse(start <= datetime(2026, 11, 30, 23, 30, tzinfo=dt_timezone.utc) < end)


def wall(days=0, hours=0, minutes=0):
    """A scheduled_at value in the wall-clock convention, relative to now."""
    from .visit_time import wallclock_now
    return (wallclock_now() + timedelta(days=days, hours=hours, minutes=minutes)).replace(second=0, microsecond=0)


class VisitServiceTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        self.patient = make_patient()

    def _assessment(self):
        from .models import Assessment
        return Assessment.objects.get(patient=self.patient)

    def test_schedule_creates_confirmed_visit_and_mirrors_assessment(self):
        from .visits import schedule_visit
        when = wall(days=2)
        v = schedule_visit(self.patient, when, by=self.secretary)
        self.assertEqual((v.status, v.scheduled_at, v.source, v.visit_type), ("confirmed", when, "manual", "clinic"))
        a = self._assessment()
        self.assertEqual((a.visit_date, a.appointment_booked, a.checked_in), (when, True, False))
        self.assertIsNone(v.checked_in_at)

    def test_reschedule_future_visit_keeps_history(self):
        from .visits import schedule_visit
        old = schedule_visit(self.patient, wall(days=2), by=self.secretary)
        new = schedule_visit(self.patient, wall(days=5), by=self.secretary)
        old.refresh_from_db()
        self.assertEqual(old.status, "rescheduled")
        self.assertEqual(new.previous_visit_id, old.id)
        self.assertEqual(ClinicVisit.objects.filter(patient=self.patient).count(), 2)

    def test_schedule_over_past_unresolved_marks_needs_review(self):
        from .visits import schedule_visit
        old = ClinicVisit.objects.create(patient=self.patient, status="confirmed", scheduled_at=wall(days=-1))
        schedule_visit(self.patient, wall(days=3), by=self.secretary)
        old.refresh_from_db()
        self.assertEqual(old.status, "needs_review")

    def test_schedule_after_completed_visit_does_not_touch_it(self):
        from .visits import schedule_visit
        done = ClinicVisit.objects.create(patient=self.patient, status="completed", checked_in_at=timezone.now())
        schedule_visit(self.patient, wall(days=7), by=self.secretary)
        done.refresh_from_db()
        self.assertEqual(done.status, "completed")
        self.assertEqual(ClinicVisit.objects.filter(patient=self.patient, status="confirmed").count(), 1)

    def test_check_in_sets_timestamps_and_assessment(self):
        from .visits import check_in, schedule_visit
        v = schedule_visit(self.patient, wall(minutes=-5), by=self.secretary)
        v2 = check_in(self.patient, by=self.secretary)
        self.assertEqual(v2.id, v.id)
        self.assertEqual(v2.status, "checked_in")
        self.assertIsNotNone(v2.checked_in_at)
        self.assertEqual(v2.visit_at, v2.checked_in_at)
        self.assertEqual(v2.checked_in_by, self.secretary)
        self.assertTrue(self._assessment().checked_in)
        self.assertFalse(self.patient.invoices.exists())  # attendance needs no invoice

    def test_repeated_check_in_is_idempotent(self):
        from .visits import check_in, schedule_visit
        schedule_visit(self.patient, wall(), by=self.secretary)
        first = check_in(self.patient, by=self.secretary)
        second = check_in(self.patient, by=self.doctor)
        third = check_in(self.patient, by=self.secretary, visit_id=first.id)
        self.assertEqual({first.id, second.id, third.id}, {first.id})
        self.assertEqual(second.checked_in_at, first.checked_in_at)
        self.assertEqual(ClinicVisit.objects.filter(patient=self.patient, status__in=ClinicVisit.ATTENDED).count(), 1)

    def test_check_in_bridges_legacy_assessment_appointment(self):
        from .models import Assessment
        from .visits import check_in
        when = wall(minutes=-10)
        Assessment.objects.create(patient=self.patient, visit_date=when, appointment_booked=True)
        v = check_in(self.patient, by=self.secretary)
        self.assertEqual((v.status, v.scheduled_at, v.source), ("checked_in", when, "manual"))
        self.assertTrue(self._assessment().checked_in)

    def test_check_in_without_any_appointment_refused(self):
        from rest_framework.exceptions import ValidationError
        from .models import Assessment
        from .visits import check_in
        Assessment.objects.create(patient=self.patient)  # registration default, not a booking
        with self.assertRaises(ValidationError):
            check_in(self.patient, by=self.secretary)
        self.assertFalse(ClinicVisit.objects.exists())

    def test_walk_in_creates_checked_in_visit(self):
        from .visits import register_walk_in
        v = register_walk_in(self.patient, by=self.secretary)
        self.assertEqual((v.status, v.source, v.scheduled_at), ("checked_in", "walk_in", None))
        self.assertIsNotNone(v.checked_in_at)

    def test_walk_in_refused_when_already_open(self):
        from rest_framework.exceptions import ValidationError
        from .visits import register_walk_in
        register_walk_in(self.patient, by=self.secretary)
        with self.assertRaises(ValidationError):
            register_walk_in(self.patient, by=self.secretary)

    def test_no_show_refused_before_grace(self):
        from rest_framework.exceptions import ValidationError
        from .visits import mark_no_show, schedule_visit
        v = schedule_visit(self.patient, wall(minutes=-10), by=self.secretary)  # grace is 30 min
        with self.assertRaises(ValidationError):
            mark_no_show(v, by=self.secretary)

    def test_no_show_after_grace(self):
        from .visits import mark_no_show, schedule_visit
        v = schedule_visit(self.patient, wall(hours=-2), by=self.secretary)
        v = mark_no_show(v, by=self.secretary)
        self.assertEqual(v.status, "no_show")
        self.assertIsNotNone(v.no_show_at)
        self.assertFalse(self._assessment().appointment_booked)  # resolves the "hasn't arrived" alert

    def test_late_arrival_correction_requires_reason(self):
        from rest_framework.exceptions import ValidationError
        from .visits import correct_status, mark_no_show, schedule_visit
        v = mark_no_show(schedule_visit(self.patient, wall(hours=-2), by=self.secretary), by=self.secretary)
        with self.assertRaises(ValidationError):
            correct_status(v, "checked_in", by=self.secretary, reason="  ")
        v = correct_status(v, "checked_in", by=self.secretary, reason="وصل متأخراً ساعة")
        self.assertEqual((v.status, v.status_note), ("checked_in", "وصل متأخراً ساعة"))
        self.assertIsNotNone(v.checked_in_at)
        from .models import AuditLogEntry
        self.assertTrue(AuditLogEntry.objects.filter(action="visit_status_corrected").exists())

    def test_secretary_correction_limited_to_late_arrival(self):
        from rest_framework.exceptions import PermissionDenied
        from .visits import correct_status
        v = ClinicVisit.objects.create(patient=self.patient, status="completed", checked_in_at=timezone.now())
        with self.assertRaises(PermissionDenied):
            correct_status(v, "no_show", by=self.secretary, reason="خطأ")
        v = correct_status(v, "no_show", by=self.doctor, reason="سُجّل بالخطأ")
        self.assertEqual(v.status, "no_show")

    def test_cancel_refused_after_attendance(self):
        from rest_framework.exceptions import ValidationError
        from .visits import cancel_visit, check_in, schedule_visit
        schedule_visit(self.patient, wall(), by=self.secretary)
        v = check_in(self.patient, by=self.secretary)
        with self.assertRaises(ValidationError):
            cancel_visit(v, by=self.secretary, reason="x")
        v.refresh_from_db()
        self.assertEqual(v.status, "checked_in")

    def test_cancel_confirmed_visit_unbooks_assessment(self):
        from .visits import cancel_visit, schedule_visit
        v = cancel_visit(schedule_visit(self.patient, wall(days=1), by=self.secretary), by=self.secretary, reason="اعتذار")
        self.assertEqual((v.status, v.cancellation_reason, v.cancelled_by), ("cancelled", "اعتذار", self.secretary))
        self.assertFalse(self._assessment().appointment_booked)

    def test_start_and_complete_doctor_only(self):
        from rest_framework.exceptions import PermissionDenied
        from .visits import complete_visit, register_walk_in, start_visit
        v = register_walk_in(self.patient, by=self.secretary)
        with self.assertRaises(PermissionDenied):
            start_visit(v, by=self.secretary)
        with self.assertRaises(PermissionDenied):
            complete_visit(v, by=self.secretary)
        v = start_visit(v, by=self.doctor)
        self.assertEqual(v.status, "in_progress")
        v = complete_visit(v, by=self.doctor)
        self.assertEqual(v.status, "completed")
        self.assertIsNotNone(v.completed_at)

    def test_multiple_visits_same_month_counted_separately(self):
        from .visits import complete_visit, register_walk_in
        for _ in range(3):
            complete_visit(register_walk_in(self.patient, by=self.secretary), by=self.doctor)
        attended = ClinicVisit.objects.filter(status__in=ClinicVisit.ATTENDED)
        self.assertEqual(attended.count(), 3)
        self.assertEqual(attended.values("patient_id").distinct().count(), 1)

    def test_patient_role_cannot_use_service(self):
        from rest_framework.exceptions import PermissionDenied
        from .visits import register_walk_in
        with self.assertRaises(PermissionDenied):
            register_walk_in(self.patient, by=self.patient.user)
