"""Backfill ClinicVisit rows for appointments recorded before ClinicVisit
existed (design: docs/superpowers/specs/2026-12-14-clinic-attendance-design.md,
phase 5; requirements §13).

Evidence rules — nothing here ever creates an *attended* visit:
* A future booked appointment (Assessment.appointment_booked, or a
  confirmed BookingRequest) → `confirmed` (it is simply still upcoming).
* A past one → `needs_review`: the old data can't prove whether the patient
  came. Assessment.checked_in only marks that single visit_date, and is
  reported separately as "checked_in_flag"; it is never used to infer
  attendance for any other appointment.
* Registration-default dates (appointment_booked=False), ProgressEntry and
  invoices create nothing.
* Never `no_show` automatically.

Idempotent: a booking with any ClinicVisit, or a (patient, scheduled_at)
pair that already has one, is skipped. Reversible: rollback() deletes
`source=historical` rows still in their backfilled status; rows staff have
since checked in or resolved are kept. Assessment / BookingRequest are
never modified; invoices only gain a visit link with link_invoices=True.
"""
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from django.db import transaction

from .models import Assessment, ClinicVisit, Invoice
from .visit_time import event_day, wallclock_now

BACKFILLED_STATUSES = (ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW)
NOT_CANDIDATE = (ClinicVisit.CANCELLED, ClinicVisit.RESCHEDULED)


@dataclass
class PlannedVisit:
    patient_id: int
    file_number: str
    scheduled_at: object
    status: str
    visit_type: str
    booking_request_id: object
    booking_code: str
    reason: str


@dataclass
class Plan:
    rows: list = field(default_factory=list)
    report: Counter = field(default_factory=Counter)
    linkable: list = field(default_factory=list)   # (invoice_id, invoice_number, file_number, key)


def _visit_day(scheduled_at, checked_in_at=None):
    if scheduled_at is not None:
        return scheduled_at.date()  # wall-clock convention: the UTC date is the Baghdad date
    return event_day(checked_in_at) if checked_in_at else None


def plan_backfill(now_wall=None):
    from booking.models import BookingRequest  # booking imports clinic; keep lazy

    now_wall = now_wall or wallclock_now()
    plan = Plan()
    r = plan.report
    existing = set(ClinicVisit.objects.values_list("patient_id", "scheduled_at"))
    migrated_requests = set(ClinicVisit.objects.filter(booking_request__isnull=False)
                            .values_list("booking_request_id", flat=True))
    has_confirmed = set(ClinicVisit.objects.filter(status=ClinicVisit.CONFIRMED).values_list("patient_id", flat=True))
    planned_keys = set()

    def add(patient, when, visit_type, req, reason):
        future = when > now_wall
        status = ClinicVisit.CONFIRMED if future else ClinicVisit.NEEDS_REVIEW
        if status == ClinicVisit.CONFIRMED and patient.id in has_confirmed:
            # The patient already has an upcoming appointment (one per patient):
            # keep this one for staff to sort out instead of dropping it.
            status, reason = ClinicVisit.NEEDS_REVIEW, reason + " — موعد قادم مكرر"
            r["duplicates"] += 1
        elif status == ClinicVisit.CONFIRMED:
            has_confirmed.add(patient.id)
            r["future_confirmed"] += 1
        else:
            r["past_needs_review"] += 1
        plan.rows.append(PlannedVisit(
            patient_id=patient.id, file_number=patient.file_number, scheduled_at=when, status=status,
            visit_type=visit_type, booking_request_id=req.id if req else None,
            booking_code=req.tracking_code if req else "", reason=reason,
        ))
        planned_keys.add((patient.id, when))

    requests = (BookingRequest.objects.select_related("patient")
                .filter(status=BookingRequest.STATUS_CONFIRMED, patient__isnull=False, appointment_at__isnull=False)
                .order_by("appointment_at"))
    for req in requests:
        key = (req.patient_id, req.appointment_at)
        if req.id in migrated_requests or key in existing:
            r["already_migrated"] += 1
            continue
        if key in planned_keys:
            r["duplicates"] += 1
            continue
        add(req.patient, req.appointment_at, req.visit_type, req, "حجز إلكتروني مؤكد")

    for a in Assessment.objects.select_related("patient").order_by("visit_date"):
        if not a.appointment_booked:
            r["ignored_registration_dates"] += 1
            continue
        key = (a.patient_id, a.visit_date)
        if key in existing:
            r["already_migrated"] += 1
            continue
        if key in planned_keys:
            continue  # same appointment as a booking request above
        past = a.visit_date <= now_wall
        if past and a.checked_in:
            r["checked_in_flag"] += 1
        reason = "موعد محجوز من العيادة" + (" — علامة وصل قديمة (للمراجعة)" if past and a.checked_in else "")
        add(a.patient, a.visit_date, ClinicVisit.TYPE_CLINIC, None, reason)

    plan.linkable = _linkable_invoices(plan.rows)
    r["linkable_invoices"] = len(plan.linkable)
    return plan


def _linkable_invoices(planned_rows):
    """Invoices with no visit whose patient has exactly one candidate visit
    (existing or planned) on the invoice's Baghdad creation day."""
    by_patient_day = defaultdict(list)
    for v in ClinicVisit.objects.exclude(status__in=NOT_CANDIDATE):
        day = _visit_day(v.scheduled_at, v.checked_in_at)
        if day:
            by_patient_day[(v.patient_id, day)].append(("visit", v.id))
    for p in planned_rows:
        by_patient_day[(p.patient_id, p.scheduled_at.date())].append(("planned", (p.patient_id, p.scheduled_at)))
    out = []
    invoices = (Invoice.objects.select_related("patient").filter(visit__isnull=True)
                .exclude(payment_status__in=[Invoice.CANCELLED, Invoice.REFUNDED]))
    for inv in invoices:
        candidates = by_patient_day.get((inv.patient_id, event_day(inv.created_at)), [])
        if len(candidates) == 1:
            out.append((inv.id, inv.invoice_number, inv.patient.file_number, candidates[0]))
    return out


@transaction.atomic
def apply_plan(plan, *, link_invoices=False):
    created = 0
    ids_by_key = {}
    for p in plan.rows:
        v = ClinicVisit.objects.create(
            patient_id=p.patient_id, scheduled_at=p.scheduled_at, status=p.status,
            source=ClinicVisit.SOURCE_HISTORICAL, visit_type=p.visit_type,
            booking_request_id=p.booking_request_id,
        )
        ids_by_key[(p.patient_id, p.scheduled_at)] = v.id
        created += 1
    linked = 0
    if link_invoices:
        for inv_id, _num, _fn, (kind, ref) in plan.linkable:
            visit_id = ref if kind == "visit" else ids_by_key.get(ref)
            if visit_id and Invoice.objects.filter(id=inv_id, visit__isnull=True).update(visit_id=visit_id):
                linked += 1
    return created, linked


@transaction.atomic
def rollback():
    historical = ClinicVisit.objects.filter(source=ClinicVisit.SOURCE_HISTORICAL)
    removable = historical.filter(status__in=BACKFILLED_STATUSES)
    kept = historical.exclude(status__in=BACKFILLED_STATUSES).count()
    unlinked = Invoice.objects.filter(visit__in=removable).count()
    deleted = removable.count()
    removable.delete()
    return deleted, kept, unlinked
