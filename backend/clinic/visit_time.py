"""Day/period boundaries for visits, in the clinic's own time (Baghdad).

Two kinds of timestamps live on ClinicVisit and need different handling:

* `scheduled_at` uses the appointment convention shared with
  Assessment.visit_date and booking.services.clinic_datetime: the Baghdad
  wall-clock time is stored *as if it were UTC*. Its "day" is simply its
  UTC date, so its bounds are UTC midnights.
* Real event timestamps (checked_in_at, completed_at, …) are true UTC
  instants from timezone.now(). Their "day" is the Baghdad date, so their
  bounds are Baghdad midnights.

Periods: today, the current week (Saturday–Friday, the Iraqi working
week), the current calendar month (not "last 30 days"), the current year.
"""
from datetime import date, datetime, time, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

BAGHDAD = ZoneInfo("Asia/Baghdad")
PERIODS = ("today", "week", "month", "year")


def baghdad_today():
    return datetime.now(BAGHDAD).date()


def period_dates(period, today=None):
    """Inclusive (first_day, last_day) of the given period containing today."""
    today = today or baghdad_today()
    if period == "today":
        return today, today
    if period == "week":
        start = today - timedelta(days=(today.weekday() - 5) % 7)  # Saturday = weekday 5
        return start, start + timedelta(days=6)
    if period == "month":
        nxt = date(today.year + (today.month == 12), today.month % 12 + 1, 1)
        return date(today.year, today.month, 1), nxt - timedelta(days=1)
    if period == "year":
        return date(today.year, 1, 1), date(today.year, 12, 31)
    raise ValueError(f"unknown period: {period}")


def scheduled_bounds(d_from, d_to):
    """[start, end) for the wall-clock `scheduled_at` convention."""
    return (datetime.combine(d_from, time.min, tzinfo=dt_timezone.utc),
            datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=dt_timezone.utc))


def event_bounds(d_from, d_to):
    """[start, end) for real UTC event timestamps, on Baghdad day lines."""
    return (datetime.combine(d_from, time.min, tzinfo=BAGHDAD),
            datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=BAGHDAD))


def event_day(dt):
    """The Baghdad calendar date of a real UTC timestamp."""
    return dt.astimezone(BAGHDAD).date()


def wallclock_now():
    """The current Baghdad time in the `scheduled_at` convention, so it can
    be compared directly with scheduled_at (e.g. "is this visit overdue?")."""
    return datetime.now(BAGHDAD).replace(tzinfo=dt_timezone.utc)
