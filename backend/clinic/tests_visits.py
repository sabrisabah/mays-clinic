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
