"""The only place that writes ClinicVisit rows.

Every function runs in one transaction, locks the rows it reads with
select_for_update, checks the caller's role server-side, writes an
AuditLogEntry, and keeps Assessment mirrored: Assessment still powers the
WhatsApp reminders, the booking conflict check and the older screens, so
it always reflects the patient's one upcoming confirmed visit.

Design: docs/superpowers/specs/2026-12-14-clinic-attendance-design.md
"""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from .models import Assessment, ClinicVisit
from .utils import log_action
from .visit_time import wallclock_now

STAFF_ROLES = ("doctor", "secretary")
CORRECTABLE = {s for s, _ in ClinicVisit.STATUS_CHOICES}


# ---------------- helpers ----------------

def _require_staff(by):
    if getattr(by, "role", None) not in STAFF_ROLES:
        raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")


def _require_doctor(by):
    if getattr(by, "role", None) != "doctor":
        raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")


def _grace():
    from booking.models import BookingSettings  # booking imports clinic; keep this lazy
    return timedelta(minutes=BookingSettings.load().no_show_grace_minutes)


def _lock_patient_visits(patient):
    # Evaluating the queryset takes the row locks (no-op on SQLite, real on PostgreSQL).
    list(ClinicVisit.objects.select_for_update().filter(patient=patient).values_list("id", flat=True))


def _lock_visit(visit):
    return ClinicVisit.objects.select_for_update().select_related("patient").get(id=visit.id)


def _assessment(patient):
    assessment, _ = Assessment.objects.get_or_create(patient=patient)
    return Assessment.objects.select_for_update().get(id=assessment.id)


def _mirrors(assessment, visit):
    """True when Assessment's appointment is this visit's appointment."""
    return visit.scheduled_at is not None and assessment.visit_date == visit.scheduled_at


def _release_assessment(visit):
    """A visit stopped being upcoming (cancelled / no-show): un-book
    Assessment only if it still points at this very appointment — same
    rule booking's do_cancel used before (staff may have rebooked since)."""
    assessment = _assessment(visit.patient)
    if assessment.appointment_booked and _mirrors(assessment, visit):
        assessment.appointment_booked = False
        assessment.save(update_fields=["appointment_booked"])


def _log(by, action, visit, detail=""):
    when = f" — موعد {visit.scheduled_at:%Y-%m-%d %H:%M}" if visit.scheduled_at else ""
    log_action(by, action, detail=f"زيارة #{visit.id} ({visit.patient.file_number}){when}" + (f": {detail}" if detail else ""))


def _open_attendance(patient):
    return ClinicVisit.objects.filter(patient=patient, status__in=ClinicVisit.OPEN_ATTENDANCE).first()


def _mark_checked_in(visit, by):
    now = timezone.now()
    visit.status = ClinicVisit.CHECKED_IN
    visit.checked_in_at = visit.checked_in_at or now
    visit.visit_at = visit.visit_at or visit.checked_in_at
    visit.checked_in_by = visit.checked_in_by or by
    try:
        with transaction.atomic():
            visit.save()
    except IntegrityError:
        # Another screen checked this patient in at the same moment — the
        # constraint kept it to one open attendance; return that one.
        existing = _open_attendance(visit.patient)
        if existing:
            return existing, False
        raise
    assessment = _assessment(visit.patient)
    if _mirrors(assessment, visit) and not assessment.checked_in:
        assessment.checked_in = True
        assessment.save(update_fields=["checked_in"])
    return visit, True


# ---------------- scheduling ----------------

@transaction.atomic
def schedule_visit(patient, scheduled_at, *, by, source=ClinicVisit.SOURCE_MANUAL,
                   visit_type=ClinicVisit.TYPE_CLINIC, booking_request=None):
    """Book (or re-book) the patient's next appointment. A still-upcoming
    confirmed visit becomes `rescheduled`; one whose time already passed
    unresolved becomes `needs_review` (nobody said whether they came).
    Attended visits are never touched."""
    _require_staff(by)
    _lock_patient_visits(patient)
    if booking_request is not None and booking_request.visits.filter(status__in=ClinicVisit.ATTENDED).exists():
        raise ValidationError({"detail": "المريض حضر موعد هذا الحجز — لحجز زيارة جديدة استخدمي «حفظ الموعد» من ملف المريض"})
    previous = None
    current = ClinicVisit.objects.filter(patient=patient, status=ClinicVisit.CONFIRMED).first()
    if current:
        overdue = current.scheduled_at and current.scheduled_at + _grace() <= wallclock_now()
        current.status = ClinicVisit.NEEDS_REVIEW if overdue else ClinicVisit.RESCHEDULED
        current.save(update_fields=["status", "updated_at"])
        _log(by, "visit_needs_review" if overdue else "visit_rescheduled", current)
        previous = None if overdue else current
    visit = ClinicVisit.objects.create(
        patient=patient, booking_request=booking_request, scheduled_at=scheduled_at,
        status=ClinicVisit.CONFIRMED, source=source, visit_type=visit_type,
        previous_visit=previous, created_by=by,
    )
    assessment = _assessment(patient)
    assessment.visit_date = scheduled_at
    assessment.checked_in = False
    assessment.appointment_booked = True
    assessment.appointment_booked_at = timezone.now()
    assessment.save(update_fields=["visit_date", "checked_in", "appointment_booked", "appointment_booked_at"])
    _log(by, "visit_scheduled", visit)
    return visit


# ---------------- attendance ----------------

@transaction.atomic
def check_in(patient, *, by, visit_id=None):
    """"المريض وصل". Idempotent: pressing it again (or from a second screen)
    returns the same visit unchanged."""
    _require_staff(by)
    _lock_patient_visits(patient)
    if visit_id is not None:
        visit = ClinicVisit.objects.filter(patient=patient, id=visit_id).first()
        if not visit:
            raise ValidationError({"detail": "الزيارة غير موجودة لهذا المريض"})
        if visit.status in ClinicVisit.ATTENDED:
            return visit
        if visit.status not in (ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW):
            raise ValidationError({"detail": "لا يمكن تسجيل الحضور لزيارة بهذه الحالة — استخدمي تصحيح الحالة"})
    else:
        open_visit = _open_attendance(patient)
        if open_visit:
            return open_visit
        visit = ClinicVisit.objects.filter(patient=patient, status=ClinicVisit.CONFIRMED).first()
        if not visit:
            visit = _mirrored_needs_review(patient)
        if not visit:
            visit = _bridge_legacy_appointment(patient, by)
        if not visit:
            raise ValidationError({"detail": "لا يوجد موعد مؤكد لهذا المريض — سجّلي «زيارة بدون حجز» بدلاً من ذلك"})
    visit, changed = _mark_checked_in(visit, by)
    if changed:
        _log(by, "visit_checked_in", visit)
    return visit


def _mirrored_needs_review(patient):
    """The patient's booked appointment (Assessment) already became a
    needs_review visit (passed unresolved, or backfilled): arriving for it
    resolves it."""
    assessment = Assessment.objects.filter(patient=patient).first()
    if not assessment or not assessment.appointment_booked or assessment.checked_in:
        return None
    return ClinicVisit.objects.filter(patient=patient, status=ClinicVisit.NEEDS_REVIEW,
                                      scheduled_at=assessment.visit_date).first()


def _bridge_legacy_appointment(patient, by):
    """Appointments booked before ClinicVisit existed live only in
    Assessment. Turn the patient's still-open one into a visit on arrival."""
    assessment = Assessment.objects.filter(patient=patient).first()
    if not assessment or not assessment.appointment_booked or assessment.checked_in:
        return None
    if ClinicVisit.objects.filter(patient=patient, scheduled_at=assessment.visit_date).exists():
        return None
    return ClinicVisit.objects.create(
        patient=patient, scheduled_at=assessment.visit_date, status=ClinicVisit.CONFIRMED,
        source=ClinicVisit.SOURCE_MANUAL, created_by=by,
    )


@transaction.atomic
def register_walk_in(patient, *, by, visit_type=ClinicVisit.TYPE_CLINIC):
    _require_staff(by)
    _lock_patient_visits(patient)
    if _open_attendance(patient):
        raise ValidationError({"detail": "هذا المريض مسجّل حضوره حالياً"})
    now = timezone.now()
    try:
        with transaction.atomic():
            visit = ClinicVisit.objects.create(
                patient=patient, status=ClinicVisit.CHECKED_IN, source=ClinicVisit.SOURCE_WALK_IN,
                visit_type=visit_type, checked_in_at=now, visit_at=now, checked_in_by=by, created_by=by,
            )
    except IntegrityError:
        raise ValidationError({"detail": "هذا المريض مسجّل حضوره حالياً"})
    _log(by, "visit_walk_in", visit)
    return visit


@transaction.atomic
def mark_no_show(visit, *, by):
    _require_staff(by)
    return _apply_no_show(_lock_visit(visit), by)


def _apply_no_show(visit, by):
    if visit.status not in (ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW):
        raise ValidationError({"detail": "يمكن تسجيل «لم يحضر» للمواعيد المؤكدة فقط"})
    if not visit.scheduled_at or visit.scheduled_at + _grace() > wallclock_now():
        raise ValidationError({"detail": "لم تنته مدة السماح بعد موعد المريض"})
    visit.status = ClinicVisit.NO_SHOW
    visit.no_show_at = timezone.now()
    visit.save(update_fields=["status", "no_show_at", "updated_at"])
    _release_assessment(visit)
    _log(by, "visit_no_show", visit)
    return visit


@transaction.atomic
def cancel_visit(visit, *, by, reason=""):
    _require_staff(by)
    visit = _lock_visit(visit)
    if visit.status in ClinicVisit.ATTENDED:
        raise ValidationError({"detail": "لا يمكن إلغاء زيارة حضر صاحبها — استخدمي تصحيح الحالة (الطبيبة)"})
    if visit.status not in (ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW):
        raise ValidationError({"detail": "هذه الزيارة ليست موعداً قائماً"})
    visit.status = ClinicVisit.CANCELLED
    visit.cancellation_reason = (reason or "").strip()[:255]
    visit.cancelled_at = timezone.now()
    visit.cancelled_by = by
    visit.save(update_fields=["status", "cancellation_reason", "cancelled_at", "cancelled_by", "updated_at"])
    _release_assessment(visit)
    _log(by, "visit_cancelled", visit, visit.cancellation_reason)
    return visit


@transaction.atomic
def start_visit(visit, *, by):
    _require_doctor(by)
    visit = _lock_visit(visit)
    if visit.status != ClinicVisit.CHECKED_IN:
        raise ValidationError({"detail": "بدء المعاينة متاح للمرضى الذين وصلوا فقط"})
    visit.status = ClinicVisit.IN_PROGRESS
    visit.started_at = timezone.now()
    visit.save(update_fields=["status", "started_at", "updated_at"])
    _log(by, "visit_started", visit)
    return visit


@transaction.atomic
def complete_visit(visit, *, by):
    _require_doctor(by)
    visit = _lock_visit(visit)
    if visit.status not in ClinicVisit.OPEN_ATTENDANCE:
        raise ValidationError({"detail": "إنهاء الزيارة متاح بعد وصول المريض فقط"})
    visit.status = ClinicVisit.COMPLETED
    visit.completed_at = timezone.now()
    visit.save(update_fields=["status", "completed_at", "updated_at"])
    _log(by, "visit_completed", visit)
    return visit


@transaction.atomic
def correct_status(visit, new_status, *, by, reason):
    """Manual correction with a mandatory reason. The doctor can set any
    status; the secretary only fixes a no-show who arrived late."""
    _require_staff(by)
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"detail": "سبب التصحيح مطلوب"})
    if new_status not in CORRECTABLE:
        raise ValidationError({"detail": "حالة غير معروفة"})
    visit = _lock_visit(visit)
    old = visit.status
    if by.role != "doctor" and not (old == ClinicVisit.NO_SHOW and new_status == ClinicVisit.CHECKED_IN):
        raise PermissionDenied("تصحيح حالة الزيارة متاح للطبيب فقط (السكرتيرة: تصحيح «لم يحضر» إلى «وصل» فقط)")
    visit.status = new_status
    visit.status_note = reason[:255]
    if new_status in ClinicVisit.ATTENDED:
        now = timezone.now()
        visit.checked_in_at = visit.checked_in_at or now
        visit.visit_at = visit.visit_at or visit.checked_in_at
        visit.checked_in_by = visit.checked_in_by or by
        if new_status == ClinicVisit.COMPLETED:
            visit.completed_at = visit.completed_at or now
    try:
        with transaction.atomic():
            visit.save()
    except IntegrityError:
        raise ValidationError({"detail": "لا يمكن: للمريض زيارة أخرى بنفس الحالة حالياً"})
    _log(by, "visit_status_corrected", visit, f"{old} ← {new_status}: {reason}")
    return visit


def auto_mark_no_shows():
    """Opt-in automation (BookingSettings.auto_no_show_enabled, off by
    default): mark confirmed visits past their grace period as no-show.
    Logged with no actor. Returns how many were marked."""
    from booking.models import BookingSettings
    settings_ = BookingSettings.load()
    if not settings_.auto_no_show_enabled:
        return 0
    cutoff = wallclock_now() - timedelta(minutes=settings_.no_show_grace_minutes)
    marked = 0
    for visit_id in ClinicVisit.objects.filter(status=ClinicVisit.CONFIRMED, scheduled_at__lt=cutoff).values_list("id", flat=True):
        with transaction.atomic():
            visit = ClinicVisit.objects.select_for_update().select_related("patient").get(id=visit_id)
            if visit.status != ClinicVisit.CONFIRMED:
                continue
            _apply_no_show(visit, None)
            marked += 1
    return marked
