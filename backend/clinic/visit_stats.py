"""Attendance statistics for the doctor's dashboard, from ClinicVisit.

Rules (design: docs/superpowers/specs/2026-12-14-clinic-attendance-design.md):

* Attendance counts only visits in an attended status (checked_in /
  in_progress / completed), dated by their real `visit_at`. Registering a
  patient, confirming a booking, paying an online fee, opening a file, a
  ProgressEntry or an invoice never count.
* Appointment outcomes (confirmed / no-show / cancelled / rescheduled) are
  dated by `scheduled_at` (wall-clock convention, see visit_time.py).
* Registered patients is an administrative number (Patient.created_at),
  never used to stand for attendance.
* attendance_rate / no_show_rate use booked appointments resolved as
  attended or no-show only — walk-ins, upcoming, cancelled and rescheduled
  appointments are left out.
"""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.db.models import Min
from django.utils import timezone

from .models import ClinicVisit, Patient
from .visit_time import BAGHDAD, event_bounds, period_dates, scheduled_bounds

ROLLING_DAYS = {"week": 7, "month": 30, "year": 365}           # legacy "last N days"
CALENDAR = {"today": "today", "this_week": "week", "this_month": "month", "this_year": "year"}


@dataclass(frozen=True)
class StatsWindow:
    event_lo: datetime   # real UTC instants (visit_at, created_at, ...)
    event_hi: datetime
    sched_lo: datetime   # wall-clock convention (scheduled_at)
    sched_hi: datetime
    d_from: date         # Baghdad calendar dates covered (for DateFields)
    d_to: date
    label: str


def _wall(dt):
    return dt.astimezone(BAGHDAD).replace(tzinfo=dt_timezone.utc)


def window_for(params, now=None):
    """Resolve ?period= / ?date_from=&date_to= into a StatsWindow."""
    now = now or timezone.now()
    d_from_s, d_to_s = params.get("date_from"), params.get("date_to")
    if d_from_s or d_to_s:
        d_from = date.fromisoformat(d_from_s or d_to_s)
        d_to = date.fromisoformat(d_to_s or d_from_s)
        if d_to < d_from:
            d_from, d_to = d_to, d_from
        return StatsWindow(*event_bounds(d_from, d_to), *scheduled_bounds(d_from, d_to), d_from, d_to, "custom")
    period = params.get("period") or "month"
    if period in CALENDAR:
        d_from, d_to = period_dates(CALENDAR[period], now.astimezone(BAGHDAD).date())
        return StatsWindow(*event_bounds(d_from, d_to), *scheduled_bounds(d_from, d_to), d_from, d_to, period)
    days = ROLLING_DAYS.get(period, 30)
    lo = now - timedelta(days=days)
    return StatsWindow(lo, now, _wall(lo), _wall(now), lo.astimezone(BAGHDAD).date(),
                       now.astimezone(BAGHDAD).date(), period if period in ROLLING_DAYS else "month")


def attended_visits(w):
    return ClinicVisit.objects.filter(status__in=ClinicVisit.ATTENDED, visit_at__gte=w.event_lo, visit_at__lt=w.event_hi)


def attended_patient_ids(w):
    return attended_visits(w).values_list("patient_id", flat=True).distinct()


def _rate(part, whole):
    return round(100.0 * part / whole, 2) if whole else None


def attendance_stats(w):
    from booking.models import BookingRequest  # booking imports clinic; keep lazy

    attended = attended_visits(w)
    scheduled = ClinicVisit.objects.filter(scheduled_at__gte=w.sched_lo, scheduled_at__lt=w.sched_hi)

    unique = attended.values("patient_id").distinct().count()
    new = (ClinicVisit.objects.filter(status__in=ClinicVisit.ATTENDED, patient_id__in=attended_patient_ids(w))
           .values("patient_id").annotate(first=Min("visit_at")).filter(first__gte=w.event_lo).count())

    attended_booked = scheduled.filter(status__in=ClinicVisit.ATTENDED).exclude(source=ClinicVisit.SOURCE_WALK_IN).count()
    no_show = scheduled.filter(status=ClinicVisit.NO_SHOW).count()
    resolved = attended_booked + no_show

    return {
        "registered_patients": Patient.objects.filter(created_at__gte=w.event_lo, created_at__lt=w.event_hi).count(),
        "unique_attended_patients": unique,
        "actual_visits": attended.count(),
        "clinic_visits": attended.exclude(visit_type=ClinicVisit.TYPE_ONLINE).count(),
        "online_completed_visits": attended.filter(visit_type=ClinicVisit.TYPE_ONLINE).count(),
        "new_attended_patients": new,
        "returning_patients": unique - new,
        "confirmed_appointments": scheduled.filter(status=ClinicVisit.CONFIRMED).count(),
        # Current queue of online requests awaiting review — a state, not a period count.
        "pending_booking_requests": BookingRequest.objects.filter(status=BookingRequest.STATUS_PENDING).count(),
        "completed_visits": attended.filter(status=ClinicVisit.COMPLETED).count(),
        "in_progress_visits": attended.filter(status=ClinicVisit.IN_PROGRESS).count(),
        "no_show_appointments": no_show,
        "cancelled_appointments": scheduled.filter(status=ClinicVisit.CANCELLED).count(),
        "rescheduled_appointments": scheduled.filter(status=ClinicVisit.RESCHEDULED).count(),
        "walk_in_visits": attended.filter(source=ClinicVisit.SOURCE_WALK_IN).count(),
        # Filled in once invoices are linked to visits (phase 4).
        "paid_visits": None,
        "partially_paid_visits": None,
        "unpaid_visits": None,
        "attendance_rate": _rate(attended_booked, resolved),
        "no_show_rate": _rate(no_show, resolved),
    }
