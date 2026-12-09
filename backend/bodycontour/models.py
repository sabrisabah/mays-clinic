from django.conf import settings
from django.db import models, transaction
from django.db.models import Max

from clinic.models import Patient

# مفاتيح القياسات المتاحة (كلها بالسنتيمتر عدا الوزن بالكيلوغرام).
MEASURE_LABELS = {
    "weight": "الوزن (كغم)",
    "waist": "محيط الخصر",
    "abdomen_navel": "محيط البطن عند السرة",
    "lower_abdomen": "محيط أسفل البطن",
    "hips": "محيط الأرداف",
    "thigh_right": "محيط الفخذ الأيمن",
    "thigh_left": "محيط الفخذ الأيسر",
    "arm_right": "محيط الذراع الأيمن",
    "arm_left": "محيط الذراع الأيسر",
}
MEASURE_ORDER = list(MEASURE_LABELS)

# المناطق القابلة للاختيار، وما يظهر لكل منطقة من القياسات (الوزن يظهر دائماً).
AREA_LABELS = {
    "abdomen": "البطن",
    "waist": "الخصر",
    "arms": "الذراعان",
    "thighs": "الفخذان",
    "back": "الظهر",
    "buttocks": "الأرداف",
}
AREA_MEASURES = {
    "abdomen": ["abdomen_navel", "lower_abdomen"],
    "waist": ["waist"],
    "arms": ["arm_right", "arm_left"],
    "thighs": ["thigh_right", "thigh_left"],
    "back": [],
    "buttocks": ["hips"],
}


def allowed_measures(areas):
    """الوزن دائماً + قياسات المناطق المختارة فقط، بترتيب ثابت."""
    keys = {"weight"}
    for a in areas or []:
        keys.update(AREA_MEASURES.get(a, []))
    return [k for k in MEASURE_ORDER if k in keys]


class Device(models.Model):
    """جهاز مستخدم في الجلسات. التعطيل لا يحذف شيئاً: الجلسات السابقة
    تبقى مرتبطة بالجهاز (وباسمه المحفوظ داخل كل جلسة)."""
    name = models.CharField("اسم الجهاز", max_length=120, unique=True)
    description = models.CharField("وصف", max_length=255, blank=True, default="")
    default_energy_unit = models.CharField(
        "وحدة الطاقة الافتراضية", max_length=30, blank=True, default="",
        help_text="مثال: J/cm² أو W أو % أو مستوى")
    is_active = models.BooleanField("فعّال", default=True)
    sort_order = models.PositiveIntegerField("الترتيب", default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "جهاز"
        verbose_name_plural = "الأجهزة"

    def __str__(self):
        return self.name


class DeviceSettingField(models.Model):
    """حقل إعدادات خاص بجهاز معيّن، يُدار من لوحة Django (داخل صفحة الجهاز).
    قيم الجلسات تُحفظ كنسخة (label/unit/value) فلا يتأثر السجل بتعديل الحقل."""
    TEXT, NUMBER, CHOICE = "text", "number", "choice"
    TYPE_CHOICES = [(TEXT, "نص"), (NUMBER, "رقم"), (CHOICE, "اختيار من قائمة")]

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name="setting_fields")
    label = models.CharField("اسم الحقل", max_length=100)
    field_type = models.CharField("النوع", max_length=10, choices=TYPE_CHOICES, default=TEXT)
    unit = models.CharField("الوحدة", max_length=30, blank=True, default="")
    choices_text = models.TextField("الخيارات", blank=True, default="", help_text="خيار في كل سطر (للنوع «اختيار من قائمة» فقط)")
    is_required = models.BooleanField("إلزامي", default=False)
    is_active = models.BooleanField("فعّال", default=True)
    sort_order = models.PositiveIntegerField("الترتيب", default=0)

    class Meta:
        ordering = ["sort_order", "id"]
        verbose_name = "حقل إعدادات"
        verbose_name_plural = "حقول إعدادات الجهاز"

    def choices_list(self):
        return [c.strip() for c in self.choices_text.splitlines() if c.strip()]

    def __str__(self):
        return f"{self.device.name} — {self.label}"


class ContourPlan(models.Model):
    """خطة الجلسات + التقييم الطبي العام للمريض (سجل واحد لكل مريض)."""
    patient = models.OneToOneField(Patient, on_delete=models.CASCADE, related_name="contour_plan")
    planned_sessions = models.PositiveIntegerField("عدد الجلسات المقررة", default=0)
    next_session_at = models.DateTimeField("موعد الجلسة القادمة", null=True, blank=True)
    assessment = models.TextField("تقييم الحالة", blank=True, default="")
    contraindications = models.TextField("موانع الإجراء", blank=True, default="")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "خطة جلسات"
        verbose_name_plural = "خطط الجلسات"

    def __str__(self):
        return f"خطة {self.patient.file_number}"


class ContourSession(models.Model):
    SCHEDULED, COMPLETED, CANCELLED, NO_SHOW = "scheduled", "completed", "cancelled", "no_show"
    STATUS_CHOICES = [
        (SCHEDULED, "مجدولة"), (COMPLETED, "مكتملة"), (CANCELLED, "ملغاة"), (NO_SHOW, "لم يحضر"),
    ]
    FAT_BREAKING, SKIN_TIGHTENING, SCULPTING, COMBINED = "fat_breaking", "skin_tightening", "sculpting", "combined"
    PROCEDURE_CHOICES = [
        (FAT_BREAKING, "تكسير الدهون"), (SKIN_TIGHTENING, "شد الجلد"),
        (SCULPTING, "نحت القوام"), (COMBINED, "إجراء مشترك"),
    ]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="contour_sessions")
    session_number = models.PositiveIntegerField("رقم الجلسة")
    session_date = models.DateField("تاريخ الجلسة")
    session_time = models.TimeField("وقت الجلسة", null=True, blank=True)
    status = models.CharField("الحالة", max_length=12, choices=STATUS_CHOICES, default=COMPLETED)

    device = models.ForeignKey(Device, null=True, blank=True, on_delete=models.PROTECT, related_name="sessions")
    device_name = models.CharField("اسم الجهاز (نسخة)", max_length=120, blank=True, default="")
    procedure_type = models.CharField("نوع الإجراء", max_length=20, choices=PROCEDURE_CHOICES, default=FAT_BREAKING)
    areas = models.JSONField("المناطق المعالجة", default=list, blank=True)
    duration_minutes = models.PositiveIntegerField("مدة الجلسة (دقيقة)", null=True, blank=True)
    energy_value = models.FloatField("الطاقة المستخدمة", null=True, blank=True)
    energy_unit = models.CharField("وحدة الطاقة", max_length=30, blank=True, default="")
    device_settings = models.JSONField("إعدادات الجهاز", default=list, blank=True)
    notes = models.TextField("ملاحظات الجلسة", blank=True, default="")

    measures_before = models.JSONField("القياسات قبل", default=dict, blank=True)
    measures_after = models.JSONField("القياسات بعد", default=dict, blank=True)

    doctor_notes = models.TextField("ملاحظات الطبيبة", blank=True, default="")
    patient_response = models.TextField("استجابة المريض", blank=True, default="")
    side_effects = models.TextField("الأعراض الجانبية", blank=True, default="")

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["session_number"]
        unique_together = [("patient", "session_number")]
        verbose_name = "جلسة"
        verbose_name_plural = "الجلسات"

    def __str__(self):
        return f"{self.patient.file_number} — جلسة {self.session_number}"

    @classmethod
    def next_number(cls, patient):
        """رقم متسلسل لكل مريض. يُستدعى داخل transaction.atomic عند الحفظ."""
        last = cls.objects.filter(patient=patient).aggregate(m=Max("session_number"))["m"] or 0
        return last + 1


class SessionAuditLog(models.Model):
    """سجل عمليات القسم (إضافة/تعديل/حذف). يُضاف فقط ولا يُعدَّل من الـ API."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="contour_audit")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    action = models.CharField(max_length=40)
    session_number = models.PositiveIntegerField(null=True, blank=True)
    detail = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "سجل عملية"
        verbose_name_plural = "سجل العمليات"
