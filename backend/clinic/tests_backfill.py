"""Historical backfill of ClinicVisit (phase 5 of the attendance design)."""
import io
from datetime import date, timedelta

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone

from .models import Assessment, ClinicVisit, Invoice, Patient, User
from .visit_time import wallclock_now


def wall(days=0, hours=0):
    return (wallclock_now() + timedelta(days=days, hours=hours)).replace(minute=0, second=0, microsecond=0)


def make_patient(n):
    u = User.objects.create_user(f"bf{n}@t.local", "x", full_name=f"اسم سري {n}", role="patient", phone=f"0791000000{n}")
    return Patient.objects.create(user=u, file_number=f"BF-{n}")


def booking(patient, when, visit_type="clinic", key=None):
    from booking.models import BookingRequest
    return BookingRequest.objects.create(
        idempotency_key=key or f"bk-{BookingRequest.objects.count()}", full_name="x", age=30, phone="+9647700000001",
        governorate="بغداد", area="x", requested_date=date.today(), visit_type=visit_type,
        payment_status="verified" if visit_type == "online" else "not_required",
        patient=patient, status="confirmed", appointment_at=when)


def run(*args):
    out = io.StringIO()
    call_command("backfill_clinic_visits", *args, stdout=out)
    return out.getvalue()


class BackfillTests(TestCase):
    def setUp(self):
        self.p1, self.p2, self.p3 = make_patient(1), make_patient(2), make_patient(3)

    def test_dry_run_writes_nothing(self):
        Assessment.objects.create(patient=self.p1, visit_date=wall(days=3), appointment_booked=True)
        out = run()
        self.assertIn("DRY RUN", out)
        self.assertIn("future_confirmed: 1", out)
        self.assertFalse(ClinicVisit.objects.exists())

    def test_future_booked_appointment_becomes_confirmed(self):
        when = wall(days=3)
        Assessment.objects.create(patient=self.p1, visit_date=when, appointment_booked=True)
        run("--apply")
        v = ClinicVisit.objects.get()
        self.assertEqual((v.status, v.source, v.scheduled_at, v.patient_id), ("confirmed", "historical", when, self.p1.id))
        self.assertIsNone(v.checked_in_at)

    def test_future_booking_request_linked(self):
        when = wall(days=2)
        Assessment.objects.create(patient=self.p1, visit_date=when, appointment_booked=True)
        req = booking(self.p1, when, visit_type="online")
        run("--apply")
        v = ClinicVisit.objects.get()  # one row, not two
        self.assertEqual((v.booking_request_id, v.visit_type, v.status), (req.id, "online", "confirmed"))

    def test_past_booking_needs_review_not_no_show(self):
        booking(self.p1, wall(days=-10))
        run("--apply")
        v = ClinicVisit.objects.get()
        self.assertEqual(v.status, "needs_review")
        self.assertFalse(ClinicVisit.objects.filter(status__in=["no_show", *ClinicVisit.ATTENDED]).exists())

    def test_checked_in_flag_is_needs_review_not_attendance(self):
        Assessment.objects.create(patient=self.p1, visit_date=wall(days=-5), appointment_booked=True, checked_in=True)
        out = run("--apply")
        self.assertEqual(ClinicVisit.objects.get().status, "needs_review")
        self.assertIn("checked_in_flag: 1", out)

    def test_registration_default_ignored(self):
        Assessment.objects.create(patient=self.p1, visit_date=wall(days=-30), appointment_booked=False)
        out = run("--apply")
        self.assertFalse(ClinicVisit.objects.exists())
        self.assertIn("ignored_registration_dates: 1", out)

    def test_existing_visit_not_duplicated(self):
        when = wall(days=4)
        Assessment.objects.create(patient=self.p1, visit_date=when, appointment_booked=True)
        ClinicVisit.objects.create(patient=self.p1, status="confirmed", scheduled_at=when, source="manual")
        out = run("--apply")
        self.assertEqual(ClinicVisit.objects.count(), 1)
        self.assertIn("already_migrated: 1", out)

    def test_idempotent_second_run_creates_nothing(self):
        Assessment.objects.create(patient=self.p1, visit_date=wall(days=3), appointment_booked=True)
        booking(self.p2, wall(days=-3))
        Assessment.objects.create(patient=self.p3, visit_date=wall(days=-8), appointment_booked=True, checked_in=True)
        run("--apply")
        first = ClinicVisit.objects.count()
        out = run("--apply")
        self.assertEqual(ClinicVisit.objects.count(), first)
        self.assertIn("created: 0", out)

    def test_duplicate_future_bookings_reported(self):
        booking(self.p1, wall(days=3))
        booking(self.p1, wall(days=6))
        out = run("--apply")
        self.assertEqual(sorted(ClinicVisit.objects.values_list("status", flat=True)), ["confirmed", "needs_review"])
        self.assertIn("duplicates: 1", out)

    def test_rollback_keeps_rows_touched_since(self):
        from .visits import check_in
        sec = User.objects.create_user("sec@t.local", "x", full_name="Sec", role="secretary")
        Assessment.objects.create(patient=self.p1, visit_date=wall(hours=-1), appointment_booked=True)
        booking(self.p2, wall(days=-3))
        manual = ClinicVisit.objects.create(patient=self.p3, status="confirmed", scheduled_at=wall(days=1), source="manual")
        run("--apply")
        touched = check_in(self.p1, by=sec)  # staff checked in a backfilled appointment
        out = run("--rollback")
        remaining = set(ClinicVisit.objects.values_list("id", flat=True))
        self.assertEqual(remaining, {touched.id, manual.id})
        self.assertIn("kept_changed_since: 1", out)

    def test_link_invoices_rules(self):
        booking(self.p1, wall(days=-2))
        booking(self.p2, wall(days=-2))
        booking(self.p2, wall(days=-2, hours=3), key="second-same-day")   # p2 has two that day → ambiguous
        day = (wallclock_now() - timedelta(days=2)).date()
        made = []
        for p in (self.p1, self.p2):
            inv = Invoice.objects.create(invoice_number=Invoice.objects.count() + 1, patient=p)
            Invoice.objects.filter(id=inv.id).update(created_at=timezone.make_aware(
                timezone.datetime.combine(day, timezone.datetime.min.time())) + timedelta(hours=9))  # 12:00 Baghdad
            made.append(inv)
        cancelled = Invoice.objects.create(invoice_number=99, patient=self.p1, payment_status=Invoice.CANCELLED)
        Invoice.objects.filter(id=cancelled.id).update(created_at=Invoice.objects.get(id=made[0].id).created_at)
        out = run("--apply")
        self.assertIn("linkable_invoices: 1", out)
        self.assertFalse(Invoice.objects.filter(visit__isnull=False).exists())  # not without the flag
        run("--apply", "--link-invoices")
        made[0].refresh_from_db(); made[1].refresh_from_db(); cancelled.refresh_from_db()
        self.assertIsNotNone(made[0].visit_id)
        self.assertIsNone(made[1].visit_id)
        self.assertIsNone(cancelled.visit_id)

    def test_report_has_no_names(self):
        Assessment.objects.create(patient=self.p1, visit_date=wall(days=3), appointment_booked=True)
        out = run()
        self.assertIn("BF-1", out)
        self.assertNotIn("اسم سري", out)
        self.assertNotIn("0791000000", out)


class DeployHookTests(TestCase):
    def setUp(self):
        self.p = make_patient(1)
        Assessment.objects.create(patient=self.p, visit_date=wall(days=3), appointment_booked=True)

    def test_deploy_hook_is_dry_run_without_env(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("MAYS_BACKFILL_APPLY", None)
            out = run("--deploy-hook")
        self.assertIn("DRY RUN", out)
        self.assertNotIn("BF-1", out)  # counts only in deploy logs
        self.assertFalse(ClinicVisit.objects.exists())

    def test_deploy_hook_applies_when_env_set(self):
        import os
        from unittest.mock import patch
        with patch.dict(os.environ, {"MAYS_BACKFILL_APPLY": "1"}):
            out = run("--deploy-hook")
        self.assertIn("APPLY", out)
        self.assertEqual(ClinicVisit.objects.count(), 1)

    def test_deploy_hook_never_raises(self):
        from unittest.mock import patch
        with patch("clinic.management.commands.backfill_clinic_visits.plan_backfill", side_effect=RuntimeError("boom")):
            out = run("--deploy-hook")
        self.assertIn("backfill_clinic_visits: skipped", out)
