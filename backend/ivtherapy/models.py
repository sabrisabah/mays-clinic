from django.conf import settings
from django.db import models

from clinic.models import Patient

# الخدمات الوريدية (المفتاح ثابت، والاسم للعرض).
IV_SERVICES = [
    ("iron_infusion", "Iron Infusion", "العلاج الوريدي لنقص الحديد"),
    ("energy_boost", "Energy Boost", "دعم الطاقة والنشاط"),
    ("immune_boost", "Immune Boost", "الدعم الغذائي للمناعة"),
    ("hair_nail_skin", "Hair, Nail & Skin", "العناية بصحة الشعر والأظافر والبشرة"),
    ("panthenol", "Panthenol (Vitamin B5)", "فيتامين B5 الوريدي"),
    ("myers_cocktail", "Myers’ Cocktail", "مجموعة الفيتامينات والمعادن المتعددة"),
    ("dopamine_booster", "Dopamine Booster", "الدعم الغذائي للجهاز العصبي"),
    ("skin_radiance", "Skin Radiance", "العناية بصحة البشرة ونضارتها"),
    ("nad_drip", "NAD+ Drip", "العناية بالصحة الخلوية"),
    ("anti_aging", "Anti-Aging Drip", "العناية الصحية المرتبطة بالتقدم في العمر"),
    ("weight_loss", "Weight Loss Drip", "الدعم الغذائي لبرامج إدارة الوزن"),
    ("fertility_libido", "Fertility & Libido", "تركيبة مخصصة للصحة الإنجابية"),
    ("jet_fuel", "Jet Fuel", "تركيبة مخصصة للنشاط والتعافي"),
    ("edta_chelation", "EDTA Chelation", ""),
]
SERVICE_KEYS = [k for k, _, _ in IV_SERVICES]
IRON_KEY = "iron_infusion"


class IVSession(models.Model):
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="iv_sessions")
    session_date = models.DateField()
    services = models.JSONField(default=list)
    iron_type = models.CharField(max_length=200, blank=True)  # نوع الحديد المستخدم
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-session_date", "-id"]


class IVLog(models.Model):
    """سجل تاريخي لكل إدخال/تعديل/حذف، يبقى حتى بعد حذف الجلسة."""
    ACTIONS = [("create", "إدخال"), ("update", "تعديل"), ("delete", "حذف")]
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="iv_logs")
    session_id = models.IntegerField(null=True, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    actor_role = models.CharField(max_length=20, blank=True)
    action = models.CharField(max_length=10, choices=ACTIONS)
    session_date = models.DateField(null=True, blank=True)
    services = models.JSONField(default=list)
    added = models.JSONField(default=list)      # خدمات أُضيفت (عند التعديل)
    removed = models.JSONField(default=list)    # خدمات أُزيلت (عند التعديل)
    iron_type = models.CharField(max_length=200, blank=True)  # للطبيبة فقط
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]
