"""Attendance statistics (phase 3 of the attendance design). All fixtures
use fixed dates so results don't depend on today's date."""
from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.test import TestCase

from .models import ClinicVisit, Patient, User

UTC = dt_timezone.utc
BAGHDAD = ZoneInfo("Asia/Baghdad")


def wall(y, m, d, h=10, mi=0):
    """scheduled_at value: Baghdad clock time stored as if UTC."""
    return datetime(y, m, d, h, mi, tzinfo=UTC)


def real(y, m, d, h=10, mi=0):
    """Real instant for a Baghdad clock time (visit_at / checked_in_at)."""
    return datetime(y, m, d, h, mi, tzinfo=BAGHDAD)


def patients(n, start=0):
    users = User.objects.bulk_create([
        User(email=f"s{start + i}@t.local", full_name=f"P{start + i}", role="patient", phone=f"0790{start + i:07d}")
        for i in range(n)
    ])
    return Patient.objects.bulk_create([Patient(user=u, file_number=f"S-{start + i}") for i, u in enumerate(users)])


def attended(patient, day, *, month=3, year=2026, status="completed", source="manual", visit_type="clinic", booked=True):
    t = real(year, month, day)
    return ClinicVisit.objects.create(
        patient=patient, status=status, source=source, visit_type=visit_type,
        scheduled_at=wall(year, month, day) if booked else None, visit_at=t, checked_in_at=t,
    )


def outcome(patient, day, status, *, month=3, year=2026):
    return ClinicVisit.objects.create(patient=patient, status=status, scheduled_at=wall(year, month, day))


def stats_for(d_from, d_to):
    from .visit_stats import attendance_stats, window_for
    return attendance_stats(window_for({"date_from": d_from, "date_to": d_to}))


class AttendanceStatsTests(TestCase):
    def test_acceptance_100_bookings(self):
        """Requirements §16: 50 attended (40 patients), 25 no-show, 10 cancelled,
        10 confirmed upcoming, 5 pending requests."""
        from booking.models import BookingRequest
        p = patients(85)
        for i in range(40):
            attended(p[i], 2 + i % 20)
        for i in range(10):
            attended(p[i], 25)
        for i in range(40, 65):
            outcome(p[i], 3 + i % 20, "no_show")
        for i in range(65, 75):
            outcome(p[i], 4, "cancelled")
        for i in range(75, 85):
            outcome(p[i], 28, "confirmed")
        for i in range(5):
            BookingRequest.objects.create(
                idempotency_key=f"pend-{i}", full_name="x", age=30, phone="+9647700000001", governorate="بغداد",
                area="x", requested_date=datetime(2026, 3, 1).date(), visit_type="clinic", payment_status="not_required")
        s = stats_for("2026-03-01", "2026-03-31")
        self.assertEqual(s["actual_visits"], 50)
        self.assertEqual(s["unique_attended_patients"], 40)
        self.assertEqual(s["attendance_rate"], 66.67)
        self.assertEqual(s["no_show_rate"], 33.33)
        self.assertEqual((s["confirmed_appointments"], s["cancelled_appointments"], s["no_show_appointments"]), (10, 10, 25))
        self.assertEqual(s["pending_booking_requests"], 5)
        self.assertEqual(s["completed_visits"], 50)

    def test_three_visits_one_patient(self):
        (p,) = patients(1)
        for d in (3, 10, 17):
            attended(p, d)
        s = stats_for("2026-03-01", "2026-03-31")
        self.assertEqual((s["unique_attended_patients"], s["actual_visits"]), (1, 3))

    def test_new_vs_returning(self):
        a, b = patients(2)
        attended(a, 20, month=2)   # first seen in February
        attended(a, 5)             # back in March -> returning
        attended(b, 6)             # first ever visit in March -> new
        s = stats_for("2026-03-01", "2026-03-31")
        self.assertEqual((s["new_attended_patients"], s["returning_patients"]), (1, 1))

    def test_month_boundary_uses_baghdad_time(self):
        (p,) = patients(1)
        t = datetime(2026, 11, 30, 21, 30, tzinfo=UTC)  # 00:30 on 1 Dec in Baghdad
        ClinicVisit.objects.create(patient=p, status="completed", visit_at=t, checked_in_at=t)
        self.assertEqual(stats_for("2026-12-01", "2026-12-31")["actual_visits"], 1)
        self.assertEqual(stats_for("2026-11-01", "2026-11-30")["actual_visits"], 0)

    def test_attendance_stays_in_month_of_visit(self):
        (p,) = patients(1)
        attended(p, 10, month=12)
        outcome(p, 5, "confirmed", month=1, year=2027)   # next appointment booked for January
        self.assertEqual(stats_for("2026-12-01", "2026-12-31")["actual_visits"], 1)
        jan = stats_for("2027-01-01", "2027-01-31")
        self.assertEqual((jan["actual_visits"], jan["confirmed_appointments"]), (0, 1))

    def test_rates_null_when_no_resolved_appointments(self):
        (p,) = patients(1)
        outcome(p, 10, "confirmed")
        s = stats_for("2026-03-01", "2026-03-31")
        self.assertIsNone(s["attendance_rate"])
        self.assertIsNone(s["no_show_rate"])
        self.assertEqual(s["paid_visits"], 0)  # real count since invoices link to visits (phase 4)

    def test_walk_in_and_online_split(self):
        a, b, c = patients(3)
        attended(a, 5, source="walk_in", booked=False)
        attended(b, 6, visit_type="online", source="website")
        attended(c, 7, status="in_progress")
        s = stats_for("2026-03-01", "2026-03-31")
        self.assertEqual((s["actual_visits"], s["clinic_visits"], s["online_completed_visits"]), (3, 2, 1))
        self.assertEqual((s["walk_in_visits"], s["in_progress_visits"], s["completed_visits"]), (1, 1, 2))
        self.assertEqual(s["attendance_rate"], 100.0)  # walk-ins are not in the denominator

    def test_legacy_month_is_rolling_30_days(self):
        from .visit_stats import window_for
        now = datetime(2026, 12, 14, 7, 0, tzinfo=UTC)
        w = window_for({"period": "month"}, now=now)
        self.assertEqual((w.event_lo, w.event_hi), (now - timedelta(days=30), now))
        self.assertEqual(w.sched_lo, datetime(2026, 11, 14, 10, 0, tzinfo=UTC))  # same span on the wall clock
        cal = window_for({"period": "this_month"}, now=now)
        self.assertEqual((cal.d_from.isoformat(), cal.d_to.isoformat()), ("2026-12-01", "2026-12-31"))


class DashboardStatsApiTests(TestCase):
    LEGACY = {"period", "total_patients", "obese", "overweight", "normal", "underweight", "goal_loss", "goal_gain",
              "goal_maintain", "goal_health", "bookings", "followups", "mounjaro", "ozempic", "diet", "fat_burning"}
    NEW = {"registered_patients", "unique_attended_patients", "actual_visits", "new_attended_patients",
           "returning_patients", "confirmed_appointments", "pending_booking_requests", "completed_visits",
           "in_progress_visits", "no_show_appointments", "cancelled_appointments", "rescheduled_appointments",
           "online_completed_visits", "walk_in_visits", "paid_visits", "partially_paid_visits", "unpaid_visits",
           "attendance_rate", "no_show_rate", "retatrutide", "body_contouring", "bmi_basis"}

    def setUp(self):
        from rest_framework.test import APIClient
        self.client = APIClient()
        self.client.force_authenticate(User.objects.create_user("doc@t.local", "x", full_name="Doc", role="doctor"))

    def get(self, **params):
        r = self.client.get("/api/dashboard/stats", {"date_from": "2026-03-01", "date_to": "2026-03-31", **params})
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_api_keeps_legacy_keys(self):
        body = self.client.get("/api/dashboard/stats", {"period": "month"}).json()
        self.assertTrue(self.LEGACY <= set(body), self.LEGACY - set(body))
        self.assertTrue(self.NEW <= set(body), self.NEW - set(body))
        self.assertEqual(body["period"], "month")

    def test_bmi_and_goals_only_for_attended_patients(self):
        from .models import Assessment
        came, stayed_home = patients(2)
        Assessment.objects.create(patient=came, bmi=32, goal_type="نزول وزن")
        Assessment.objects.create(patient=stayed_home, bmi=22, goal_type="تثبيت")
        attended(came, 5)
        body = self.get()
        self.assertEqual((body["obese"], body["normal"], body["goal_loss"], body["goal_maintain"]), (1, 0, 1, 0))
        self.assertEqual(body["bmi_basis"], "attended_latest_assessment")

    def test_registered_patient_without_visit_not_attended(self):
        patients(3)  # registered "today", never came
        body = self.client.get("/api/dashboard/stats", {"period": "this_month"}).json()
        self.assertEqual(body["registered_patients"], 3)
        self.assertEqual(body["total_patients"], 3)  # legacy key keeps its meaning: registered
        self.assertEqual((body["unique_attended_patients"], body["actual_visits"]), (0, 0))

    def test_diet_requires_attendance(self):
        from .models import FollowUpRecord
        came, stayed_home = patients(2)
        FollowUpRecord.objects.create(patient=came, diet_type="كيتو", treatment_injections=["إبر تذويب"])
        FollowUpRecord.objects.create(patient=stayed_home, diet_type="كيتو")
        attended(came, 5)
        body = self.get()
        self.assertEqual((body["diet"], body["fat_burning"]), (1, 1))

    def test_treatment_counts_from_dose_logs_and_sessions(self):
        from bodycontour.models import ContourSession
        from .models import MounjaroDose, OzempicDose, RetatrutideDose
        a, b, c = patients(3)
        for model, p in ((MounjaroDose, a), (OzempicDose, b), (RetatrutideDose, c)):
            e = model.objects.create(patient=p, weight=80, dose_mg=2.5 if model is not RetatrutideDose else 2.0)
            model.objects.filter(id=e.id).update(date=real(2026, 3, 10))
        ContourSession.objects.create(patient=a, session_number=1, session_date=datetime(2026, 3, 12).date(), status="completed")
        ContourSession.objects.create(patient=b, session_number=1, session_date=datetime(2026, 3, 13).date(), status="cancelled")
        body = self.get()
        self.assertEqual((body["mounjaro"], body["ozempic"], body["retatrutide"], body["body_contouring"]), (1, 1, 1, 1))

    def test_period_this_month_calendar(self):
        self.assertEqual(self.client.get("/api/dashboard/stats", {"period": "this_month"}).json()["period"], "this_month")

    def test_bad_date_is_400(self):
        self.assertEqual(self.client.get("/api/dashboard/stats", {"date_from": "nope"}).status_code, 400)

    def test_secretary_allowed_patient_forbidden(self):
        sec = User.objects.create_user("sec@t.local", "x", full_name="Sec", role="secretary")
        self.client.force_authenticate(sec)
        self.assertEqual(self.client.get("/api/dashboard/stats").status_code, 200)
        (p,) = patients(1)
        self.client.force_authenticate(p.user)
        self.assertEqual(self.client.get("/api/dashboard/stats").status_code, 403)
