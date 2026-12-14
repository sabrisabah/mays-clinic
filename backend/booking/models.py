"""Online booking requests (luqmasah.com/booking/).

A BookingRequest is only a *request*: submitting the public form never
creates a Patient or touches an Assessment (the clinic's appointment
record). The secretary reviews the request, links or creates the patient,
and only then confirms it, which books Assessment.visit_date exactly like
the existing appointment-scheduling endpoint does.

Request status and payment status are deliberately separate fields.
"""
import secrets
import uuid

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils.functional import LazyObject


class _PrivateStorage(LazyObject):
    """Payment proofs live under PRIVATE_MEDIA_ROOT, which is NOT served by
    the public /media/ route — they are only streamed through an
    authenticated staff endpoint (see views.StaffBookingProofView)."""

    def _setup(self):
        self._wrapped = FileSystemStorage(location=settings.PRIVATE_MEDIA_ROOT, base_url=None)


private_storage = _PrivateStorage()


def get_private_storage():
    # Referenced as a callable so migrations record this function, not a
    # FileSystemStorage frozen with whatever PRIVATE_MEDIA_ROOT was set on
    # the machine that generated them.
    return private_storage

TRACKING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O/1/I


def new_tracking_code():
    return "MB-" + "".join(secrets.choice(TRACKING_ALPHABET) for _ in range(8))


def proof_upload_to(instance, filename):
    # Random name — never the patient's original filename.
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "bin"
    return f"payment_proofs/{instance.created_at:%Y/%m}/{uuid.uuid4().hex}.{ext}"


class BookingSettings(models.Model):
    """Singleton (pk=1). Editable by the doctor from the bookings page;
    every change is recorded in BookingSettingsChangeLog."""
    online_fee_iqd = models.PositiveIntegerField(default=50000)
    card_number = models.CharField(max_length=40, default="7113596071")
    appointment_minutes = models.PositiveSmallIntegerField(
        default=30, help_text="مدة الموعد بالدقائق — تُستخدم لفحص تعارض المواعيد"
    )
    no_show_grace_minutes = models.PositiveSmallIntegerField(
        default=30, help_text="مدة السماح بعد موعد المريض قبل السماح بتسجيله «لم يحضر»"
    )
    auto_no_show_enabled = models.BooleanField(
        default=False, help_text="تحويل المواعيد المتأخرة تلقائياً إلى «لم يحضر» — معطّل حتى توافق إدارة العيادة"
    )
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "إعدادات الحجز الإلكتروني"
        verbose_name_plural = "إعدادات الحجز الإلكتروني"

    @classmethod
    def load(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "إعدادات الحجز الإلكتروني"


class BookingSettingsChangeLog(models.Model):
    field = models.CharField(max_length=40)
    old_value = models.CharField(max_length=100, blank=True, default="")
    new_value = models.CharField(max_length=100, blank=True, default="")
    changed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    changed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-changed_at"]


class BookingRequest(models.Model):
    VISIT_CLINIC = "clinic"
    VISIT_ONLINE = "online"
    VISIT_CHOICES = [(VISIT_CLINIC, "زيارة العيادة"), (VISIT_ONLINE, "أونلاين")]

    STATUS_PENDING = "pending"
    STATUS_CONFIRMED = "confirmed"
    STATUS_CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (STATUS_PENDING, "بانتظار المراجعة"),
        (STATUS_CONFIRMED, "مؤكد"),
        (STATUS_CANCELLED, "ملغى"),
    ]

    PAY_NOT_REQUIRED = "not_required"
    PAY_AWAITING = "awaiting_payment"
    PAY_PROOF_UPLOADED = "proof_uploaded"
    PAY_VERIFIED = "verified"
    PAYMENT_CHOICES = [
        (PAY_NOT_REQUIRED, "غير مطلوب لهذا النوع"),
        (PAY_AWAITING, "بانتظار الدفع"),
        (PAY_PROOF_UPLOADED, "إثبات مرفوع وبانتظار التحقق"),
        (PAY_VERIFIED, "تم التحقق من الدفع"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tracking_code = models.CharField(max_length=16, unique=True, default=new_tracking_code, editable=False)
    # Client-generated per form session; a retried/double-clicked submit
    # with the same key returns the original request instead of a new one.
    idempotency_key = models.CharField(max_length=64, unique=True)

    full_name = models.CharField(max_length=120)
    age = models.PositiveSmallIntegerField()
    phone = models.CharField(max_length=20, db_index=True, help_text="E.164, e.g. +9647XXXXXXXXX")
    phone_raw = models.CharField(max_length=40, blank=True, default="")
    governorate = models.CharField(max_length=40)
    area = models.CharField(max_length=120)
    requested_date = models.DateField()
    visit_type = models.CharField(max_length=10, choices=VISIT_CHOICES)
    notes = models.TextField(blank=True, default="", max_length=1000)
    consent_given = models.BooleanField(default=False)
    consent_at = models.DateTimeField(null=True, blank=True)

    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING, db_index=True)
    payment_status = models.CharField(max_length=20, choices=PAYMENT_CHOICES, db_index=True)
    fee_iqd = models.PositiveIntegerField(default=0, help_text="الكشفية المعروضة للمريض وقت الطلب (للأونلاين فقط)")
    payment_proof = models.FileField(upload_to=proof_upload_to, storage=get_private_storage, null=True, blank=True)
    payment_proof_uploaded_at = models.DateTimeField(null=True, blank=True)
    payment_verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    payment_verified_at = models.DateTimeField(null=True, blank=True)

    reviewed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    reviewed_at = models.DateTimeField(null=True, blank=True)
    patient = models.ForeignKey("clinic.Patient", null=True, blank=True, on_delete=models.SET_NULL, related_name="booking_requests")
    # The clinic's appointment record is Assessment.visit_date (one per
    # patient). `appointment` points at it once confirmed; the final
    # date/time is also kept here, separate from requested_date.
    appointment = models.ForeignKey("clinic.Assessment", null=True, blank=True, on_delete=models.SET_NULL, related_name="booking_requests")
    appointment_at = models.DateTimeField(null=True, blank=True)
    confirmed_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    confirmed_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancel_reason = models.CharField(max_length=255, blank=True, default="")

    # Legacy-import provenance (standalone form → this system).
    source = models.CharField(max_length=30, default="website")
    source_ref = models.CharField(max_length=100, blank=True, default="")

    client_ip_hash = models.CharField(max_length=64, blank=True, default="", db_index=True)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "طلب حجز إلكتروني"
        verbose_name_plural = "طلبات الحجز الإلكتروني"
        constraints = [
            models.UniqueConstraint(
                fields=["source", "source_ref"], condition=~models.Q(source_ref=""),
                name="booking_unique_source_ref",
            ),
        ]

    def __str__(self):
        return f"{self.tracking_code} — {self.full_name}"

    @property
    def is_online(self):
        return self.visit_type == self.VISIT_ONLINE


class BookingRequestEvent(models.Model):
    """Append-only follow-up/audit trail for one request."""
    request = models.ForeignKey(BookingRequest, on_delete=models.CASCADE, related_name="events")
    action = models.CharField(max_length=40)
    detail = models.CharField(max_length=500, blank=True, default="")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at"]


class StaffNotification(models.Model):
    KIND_NEW_BOOKING = "new_booking"
    recipient = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="staff_notifications")
    kind = models.CharField(max_length=30, default=KIND_NEW_BOOKING)
    booking_request = models.ForeignKey(BookingRequest, null=True, blank=True, on_delete=models.CASCADE, related_name="notifications")
    message = models.CharField(max_length=300)
    is_read = models.BooleanField(default=False, db_index=True)
    read_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["recipient", "kind", "booking_request"], name="notif_unique_per_request"),
        ]
