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

    def test_booking_request_one_confirmed_and_one_attendance_history_allowed(self):
        from booking.models import BookingRequest
        req = BookingRequest.objects.create(
            idempotency_key="k1", full_name="x", age=30, phone="+9647700000001", governorate="بغداد",
            area="x", requested_date=date.today(), visit_type="clinic", payment_status="not_required",
            patient=self.patient,
        )
        self._visit(ClinicVisit.RESCHEDULED, booking_request=req)
        self._visit(ClinicVisit.NO_SHOW, booking_request=req)
        self._visit(ClinicVisit.CONFIRMED, booking_request=req, scheduled_at=timezone.now())
        other = make_patient(2)
        with self.assertRaises(IntegrityError), transaction.atomic():
            ClinicVisit.objects.create(patient=other, status=ClinicVisit.CONFIRMED, booking_request=req)
        ClinicVisit.objects.create(patient=other, status=ClinicVisit.COMPLETED, booking_request=req)
        with self.assertRaises(IntegrityError), transaction.atomic():
            self._visit(ClinicVisit.CHECKED_IN, booking_request=req)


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


class VisitIntegrationTests(TestCase):
    """Existing endpoints now write through the visit service."""

    def setUp(self):
        from rest_framework.test import APIClient
        from .models import Assessment
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        self.patient = make_patient()
        Assessment.objects.create(patient=self.patient)
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)

    # --- booking helpers ---
    def _booking(self, visit_type="clinic"):
        from booking.models import BookingRequest
        return BookingRequest.objects.create(
            idempotency_key=f"k-{BookingRequest.objects.count()}", full_name="Pat 1", age=30,
            phone="+9647700000001", governorate="بغداد", area="x", requested_date=date.today(),
            visit_type=visit_type, payment_status="verified" if visit_type == "online" else "not_required",
            patient=self.patient,
        )

    def _act(self, req, **body):
        return self.client.post(f"/api/booking/staff/requests/{req.id}/action", body, format="json")

    def _day(self, days):
        from booking.services import baghdad_today
        return (baghdad_today() + timedelta(days=days)).isoformat()

    def test_patient_registration_creates_no_visit(self):
        r = self.client.post("/api/auth/register", {
            "national_id": "123456", "name_first": "سارة", "name_father": "أحمد", "age": 30, "gender": "أنثى",
            "phone": "07709990000", "visit_date": date.today().isoformat(), "password": "1234",
        }, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertFalse(ClinicVisit.objects.exists())

    def test_booking_confirm_creates_confirmed_visit_not_attendance(self):
        req = self._booking()
        r = self._act(req, action="confirm", date=self._day(2), time="10:00")
        self.assertEqual(r.status_code, 200, r.content)
        v = ClinicVisit.objects.get(booking_request=req)
        self.assertEqual((v.status, v.source, v.visit_type), ("confirmed", "website", "clinic"))
        self.assertEqual(v.scheduled_at.strftime("%H:%M"), "10:00")
        self.assertFalse(ClinicVisit.objects.filter(status__in=ClinicVisit.ATTENDED).exists())

    def test_online_booking_paid_but_not_attended_has_no_attendance(self):
        req = self._booking("online")
        self.assertEqual(self._act(req, action="confirm", date=self._day(1), time="18:00").status_code, 200)
        v = ClinicVisit.objects.get(booking_request=req)
        self.assertEqual((v.status, v.visit_type), ("confirmed", "online"))
        self.assertIsNone(v.checked_in_at)

    def test_booking_reschedule_keeps_old_visit_as_rescheduled(self):
        req = self._booking()
        self._act(req, action="confirm", date=self._day(2), time="10:00")
        r = self._act(req, action="reschedule", date=self._day(3), time="12:00")
        self.assertEqual(r.status_code, 200, r.content)
        visits = list(ClinicVisit.objects.filter(booking_request=req).order_by("id"))
        self.assertEqual([v.status for v in visits], ["rescheduled", "confirmed"])
        self.assertEqual(visits[1].previous_visit_id, visits[0].id)
        self.assertEqual(ClinicVisit.objects.filter(status__in=ClinicVisit.ATTENDED).count(), 0)

    def test_booking_cancel_cancels_linked_visit(self):
        req = self._booking()
        self._act(req, action="confirm", date=self._day(2), time="10:00")
        self.assertEqual(self._act(req, action="cancel", reason="اعتذار").status_code, 200)
        v = ClinicVisit.objects.get(booking_request=req)
        self.assertEqual((v.status, v.cancellation_reason), ("cancelled", "اعتذار"))
        self.assertFalse(self.patient.assessment.__class__.objects.get(patient=self.patient).appointment_booked)

    def test_booking_cancel_refused_after_check_in(self):
        req = self._booking()
        self._act(req, action="confirm", date=self._day(0), time="00:00")
        self.client.post(f"/api/patients/{self.patient.id}/appointment", {}, format="json")
        r = self._act(req, action="cancel", reason="x")
        self.assertEqual(r.status_code, 400)
        req.refresh_from_db()
        self.assertEqual(req.status, "confirmed")
        self.assertEqual(ClinicVisit.objects.get(booking_request=req).status, "checked_in")

    def test_booking_cancel_after_manual_reschedule_leaves_new_visit(self):
        from .models import Assessment
        req = self._booking()
        self._act(req, action="confirm", date=self._day(2), time="10:00")
        r = self.client.put(f"/api/patients/{self.patient.id}/appointment",
                            {"visit_date": self._day(4), "visit_time": "11:00"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self._act(req, action="cancel").status_code, 200)
        manual = ClinicVisit.objects.get(id=r.json()["visit_id"])
        self.assertEqual(manual.status, "confirmed")
        self.assertTrue(Assessment.objects.get(patient=self.patient).appointment_booked)

    def test_followup_interval_schedules_visit(self):
        self.client.force_authenticate(self.doctor)
        r = self.client.put(f"/api/patients/{self.patient.id}/followup",
                            {"followup_interval_value": 2, "followup_interval_unit": "أسبوع"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        v = ClinicVisit.objects.get(patient=self.patient, status="confirmed")
        from .visit_time import wallclock_now
        self.assertAlmostEqual((v.scheduled_at - wallclock_now()).total_seconds(), 14 * 86400, delta=120)

    def test_appointment_put_post_keep_old_response_keys(self):
        r = self.client.put(f"/api/patients/{self.patient.id}/appointment",
                            {"visit_date": self._day(0), "visit_time": "00:00"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue({"visit_date", "checked_in", "appointment_booked", "visit_id"} <= set(r.json()))
        r = self.client.post(f"/api/patients/{self.patient.id}/appointment", {}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue({"visit_date", "checked_in", "visit_id"} <= set(r.json()))
        self.assertTrue(r.json()["checked_in"])
        self.assertEqual(ClinicVisit.objects.get(id=r.json()["visit_id"]).status, "checked_in")


class VisitApiTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        self.p1 = make_patient(1, phone="07701111111")
        self.p2 = make_patient(2, phone="07702222222")
        self.p3 = make_patient(3, phone="07703333333")
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)

    def _action(self, visit, user=None, **body):
        if user:
            self.client.force_authenticate(user)
        return self.client.post(f"/api/visits/{visit.id}/action", body, format="json")

    def test_list_today_summary_counts(self):
        from .visits import check_in, register_walk_in, schedule_visit
        schedule_visit(self.p1, wall(hours=1), by=self.secretary)               # confirmed today
        schedule_visit(self.p2, wall(minutes=-5), by=self.secretary)
        check_in(self.p2, by=self.secretary)                                    # attended (waiting)
        register_walk_in(self.p3, by=self.secretary)                            # walk-in attended
        ClinicVisit.objects.create(patient=self.p3, status="confirmed", scheduled_at=wall(days=10))  # not today
        r = self.client.get("/api/visits", {"period": "today"})
        self.assertEqual(r.status_code, 200, r.content)
        s = r.json()["summary"]
        self.assertEqual((s["total"], s["confirmed"], s["attended"], s["waiting"]), (3, 1, 2, 2))
        self.assertEqual(len(r.json()["results"]), 3)
        row = next(x for x in r.json()["results"] if x["patient_id"] == self.p1.id)
        self.assertEqual(row["patient_file_number"], "T-1")
        self.assertEqual(row["status_label"], "مؤكد")

    def test_list_search_by_phone_and_file_number(self):
        from .visits import schedule_visit
        schedule_visit(self.p1, wall(hours=1), by=self.secretary)
        schedule_visit(self.p2, wall(hours=2), by=self.secretary)
        for q, expected in [("07702222222", self.p2.id), ("T-1", self.p1.id), ("Pat 2", self.p2.id)]:
            rows = self.client.get("/api/visits", {"period": "today", "q": q}).json()["results"]
            self.assertEqual([x["patient_id"] for x in rows], [expected], q)

    def test_list_status_filter_keeps_summary(self):
        from .visits import register_walk_in, schedule_visit
        schedule_visit(self.p1, wall(hours=1), by=self.secretary)
        register_walk_in(self.p2, by=self.secretary)
        body = self.client.get("/api/visits", {"period": "today", "status": "checked_in"}).json()
        self.assertEqual([x["patient_id"] for x in body["results"]], [self.p2.id])
        self.assertEqual(body["summary"]["total"], 2)

    def test_action_endpoint_check_in_then_doctor_completes(self):
        from .visits import schedule_visit
        v = schedule_visit(self.p1, wall(), by=self.secretary)
        r = self._action(v, action="check_in")
        self.assertEqual((r.status_code, r.json()["status"]), (200, "checked_in"))
        r = self._action(v, self.doctor, action="start")
        self.assertEqual(r.json()["status"], "in_progress")
        r = self._action(v, self.doctor, action="complete")
        self.assertEqual(r.json()["status"], "completed")

    def test_secretary_cannot_complete_via_api(self):
        from .visits import register_walk_in
        v = register_walk_in(self.p1, by=self.secretary)
        self.assertEqual(self._action(v, action="complete").status_code, 403)

    def test_patient_role_gets_403(self):
        from .visits import register_walk_in
        v = register_walk_in(self.p1, by=self.secretary)
        self.client.force_authenticate(self.p1.user)
        self.assertEqual(self.client.get("/api/visits").status_code, 403)
        self.assertEqual(self.client.post(f"/api/visits/{v.id}/action", {"action": "complete"}, format="json").status_code, 403)
        self.assertEqual(self.client.post("/api/visits/walk-in", {"patient_id": self.p2.id}, format="json").status_code, 403)

    def test_overdue_lists_past_unresolved_only(self):
        late = ClinicVisit.objects.create(patient=self.p1, status="confirmed", scheduled_at=wall(hours=-2))
        ClinicVisit.objects.create(patient=self.p2, status="confirmed", scheduled_at=wall(minutes=-10))  # within grace
        review = ClinicVisit.objects.create(patient=self.p3, status="needs_review", scheduled_at=wall(days=-3))
        ClinicVisit.objects.create(patient=self.p3, status="needs_review", source="historical", scheduled_at=wall(days=-30))
        ids = [x["id"] for x in self.client.get("/api/visits/overdue").json()]
        self.assertEqual(sorted(ids), sorted([late.id, review.id]))

    def test_walk_in_endpoint(self):
        r = self.client.post("/api/visits/walk-in", {"patient_id": self.p1.id, "visit_type": "clinic"}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual((r.json()["status"], r.json()["source"]), ("checked_in", "walk_in"))
        r = self.client.post("/api/visits/walk-in", {"patient_id": self.p1.id}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_no_show_cancel_and_reschedule_actions(self):
        from .visits import schedule_visit
        v = schedule_visit(self.p1, wall(hours=-2), by=self.secretary)
        self.assertEqual(self._action(v, action="no_show").json()["status"], "no_show")
        r = self._action(v, action="correct", status="checked_in", reason="وصل متأخراً")
        self.assertEqual((r.status_code, r.json()["status"]), (200, "checked_in"))
        v2 = schedule_visit(self.p2, wall(days=1), by=self.secretary)
        from booking.services import baghdad_today
        day = (baghdad_today() + timedelta(days=3)).isoformat()
        r = self._action(v2, action="reschedule", scheduled_date=day, scheduled_time="09:30")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual((r.json()["status"], r.json()["scheduled_date"], r.json()["scheduled_time"]), ("confirmed", day, "09:30"))
        v2.refresh_from_db()
        self.assertEqual(v2.status, "rescheduled")
        r = self._action(ClinicVisit.objects.get(patient=self.p2, status="confirmed"), action="cancel", reason="اعتذار")
        self.assertEqual(r.json()["status"], "cancelled")

    def test_reschedule_of_booking_visit_redirects_to_booking_page(self):
        from booking.models import BookingRequest
        from .visits import schedule_visit
        req = BookingRequest.objects.create(
            idempotency_key="kx", full_name="x", age=30, phone="+9647700000001", governorate="بغداد", area="x",
            requested_date=date.today(), visit_type="clinic", payment_status="not_required", patient=self.p1)
        v = schedule_visit(self.p1, wall(days=1), by=self.secretary, source="website", booking_request=req)
        r = self._action(v, action="reschedule", scheduled_date=date.today().isoformat(), scheduled_time="10:00")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["booking_id"], str(req.id))


class MarkNoShowsCommandTests(TestCase):
    def setUp(self):
        self.late = ClinicVisit.objects.create(patient=make_patient(1), status="confirmed", scheduled_at=wall(hours=-3))
        self.soon = ClinicVisit.objects.create(patient=make_patient(2), status="confirmed", scheduled_at=wall(minutes=-5))

    def test_mark_no_shows_does_nothing_when_disabled(self):
        from django.core.management import call_command
        call_command("mark_no_shows")
        self.late.refresh_from_db()
        self.assertEqual(self.late.status, "confirmed")

    def test_mark_no_shows_marks_overdue_when_enabled(self):
        from django.core.management import call_command
        from booking.models import BookingSettings
        s = BookingSettings.load()
        s.auto_no_show_enabled = True
        s.save()
        call_command("mark_no_shows")
        self.late.refresh_from_db()
        self.soon.refresh_from_db()
        self.assertEqual((self.late.status, self.soon.status), ("no_show", "confirmed"))
        from .models import AuditLogEntry
        self.assertTrue(AuditLogEntry.objects.filter(action="visit_no_show", actor__isnull=True).exists())


class BookingRescheduleAfterOutcomeTests(VisitIntegrationTests):
    """Final-review fix: rescheduling a booking after its visit was missed,
    left unresolved, or attended."""

    def _confirmed_past_booking(self):
        req = self._booking()
        self._act(req, action="confirm", date=self._day(2), time="10:00")
        v = ClinicVisit.objects.get(booking_request=req)
        v.scheduled_at = wall(days=-1)  # it happened yesterday
        v.save()
        return req, v

    def test_booking_reschedule_after_no_show_allowed(self):
        from .visits import mark_no_show
        req, v = self._confirmed_past_booking()
        mark_no_show(v, by=self.secretary)
        r = self._act(req, action="reschedule", date=self._day(3), time="12:00")
        self.assertEqual(r.status_code, 200, r.content)
        statuses = sorted(ClinicVisit.objects.filter(booking_request=req).values_list("status", flat=True))
        self.assertEqual(statuses, ["confirmed", "no_show"])

    def test_booking_reschedule_after_unresolved_past_visit(self):
        req, v = self._confirmed_past_booking()
        r = self._act(req, action="reschedule", date=self._day(3), time="12:00")
        self.assertEqual(r.status_code, 200, r.content)
        v.refresh_from_db()
        self.assertEqual(v.status, "needs_review")
        self.assertTrue(ClinicVisit.objects.filter(booking_request=req, status="confirmed").exists())

    def test_booking_reschedule_after_attendance_refused(self):
        from .visits import check_in
        req, v = self._confirmed_past_booking()
        check_in(self.patient, by=self.secretary, visit_id=v.id)
        r = self._act(req, action="reschedule", date=self._day(3), time="12:00")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(ClinicVisit.objects.filter(booking_request=req).count(), 1)


class VisitQueueTests(TestCase):
    def setUp(self):
        from rest_framework.test import APIClient
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.client = APIClient()
        self.client.force_authenticate(self.doctor)
        self.p = [make_patient(i) for i in range(1, 5)]

    def test_queue_groups_by_status(self):
        now = timezone.now()
        w = ClinicVisit.objects.create(patient=self.p[0], status="checked_in", checked_in_at=now)
        ip = ClinicVisit.objects.create(patient=self.p[1], status="in_progress", checked_in_at=now)
        c = ClinicVisit.objects.create(patient=self.p[2], status="completed", checked_in_at=now, completed_at=now)
        body = self.client.get("/api/visits/queue").json()
        self.assertEqual([x["id"] for x in body["waiting"]], [w.id])
        self.assertEqual([x["id"] for x in body["in_progress"]], [ip.id])
        self.assertEqual([x["id"] for x in body["completed"]], [c.id])

    def test_queue_includes_open_visit_from_yesterday(self):
        old = ClinicVisit.objects.create(patient=self.p[0], status="checked_in", checked_in_at=timezone.now() - timedelta(days=1))
        self.assertEqual([x["id"] for x in self.client.get("/api/visits/queue").json()["waiting"]], [old.id])

    def test_queue_excludes_completed_yesterday(self):
        y = timezone.now() - timedelta(days=1, hours=1)
        ClinicVisit.objects.create(patient=self.p[0], status="completed", checked_in_at=y, completed_at=y)
        self.assertEqual(self.client.get("/api/visits/queue").json()["completed"], [])

    def test_queue_patient_forbidden(self):
        self.client.force_authenticate(self.p[0].user)
        self.assertEqual(self.client.get("/api/visits/queue").status_code, 403)


class VisitListGraceTests(TestCase):
    def test_list_reports_grace_minutes(self):
        from rest_framework.test import APIClient
        from booking.models import BookingSettings
        s = BookingSettings.load()
        s.no_show_grace_minutes = 45
        s.save()
        c = APIClient()
        c.force_authenticate(User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary"))
        self.assertEqual(c.get("/api/visits").json()["grace_minutes"], 45)


class CheckInNeedsReviewTests(TestCase):
    def test_check_in_resolves_needs_review_of_mirrored_appointment(self):
        from .models import Assessment
        from .visits import check_in
        sec = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        p = make_patient()
        when = wall(hours=-1)
        Assessment.objects.create(patient=p, visit_date=when, appointment_booked=True)
        review = ClinicVisit.objects.create(patient=p, status="needs_review", scheduled_at=when, source="historical")
        v = check_in(p, by=sec)
        self.assertEqual((v.id, v.status), (review.id, "checked_in"))
