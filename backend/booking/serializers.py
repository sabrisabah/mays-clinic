from datetime import timedelta

from rest_framework import serializers

from .models import BookingRequest
from .services import GOVERNORATES, baghdad_today, normalize_iraqi_phone, to_latin_digits, clinic_wallclock

MAX_DAYS_AHEAD = 365


class _LatinDigitsMixin:
    def to_internal_value(self, data):
        return super().to_internal_value(to_latin_digits(data))


class LatinIntegerField(_LatinDigitsMixin, serializers.IntegerField):
    pass


class LatinDateField(_LatinDigitsMixin, serializers.DateField):
    pass


class BookingSubmitSerializer(serializers.Serializer):
    idempotency_key = serializers.RegexField(r"^[A-Za-z0-9-]{16,64}$", error_messages={"invalid": "معرّف الطلب غير صالح، أعد تحميل الصفحة"})
    form_token = serializers.CharField(max_length=200)
    full_name = serializers.CharField(max_length=120, min_length=3, error_messages={
        "blank": "الاسم الكامل مطلوب", "min_length": "الرجاء إدخال الاسم الكامل", "required": "الاسم الكامل مطلوب"})
    age = LatinIntegerField(min_value=1, max_value=110, error_messages={
        "invalid": "العمر يجب أن يكون رقماً", "min_value": "العمر غير صحيح", "max_value": "العمر غير صحيح", "required": "العمر مطلوب"})
    phone = serializers.CharField(max_length=40, error_messages={"blank": "رقم الهاتف مطلوب", "required": "رقم الهاتف مطلوب"})
    governorate = serializers.ChoiceField(choices=GOVERNORATES, error_messages={"invalid_choice": "اختر المحافظة", "required": "المحافظة مطلوبة"})
    area = serializers.CharField(max_length=120, min_length=2, error_messages={"blank": "المنطقة مطلوبة", "required": "المنطقة مطلوبة"})
    requested_date = LatinDateField(error_messages={"invalid": "التاريخ غير صحيح", "required": "تاريخ الحجز مطلوب"})
    visit_type = serializers.ChoiceField(choices=[c[0] for c in BookingRequest.VISIT_CHOICES], error_messages={
        "invalid_choice": "اختر نوع الزيارة", "required": "اختر نوع الزيارة"})
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    consent = serializers.BooleanField()
    website = serializers.CharField(required=False, allow_blank=True, default="")  # honeypot

    def validate_full_name(self, v):
        v = " ".join(v.split())
        if any(ch.isdigit() for ch in to_latin_digits(v)):
            raise serializers.ValidationError("الاسم لا يجب أن يحتوي أرقاماً")
        if len(v.split(" ")) < 2:
            raise serializers.ValidationError("الرجاء إدخال الاسم الكامل (الاسم واسم الأب على الأقل)")
        return v

    def validate_area(self, v):
        return " ".join(v.split())

    def validate_notes(self, v):
        return v.strip()

    def validate_phone(self, v):
        normalized = normalize_iraqi_phone(v)
        if not normalized:
            raise serializers.ValidationError("رقم الهاتف غير صحيح. مثال: 07701234567")
        return normalized

    def validate_requested_date(self, v):
        today = baghdad_today()
        if v < today:
            raise serializers.ValidationError("لا يمكن اختيار تاريخ سابق")
        if v > today + timedelta(days=MAX_DAYS_AHEAD):
            raise serializers.ValidationError("التاريخ بعيد جداً، اختر تاريخاً خلال سنة")
        return v

    def validate_consent(self, v):
        if not v:
            raise serializers.ValidationError("يجب الموافقة على حفظ بيانات الطلب والتواصل بخصوص الموعد")
        return v


def _user_name(u):
    return u.full_name if u else None


def _appt_parts(obj):
    wc = clinic_wallclock(obj.appointment_at)
    return (wc.date().isoformat(), wc.strftime("%H:%M")) if wc else (None, None)


class BookingListItemSerializer(serializers.ModelSerializer):
    visit_type_label = serializers.CharField(source="get_visit_type_display")
    status_label = serializers.CharField(source="get_status_display")
    payment_status_label = serializers.CharField(source="get_payment_status_display")
    has_proof = serializers.SerializerMethodField()

    class Meta:
        model = BookingRequest
        fields = ["id", "tracking_code", "full_name", "phone", "requested_date", "visit_type", "visit_type_label",
                  "status", "status_label", "payment_status", "payment_status_label", "has_proof", "created_at"]

    def get_has_proof(self, obj):
        return bool(obj.payment_proof)


class BookingDetailSerializer(BookingListItemSerializer):
    reviewed_by = serializers.SerializerMethodField()
    payment_verified_by = serializers.SerializerMethodField()
    confirmed_by = serializers.SerializerMethodField()
    cancelled_by = serializers.SerializerMethodField()
    patient = serializers.SerializerMethodField()
    appointment_date = serializers.SerializerMethodField()
    appointment_time = serializers.SerializerMethodField()
    events = serializers.SerializerMethodField()

    class Meta(BookingListItemSerializer.Meta):
        fields = BookingListItemSerializer.Meta.fields + [
            "age", "phone_raw", "governorate", "area", "notes", "consent_given", "consent_at", "fee_iqd",
            "payment_proof_uploaded_at", "payment_verified_by", "payment_verified_at",
            "reviewed_by", "reviewed_at", "patient", "appointment_date", "appointment_time",
            "confirmed_by", "confirmed_at", "cancelled_by", "cancelled_at", "cancel_reason",
            "source", "updated_at", "events",
        ]

    def get_reviewed_by(self, o): return _user_name(o.reviewed_by)
    def get_payment_verified_by(self, o): return _user_name(o.payment_verified_by)
    def get_confirmed_by(self, o): return _user_name(o.confirmed_by)
    def get_cancelled_by(self, o): return _user_name(o.cancelled_by)
    def get_appointment_date(self, o): return _appt_parts(o)[0]
    def get_appointment_time(self, o): return _appt_parts(o)[1]

    def get_patient(self, o):
        p = o.patient
        if not p:
            return None
        return {"patient_id": p.id, "full_name": p.user.full_name, "file_number": p.file_number, "phone": p.user.phone}

    def get_events(self, o):
        return [{"action": e.action, "detail": e.detail, "actor": _user_name(e.actor), "created_at": e.created_at}
                for e in o.events.select_related("actor").all()]


class StaffEditSerializer(serializers.Serializer):
    full_name = serializers.CharField(max_length=120, min_length=3, required=False)
    age = LatinIntegerField(min_value=1, max_value=110, required=False)
    phone = serializers.CharField(max_length=40, required=False)
    governorate = serializers.ChoiceField(choices=GOVERNORATES, required=False)
    area = serializers.CharField(max_length=120, required=False)
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True)

    def validate_phone(self, v):
        n = normalize_iraqi_phone(v)
        if not n:
            raise serializers.ValidationError("رقم الهاتف غير صحيح")
        return n


class ConfirmSerializer(serializers.Serializer):
    date = LatinDateField()
    time = serializers.TimeField()
    allow_overlap = serializers.BooleanField(required=False, default=False)

    def validate_date(self, v):
        if v < baghdad_today():
            raise serializers.ValidationError("لا يمكن تحديد موعد في تاريخ سابق")
        return v


class SettingsSerializer(serializers.Serializer):
    online_fee_iqd = serializers.IntegerField(min_value=0, max_value=10_000_000)
    card_number = serializers.RegexField(r"^[0-9 ]{4,40}$", error_messages={"invalid": "رقم البطاقة يجب أن يحتوي أرقاماً فقط"})
    appointment_minutes = serializers.IntegerField(min_value=5, max_value=240)
