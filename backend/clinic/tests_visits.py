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
