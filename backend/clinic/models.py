from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.utils import timezone


class UserManager(BaseUserManager):
    def create_user(self, email, password=None, **extra_fields):
        if not email:
            raise ValueError("البريد الإلكتروني مطلوب")
        email = self.normalize_email(email)
        extra_fields.setdefault("full_name", extra_fields.get("full_name", ""))
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("role", "doctor")
        extra_fields.setdefault("full_name", extra_fields.get("full_name", "Admin"))
        return self.create_user(email, password, **extra_fields)


class User(AbstractUser):
    ROLE_CHOICES = (("patient", "patient"), ("doctor", "doctor"), ("secretary", "secretary"))

    username = None
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(max_length=30, unique=True, null=True, blank=True)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default="patient")
    # Uploaded from /admin only (see UserAdmin) — shown as a small avatar
    # next to the user's name in the topbar across the app.
    profile_photo = models.ImageField(upload_to="profile_photos/", null=True, blank=True)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = ["full_name"]

    objects = UserManager()

    def __str__(self):
        return f"{self.full_name} ({self.role})"


class Patient(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="patient")
    file_number = models.CharField(max_length=20, unique=True)
    # رقم البطاقة الموحدة — digits only. Required for every NEW registration
    # (RegisterSerializer); blank only for patients registered before this
    # field existed. Uniqueness is enforced in the serializers (not a DB
    # constraint) so those older blank rows don't collide.
    national_id = models.CharField(max_length=20, blank=True, default="", db_index=True)
    # Name split into three parts: الاسم / اسم الأب / اسم الجد
    name_first = models.CharField(max_length=50, blank=True, default="")
    name_father = models.CharField(max_length=50, blank=True, default="")
    name_grandfather = models.CharField(max_length=50, blank=True, default="")
    address = models.CharField(max_length=255, blank=True, default="")
    age = models.IntegerField(default=0)
    gender = models.CharField(max_length=10, blank=True, default="")
    occupation = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    # Set the first time a doctor (not secretary) opens this patient's file.
    # From that moment on, the treatment-goal section of the assessment
    # (goal_type/current_weight/target_weight/goal_duration) locks against
    # secretary edits — the case has moved from front-desk intake to the
    # doctor's clinical care, so only the doctor may change the goal.
    doctor_first_opened_at = models.DateTimeField(null=True, blank=True)

    # Used by the WhatsApp Reminder Center to auto-select the matching
    # ReminderTemplate language when a secretary picks this patient — she
    # can still override it per-message if needed.
    LANGUAGE_CHOICES = [("ar", "العربية"), ("en", "English"), ("ckb", "کوردیی ناوەندی")]
    preferred_language = models.CharField(max_length=5, choices=LANGUAGE_CHOICES, default="ar")

    # Secretary's consolidated "ملف المتابعة" tab (§ موعد المتابعة القادمة) —
    # a distinct field from Assessment.visit_date/appointment_booked (the
    # main appointment-booking mechanism), set directly by the secretary
    # as a simple next-follow-up-date note.
    next_followup_date = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return f"{self.file_number} - {self.user.full_name}"


class Assessment(models.Model):
    """Page 1 + dietary/goal sections of page 2 of the clinic form."""
    patient = models.OneToOneField(Patient, on_delete=models.CASCADE, related_name="assessment")
    visit_date = models.DateTimeField(default=timezone.now)
    # Whether the patient has checked in / arrived for the visit_date above.
    # Reset to False whenever the appointment is (re)scheduled; set to True
    # when a doctor/secretary marks the patient as arrived. Powers the
    # front-desk "patient hasn't arrived" red alert.
    checked_in = models.BooleanField(default=False)
    # True once a doctor/secretary has explicitly (re)booked this patient's
    # visit_date via the appointment-scheduling endpoint — stays False for
    # the default visit_date set automatically at registration. Lets the
    # secretary dashboard's "متابعة المراجعين" box show only patients with a
    # real follow-up booking, not every patient's original registration date.
    appointment_booked = models.BooleanField(default=False)
    # Timestamp of the moment appointment_booked was last set True — lets the
    # doctor dashboard's period stats (week/month/year) count how many
    # bookings were actually MADE within a window, separate from visit_date
    # (which is WHEN the visit is scheduled to happen).
    appointment_booked_at = models.DateTimeField(null=True, blank=True)

    # Anthropometrics
    weight = models.FloatField(default=0)
    height = models.FloatField(default=0, help_text="بالمتر، مثال: 1.70")
    bmi = models.FloatField(default=0)
    bmi_class = models.CharField(max_length=40, blank=True, default="")
    waist = models.FloatField(default=0)
    hip = models.FloatField(default=0)
    whr = models.FloatField(default=0)
    whr_class = models.CharField(max_length=20, blank=True, default="")

    # Medical history
    medical_history = models.JSONField(default=list, blank=True)
    medical_other = models.CharField(max_length=255, blank=True, default="")
    surgeries = models.CharField(max_length=255, blank=True, default="")
    food_allergy = models.CharField(max_length=255, blank=True, default="")
    digestive_issues = models.JSONField(default=list, blank=True)

    # Medications & supplements
    current_medications = models.CharField(max_length=255, blank=True, default="")
    weight_loss_meds = models.JSONField(default=list, blank=True)
    weight_loss_meds_other = models.CharField(max_length=255, blank=True, default="")
    supplements = models.CharField(max_length=255, blank=True, default="")

    # Lifestyle
    activity_level = models.CharField(
        max_length=20, blank=True, default="",
        help_text="يُحسب تلقائياً من عدد أيام الرياضة الأسبوعية، وليس إدخالاً يدوياً",
    )
    sport_type = models.CharField(max_length=100, blank=True, default="")
    sport_days_per_week = models.IntegerField(default=0)
    sleep_hours = models.FloatField(default=0)
    sleep_quality = models.CharField(max_length=20, blank=True, default="")
    stress_level = models.CharField(max_length=20, blank=True, default="")

    # Quick clinical assessment
    appetite = models.CharField(max_length=20, blank=True, default="")
    night_hunger = models.BooleanField(default=False)
    sugar_craving = models.BooleanField(default=False)
    insulin_resistance = models.BooleanField(default=False)
    hormonal_symptoms = models.BooleanField(default=False)

    # Dietary history
    meals_per_day = models.IntegerField(default=0)
    snack = models.BooleanField(default=False)
    eating_type = models.CharField(max_length=20, blank=True, default="")
    favorite_foods = models.CharField(max_length=255, blank=True, default="")
    disliked_foods = models.CharField(max_length=255, blank=True, default="")
    water_liters = models.FloatField(default=0)
    coffee_per_day = models.IntegerField(default=0)
    sugar_intake = models.CharField(max_length=20, blank=True, default="")

    # Treatment goal
    goal_type = models.CharField(max_length=30, blank=True, default="")
    current_weight = models.FloatField(default=0)
    target_weight = models.FloatField(default=0)
    goal_duration = models.CharField(max_length=50, blank=True, default="")

    # Once the patient submits the form once, it locks — the patient can no
    # longer edit it themselves; only a doctor can make further changes.
    is_submitted = models.BooleanField(default=False)

    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"استمارة تقييم - {self.patient.file_number} - {self.patient.user.full_name}"


class Food(models.Model):
    """Growing food reference library the clinic builds up over time (there's
    no bundled nutrition database — doctors add items as needed, same
    approach as the custom-medication picker). Nutrition values are stored
    PER ONE `unit` (e.g. per 1 gram, or per 1 piece if unit='قطعة'), so a
    meal item's totals are simply value_per_unit × quantity."""
    UNIT_CHOICES = [
        ("غم", "غم"), ("مل", "مل"), ("قطعة", "قطعة"),
        ("كوب", "كوب"), ("ملعقة كبيرة", "ملعقة كبيرة"), ("ملعقة صغيرة", "ملعقة صغيرة"),
    ]
    CATEGORY_CHOICES = [
        ("فطور عراقي", "فطور عراقي"), ("غداء عراقي", "غداء عراقي"),
        ("خبز", "خبز"), ("بيض", "بيض"), ("ألبان", "ألبان"),
        ("بقوليات", "بقوليات"), ("خضروات", "خضروات"), ("فواكه", "فواكه"),
        ("إضافات", "إضافات"), ("مشروبات", "مشروبات"),
    ]
    name = models.CharField(max_length=200, unique=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, blank=True, default="")
    unit = models.CharField(max_length=20, choices=UNIT_CHOICES, default="غم")
    calories_per_unit = models.FloatField(default=0)
    protein_per_unit = models.FloatField(default=0)
    carbs_per_unit = models.FloatField(default=0)
    fat_per_unit = models.FloatField(default=0)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="foods_added")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name} ({self.unit})"


class NutritionPlan(models.Model):
    """Physician-authored nutrition plan. Append-only/versioned like
    Prescription — approving a plan locks it (status=Active); any later
    change happens via 'Create Revised Version', which clones a new Draft
    (parent_plan points back to what it revises, version increments) rather
    than editing the approved record in place. At most one plan per patient
    should be Active at a time (enforced in the approve view, not the DB)."""
    DRAFT, ACTIVE, ARCHIVED = "Draft", "Active", "Archived"
    STATUS_CHOICES = [(DRAFT, "مسودة"), (ACTIVE, "مفعّلة"), (ARCHIVED, "مؤرشفة")]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="nutrition_plans")
    name = models.CharField(max_length=150, blank=True, default="")
    start_date = models.DateField(null=True, blank=True)
    duration_value = models.PositiveIntegerField(null=True, blank=True)
    duration_unit = models.CharField(max_length=20, blank=True, default="")
    treatment_objective = models.CharField(max_length=255, blank=True, default="")
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=DRAFT)
    version = models.PositiveIntegerField(default=1)
    parent_plan = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="revisions")

    # Energy requirement — bmr/tdee are a snapshot computed from the
    # patient's data at save time (kept editable while Draft; effectively
    # frozen once Active since only Draft plans can be PUT).
    activity_level = models.CharField(max_length=20, blank=True, default="")
    bmr = models.FloatField(default=0)
    tdee = models.FloatField(default=0)
    calorie_target = models.FloatField(default=0)
    target_reason = models.TextField(blank=True, default="")

    # Macro targets (percent is the source of truth; grams are derived at
    # read time). protein_grams_override switches the UI/validation into the
    # "protein-first gram-based method" described in the spec.
    protein_pct = models.FloatField(default=0)
    carbs_pct = models.FloatField(default=0)
    fat_pct = models.FloatField(default=0)
    protein_grams_override = models.FloatField(null=True, blank=True)

    # Clinical safeguards — ticking any of these (or the patient being under
    # 18, checked from Patient.age) blocks the automatic adult calorie
    # target suggestion and requires special_pathway_notes before approval.
    is_pregnant = models.BooleanField(default=False)
    is_lactating = models.BooleanField(default=False)
    eating_disorder_risk = models.BooleanField(default=False)
    medically_unstable = models.BooleanField(default=False)
    special_pathway_notes = models.TextField(blank=True, default="")

    plan_notes = models.TextField(blank=True, default="", help_text="ملاحظات للطبيب فقط — لا تظهر للمريض")
    patient_notes = models.TextField(blank=True, default="", help_text="ملاحظات وتعليمات تظهر للمريض (ماء، نشاط، إلخ)")

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="nutrition_plans_authored")
    approved_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"خطة غذائية v{self.version} ({self.status}) - {self.patient.file_number} - {self.patient.user.full_name}"


class Meal(models.Model):
    MEAL_TYPES = [
        ("فطور", "فطور"), ("سناك1", "سناك 1"), ("غداء", "غداء"),
        ("سناك2", "سناك 2"), ("عشاء", "عشاء"),
    ]
    plan = models.ForeignKey(NutritionPlan, on_delete=models.CASCADE, related_name="meals")
    meal_type = models.CharField(max_length=20, choices=MEAL_TYPES)
    time = models.TimeField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)
    # Which day of a repeating cycle this meal belongs to (1-based). A
    # manually-built plan always has day_number=1 for all 5 of its fixed
    # meal-type rows (created once in views._create_plan_with_meals) — this
    # is unchanged, single-day behavior exactly like before this field
    # existed. Only the AI generator (ai-apply) ever writes day_number > 1,
    # to represent a rotating N-day cycle (N = min(7, plan duration in days))
    # that repeats for the plan's full stated duration — see
    # clinic/services/nutrition_ai/context.py's cycle_length_days. A plan
    # can therefore have up to 5 x 7 = 35 Meal rows instead of always 5.
    day_number = models.PositiveSmallIntegerField(default=1)

    class Meta:
        ordering = ["day_number", "order", "id"]

    def __str__(self):
        return f"{self.meal_type} - خطة #{self.plan_id} - يوم {self.day_number}"


class MealItem(models.Model):
    FOOD_STATE_CHOICES = [
        ("نيء", "نيء"), ("مطبوخ", "مطبوخ"), ("مشوي", "مشوي"), ("مسلوق", "مسلوق"),
        ("مقلي", "مقلي"), ("بالفرن", "بالفرن"),
        ("مصفّى", "مصفّى"), ("الحصة الصالحة للأكل", "الحصة الصالحة للأكل"),
    ]
    meal = models.ForeignKey(Meal, on_delete=models.CASCADE, related_name="items")
    food = models.ForeignKey(Food, null=True, blank=True, on_delete=models.SET_NULL, related_name="meal_items")
    custom_food_name = models.CharField(max_length=200, blank=True, default="")
    quantity = models.FloatField(default=0)
    unit = models.CharField(max_length=20, blank=True, default="غم")
    food_state = models.CharField(max_length=30, blank=True, default="")

    # Nutrition totals for THIS item at its quantity — auto-filled from
    # food.*_per_unit × quantity when a catalog food is picked, but always
    # editable/overridable (also how a custom/free-text item gets its values).
    calories = models.FloatField(default=0)
    protein = models.FloatField(default=0)
    carbs = models.FloatField(default=0)
    fat = models.FloatField(default=0)

    alternative_text = models.CharField(max_length=255, blank=True, default="")
    instructions = models.CharField(max_length=255, blank=True, default="")
    patient_visible = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    # True only for a سناك1/سناك2 item the system generated itself from
    # NutritionAISettings.default_snack*_food/calorie_pct (views._sync_auto_snack)
    # — its quantity is kept in sync with the plan's calorie_target every
    # time the plan is saved. The moment a doctor edits this item's food or
    # quantity herself (MealItemDetailView.put), it flips to False and is
    # never auto-touched again — from then on it's a completely ordinary,
    # manually-owned item. Always False for every other item (manually
    # added, or AI-generated).
    is_auto_snack = models.BooleanField(default=False)

    class Meta:
        ordering = ["order", "id"]

    def display_name(self):
        return self.food.name if self.food_id else self.custom_food_name

    def __str__(self):
        return f"{self.display_name()} - وجبة #{self.meal_id}"


class FollowUpRecord(models.Model):
    """Doctor's clinical follow-up file: insulin resistance value, lab
    results, prescribed diet, treatment/prescription, and next follow-up
    interval. Doctor-editable, patient-viewable (read-only)."""
    patient = models.OneToOneField(Patient, on_delete=models.CASCADE, related_name="followup")

    # التحاليل — قاموس {اسم التحليل: القيمة الرقمية}. مقاومة الانسولين
    # (HOMA-IR) أصبحت أحد عناصر هذا القاموس (وأيضاً تُسجَّل شهرياً ضمن
    # LabTestEntry) بدل حقل مستقل، لأنها تحليل يُعاد دورياً مثل بقية التحاليل.
    lab_results = models.JSONField(default=dict, blank=True)

    # 3. نظام غذائي
    diet_type = models.CharField(max_length=150, blank=True, default="")
    diet_details = models.TextField(blank=True, default="")
    diet_calories = models.FloatField(default=0)

    # 4/6. العلاج أو الوصفة الطبية — مقسّم إلى: إبر (قائمة ثابتة متعددة
    # الاختيار)، أدوية ومكملات غذائية (نص حر)، وجلسات تكسير الشحم (منفصلة).
    treatment_injections = models.JSONField(default=list, blank=True)
    treatment_medications = models.TextField(blank=True, default="")
    treatment_fat_burning_sessions = models.BooleanField(default=False)

    # 5. المتابعة بعد ___ يوم/أسبوع + الغرض من المتابعة (قائمة ثابتة متعددة
    # الاختيار: مونجارو، أوزمبك، نظام غذائي، حالة صحية).
    followup_interval_value = models.IntegerField(default=0)
    followup_interval_unit = models.CharField(max_length=10, blank=True, default="")
    followup_purpose = models.JSONField(default=list, blank=True)

    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"ملف متابعة - {self.patient.file_number} - {self.patient.user.full_name}"


class ProgressEntry(models.Model):
    """Patient follow-up tracking table."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="progress_entries")
    date = models.DateTimeField(auto_now_add=True)
    weight = models.FloatField(default=0)
    bmi = models.FloatField(default=0)
    notes = models.CharField(max_length=255, blank=True, default="")
    commitment = models.CharField(max_length=20, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"متابعة - {self.patient.file_number} - {self.patient.user.full_name} ({self.date:%Y-%m-%d})"


def parse_dose_mg(text):
    """First number (>= 0) in `text` (Arabic-Indic digits accepted), or None.
    0 is valid: it is the "cancel this dose" option."""
    import re
    table = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫،", "01234567890123456789..")
    m = re.search(r"\d+(?:\.\d+)?", (text or "").translate(table))
    return float(m.group()) if m else None


def catalog_doses(service_name, defaults):
    """Allowed doses (mg) for a weekly injection, read from the service
    catalog (/admin/clinic/service/): every ACTIVE variant of the service
    whose name holds a number is one allowed dose, so the clinic edits the
    list from Django admin. A variant of 0 mg is the "cancel the dose"
    option (reason required). If the service has no real (> 0) doses, the
    built-in `defaults` are used instead; 0 is only added when an active
    0-variant exists (or is part of `defaults`)."""
    service = Service.objects.filter(name=service_name, is_active=True).first()
    found = set()
    if service:
        for v in service.variants.filter(is_active=True):
            d = parse_dose_mg(v.name)
            if d is not None:
                found.add(d)
    real = {d for d in found if d > 0}
    if real:
        return sorted(real | ({0.0} if 0.0 in found else set()))
    return sorted(set(float(d) for d in defaults) | ({0.0} if 0.0 in found else set()))


class MounjaroDose(models.Model):
    """Weekly Mounjaro dose tracking log — one row per clinic visit
    (weight + dose + date), building up until the patient reaches their
    target weight. Doctor-entered, patient-viewable (read-only)."""
    DOSE_CHOICES = [
        (2.5, "2.5 ملغم"),
        (5.0, "5 ملغم"),
        (7.5, "7.5 ملغم"),
        (10.0, "10 ملغم"),
        (12.5, "12.5 ملغم"),
        (15.0, "15 ملغم"),
    ]

    SERVICE_NAME = "جرعات مونجارو"

    @classmethod
    def allowed_doses(cls):
        return catalog_doses(cls.SERVICE_NAME, [c[0] for c in cls.DOSE_CHOICES])

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="mounjaro_doses")
    date = models.DateTimeField(auto_now_add=True)
    weight = models.FloatField(default=0)
    dose_mg = models.FloatField(default=0, choices=DOSE_CHOICES)
    notes = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        # Newest first — matches the dose log UI (frontend renders in
        # whatever order the API returns, see clinic/views.py::MounjaroDoseListView).
        ordering = ["-date"]

    def __str__(self):
        return f"مونجارو - {self.patient.file_number} - {self.patient.user.full_name} ({self.date:%Y-%m-%d})"


class MounjaroCorrectionLog(models.Model):
    """Doctor-only-visible audit trail for a secretary deleting/correcting a
    MounjaroDose entry (secretaries got write access to this log alongside
    doctors, but deletions by a secretary require a documented reason and
    leave a trace here — mirrors Invoice.last_correction_reason from the
    revenue module). Doctor deletions are NOT logged here — only a
    secretary's, since the point is oversight of staff other than the
    doctor. Snapshots the deleted row's data since the row itself is gone
    by the time this is read."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="mounjaro_corrections")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    original_date = models.DateTimeField()
    original_weight = models.FloatField()
    original_dose_mg = models.FloatField()
    reason = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)


class OzempicDose(models.Model):
    """Weekly Ozempic (semaglutide) dose tracking log — structurally an
    exact mirror of MounjaroDose (see that model's docstring), just for a
    different medication. Dose steps follow the standard Ozempic
    escalation schedule (0.25/0.5/1/2 mg); adjust DOSE_CHOICES + a
    migration if the clinic's actual protocol differs."""
    DOSE_CHOICES = [
        (0.25, "0.25 ملغم"),
        (0.5, "0.5 ملغم"),
        (1.0, "1 ملغم"),
        (2.0, "2 ملغم"),
    ]

    # The physical pen's fixed concentration (printed on the pen itself),
    # as distinct from `dose_mg` (the actual injected amount dialed in at
    # that visit — e.g. the 2mg/1.5mL pen can deliver either a 0.25mg or a
    # 0.5mg dose). Optional/informational — added per the clinic owner's
    # request to track which pen strength is in use from the secretary's
    # account, alongside the injected dose.
    PEN_2MG = "2/1.5"
    PEN_4MG = "4/3"
    PEN_8MG = "8/3"
    PEN_STRENGTH_CHOICES = [
        (PEN_2MG, "٢ ملغم / ١.٥ مل (لجرعة ٠.٢٥ أو ٠.٥ ملغم)"),
        (PEN_4MG, "٤ ملغم / ٣ مل (لجرعة ١ ملغم)"),
        (PEN_8MG, "٨ ملغم / ٣ مل (لجرعة ٢ ملغم)"),
    ]

    SERVICE_NAME = "جرعة أوزمبك"

    @classmethod
    def allowed_doses(cls):
        return catalog_doses(cls.SERVICE_NAME, [c[0] for c in cls.DOSE_CHOICES])

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="ozempic_doses")
    date = models.DateTimeField(auto_now_add=True)
    weight = models.FloatField(default=0)
    dose_mg = models.FloatField(default=0, choices=DOSE_CHOICES)
    pen_strength = models.CharField(max_length=10, choices=PEN_STRENGTH_CHOICES, blank=True, default="")
    notes = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        # Newest first — matches the dose log UI (frontend renders in
        # whatever order the API returns, see clinic/views.py::OzempicDoseListView).
        ordering = ["-date"]

    def __str__(self):
        return f"أوزمبك - {self.patient.file_number} - {self.patient.user.full_name} ({self.date:%Y-%m-%d})"


class OzempicCorrectionLog(models.Model):
    """Doctor-only-visible audit trail for a secretary deleting/correcting
    an OzempicDose entry — exact mirror of MounjaroCorrectionLog."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="ozempic_corrections")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    original_date = models.DateTimeField()
    original_weight = models.FloatField()
    original_dose_mg = models.FloatField()
    reason = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)


class RetatrutideDose(models.Model):
    """Weekly Retatrutide dose tracking log — same shape as OzempicDose /
    MounjaroDose; the allowed doses come from the service catalog (see allowed_doses)."""
    SERVICE_NAME = "جرعات ريتاتروتايد"
    DEFAULT_DOSES = [0.0, 2.0, 3.0, 4.0]

    @classmethod
    def allowed_doses(cls):
        return catalog_doses(cls.SERVICE_NAME, cls.DEFAULT_DOSES)

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="retatrutide_doses")
    date = models.DateTimeField(auto_now_add=True)
    weight = models.FloatField(default=0)
    dose_mg = models.FloatField(default=0)
    notes = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"ريتاتروتايد - {self.patient.file_number} - {self.patient.user.full_name} ({self.date:%Y-%m-%d})"


class RetatrutideCorrectionLog(models.Model):
    """Doctor-only-visible audit trail for a secretary deleting a
    RetatrutideDose entry — mirror of OzempicCorrectionLog."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="retatrutide_corrections")
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    original_date = models.DateTimeField()
    original_weight = models.FloatField()
    original_dose_mg = models.FloatField()
    reason = models.CharField(max_length=255)
    created_at = models.DateTimeField(auto_now_add=True)


class HealthStatusNote(models.Model):
    """Simple free-text health-status log for the secretary's consolidated
    "ملف المتابعة" tab (§ متابعة حالة صحية) — append-only, both doctor and
    secretary can add/view, nobody edits/deletes an existing entry (same
    create-only spirit as DoctorNote/ProgressEntry)."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="health_status_notes")
    note = models.TextField()
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"حالة صحية - {self.patient.file_number} ({self.created_at:%Y-%m-%d})"

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"تصحيح مونجارو - {self.patient.file_number} - {self.created_at:%Y-%m-%d}"


class LabTestEntry(models.Model):
    """Monthly lab-test tracking log — labs are repeated roughly every month,
    so each clinic visit gets its own dated row (like MounjaroDose/ProgressEntry)
    instead of a single overwritten snapshot. Doctor-only: not shown to the
    patient."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="lab_test_entries")
    date = models.DateTimeField(auto_now_add=True)
    lab_results = models.JSONField(default=dict, blank=True)
    other_notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"تحاليل - {self.patient.file_number} - {self.patient.user.full_name} ({self.date:%Y-%m-%d})"


class MedicationCategory(models.Model):
    """Drug/supplement classification (e.g. GLP-1, SGLT2, المكملات الغذائية),
    imported from the clinic's medications reference spreadsheet. `group`
    keeps the original spreadsheet section (e.g. "أدوية السمنة ومقاومة
    الإنسولين") for traceability/display, separate from `name` which is the
    actual selectable classification used to filter the medication list."""
    MEDICATION = "دواء"
    SUPPLEMENT = "مكمل غذائي"
    TYPE_CHOICES = [(MEDICATION, "دواء"), (SUPPLEMENT, "مكمل غذائي")]

    name = models.CharField(max_length=150)
    group = models.CharField(max_length=150, blank=True, default="")
    type = models.CharField(max_length=20, choices=TYPE_CHOICES, default=MEDICATION)
    is_active = models.BooleanField(default=True)

    class Meta:
        unique_together = [("name", "group")]
        ordering = ["group", "name"]

    def __str__(self):
        return f"{self.name} ({self.group})" if self.group else self.name


class Medication(models.Model):
    """A prescribable drug or supplement. `is_custom` marks a one-off entry
    typed in by a doctor for a specific patient (not yet part of the vetted
    catalog) — kept inactive/hidden from the shared picker until an admin
    reviews and activates it from /admin."""
    category = models.ForeignKey(
        MedicationCategory, on_delete=models.PROTECT, related_name="medications",
        null=True, blank=True,
    )
    name = models.CharField(max_length=200)
    generic_name = models.CharField(max_length=200, blank=True, default="")
    brand_name = models.CharField(max_length=200, blank=True, default="")
    medication_type = models.CharField(max_length=20, choices=MedicationCategory.TYPE_CHOICES, default=MedicationCategory.MEDICATION)
    dosage_form = models.CharField(max_length=100, blank=True, default="", help_text="مثال: أقراص، حقنة، شراب")
    is_custom = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="custom_medications")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class MedicationDose(models.Model):
    """One selectable dose/strength for a medication. Stored as text
    (dose_value) rather than a strict number because the source data mixes
    plain numbers (5, 10), combo-drug ratios (50/500), and non-numeric forms
    (sachets, tab, amp) — display_name is the ready-to-show label."""
    medication = models.ForeignKey(Medication, on_delete=models.CASCADE, related_name="doses")
    dose_value = models.CharField(max_length=50)
    dose_unit = models.CharField(max_length=20, blank=True, default="")
    display_name = models.CharField(max_length=100, blank=True, default="")
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["id"]

    def __str__(self):
        return self.display_name or f"{self.dose_value} {self.dose_unit}".strip()

    def save(self, *args, **kwargs):
        if not self.display_name:
            self.display_name = f"{self.dose_value} {self.dose_unit}".strip()
        super().save(*args, **kwargs)


class Prescription(models.Model):
    """One prescribing event ('visit') for a patient — like MounjaroDose /
    LabTestEntry / ProgressEntry, this is an append-only dated log, never
    overwritten, so the full treatment history stays intact. Holds one or
    more PrescriptionItem rows (the individual drugs/supplements given that
    visit)."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="prescriptions")
    prescription_date = models.DateTimeField(auto_now_add=True)
    general_notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="prescriptions_written")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-prescription_date"]

    def __str__(self):
        return f"وصفة طبية - {self.patient.file_number} - {self.patient.user.full_name} ({self.prescription_date:%Y-%m-%d})"


class PrescriptionItem(models.Model):
    ROUTE_CHOICES = [
        ("عن طريق الفم", "عن طريق الفم"), ("حقن", "حقن"),
        ("شراب", "شراب"), ("موضعي", "موضعي"), ("أخرى", "أخرى"),
    ]
    STATUS_CHOICES = [
        ("مستمر", "مستمر"), ("مكتمل", "مكتمل"),
        ("متوقف", "متوقف"), ("تم تغيير الجرعة", "تم تغيير الجرعة"),
    ]

    prescription = models.ForeignKey(Prescription, on_delete=models.CASCADE, related_name="items")
    medication = models.ForeignKey(Medication, null=True, blank=True, on_delete=models.SET_NULL, related_name="prescription_items")
    medication_dose = models.ForeignKey(MedicationDose, null=True, blank=True, on_delete=models.SET_NULL, related_name="prescription_items")
    # Used instead of medication/medication_dose when the doctor typed a
    # one-off entry not (yet) in the catalog.
    custom_medication_name = models.CharField(max_length=200, blank=True, default="")
    custom_dose = models.CharField(max_length=100, blank=True, default="")

    route = models.CharField(max_length=30, blank=True, default="")
    frequency = models.CharField(max_length=50, blank=True, default="")
    timing = models.CharField(max_length=50, blank=True, default="")
    duration_value = models.PositiveIntegerField(null=True, blank=True)
    duration_unit = models.CharField(max_length=20, blank=True, default="")
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    quantity = models.CharField(max_length=100, blank=True, default="")
    instructions = models.TextField(blank=True, default="")
    notes = models.TextField(blank=True, default="")
    treatment_status = models.CharField(max_length=30, choices=STATUS_CHOICES, default="مستمر")
    stop_reason = models.TextField(blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]

    def display_name(self):
        if self.medication_id:
            return self.medication.name
        return self.custom_medication_name

    def __str__(self):
        return f"{self.display_name()} - وصفة #{self.prescription_id}"


class Treatment(models.Model):
    """One entry in the printable treatments list (صفحة العلاجات). Managed
    from /admin; the doctor picks one or more of these for a patient and
    prints them inside the Rx box of the clinic's A5 prescription paper.
    `details` is the default instruction line printed under the name and
    can be edited per print on the page itself."""
    name = models.CharField("اسم العلاج", max_length=200)
    details = models.TextField("التفاصيل / طريقة الاستعمال", blank=True, default="")
    sort_order = models.PositiveIntegerField("الترتيب", default=0)
    is_active = models.BooleanField("فعّال", default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "name"]
        verbose_name = "علاج"
        verbose_name_plural = "العلاجات"

    def __str__(self):
        return self.name


class DoctorNote(models.Model):
    """Free-form doctor notes, doctor-only visibility."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="notes")
    note = models.TextField()
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"ملاحظة - {self.patient.file_number} - {self.patient.user.full_name} ({self.created_at:%Y-%m-%d})"


# ---------------- REVENUE / BILLING (نظام الإيرادات) ----------------
# Per the clinic's revenue spec: a growing "service directory" (دليل
# الخدمات) with editable prices, invoices built from line items that each
# freeze a copy of the price at the time they were added (so a later price
# change never rewrites a past invoice), a single-discount-per-invoice rule
# that requires a doctor's sign-off when a secretary applies it, and an
# append-only audit log for anything money-related.

class Service(models.Model):
    """One catalog entry (e.g. 'كشفية الطبيب', 'جلسة تذويب الدهون'). Services
    with has_variants=True (e.g. Mounjaro doses) are priced entirely through
    their ServiceVariant rows instead of `price`."""
    name = models.CharField(max_length=200, unique=True)
    category = models.CharField(max_length=100, blank=True, default="")
    price = models.PositiveIntegerField(default=0, help_text="بالدينار العراقي (IQD)")
    pricing_note = models.CharField(max_length=200, blank=True, default="", help_text="مثال: لكل جلسة، لكل إبرة")
    has_variants = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    price_updated_at = models.DateTimeField(auto_now_add=True)
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="services_added")
    created_at = models.DateTimeField(auto_now_add=True)

    # Seasonal/promotional offer: a temporary discounted price on this exact
    # service, toggled on/off by the doctor from دليل الخدمات — no auto
    # start/end date, manual activation only. `price` itself is untouched so
    # switching the offer off instantly restores the normal price.
    offer_price = models.PositiveIntegerField(null=True, blank=True, help_text="السعر أثناء العرض — فارغ يعني لا يوجد عرض")
    offer_active = models.BooleanField(default=False)

    class Meta:
        ordering = ["category", "name"]

    @property
    def effective_price(self):
        """The price to charge right now — the offer price while an offer
        is active and set, otherwise the normal price. Variants are priced
        independently and are out of scope for this (the doctor can just
        edit a variant's own price directly)."""
        if self.offer_active and self.offer_price is not None:
            return self.offer_price
        return self.price

    def __str__(self):
        return self.name


class ServiceVariant(models.Model):
    """A priced sub-option of a has_variants=True service — e.g. each
    Mounjaro dose strength is its own variant with its own price, editable
    independently without touching the other doses."""
    service = models.ForeignKey(Service, on_delete=models.CASCADE, related_name="variants")
    name = models.CharField(max_length=100)
    price = models.PositiveIntegerField(default=0)
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        unique_together = [("service", "name")]

    def __str__(self):
        return f"{self.service.name} - {self.name}"


class Invoice(models.Model):
    UNPAID, PARTIAL, PAID, CANCELLED, REFUNDED = "غير مدفوعة", "مدفوعة جزئيا", "مدفوعة", "ملغاة", "مستردة"
    PAYMENT_STATUS_CHOICES = [
        (UNPAID, "غير مدفوعة"), (PARTIAL, "مدفوعة جزئيا"), (PAID, "مدفوعة"),
        (CANCELLED, "ملغاة"), (REFUNDED, "مستردة"),
    ]
    PAYMENT_METHOD_CHOICES = [
        ("نقدا", "نقدا (Cash)"), ("ماستر كارد", "ماستر كارد (MasterCard)"), ("Qi Card", "Qi Card"),
        # Legacy value from before the 3-way split — kept only so invoices
        # recorded under it still save/display correctly; not offered as a
        # choice for new payments (see frontend select options).
        ("Master Qi Card", "Master Qi Card (قديم)"),
    ]
    DISCOUNT_REASON_CHOICES = [
        ("الأصدقاء", "الأصدقاء"), ("الأقارب", "الأقارب"), ("الطلبة", "الطلبة"),
        ("ذوو الإعاقة", "ذوو الإعاقة"), ("سبب مخصص", "سبب مخصص"),
    ]
    PERCENTAGE, FIXED = "percentage", "fixed"
    DISCOUNT_TYPE_CHOICES = [(PERCENTAGE, "نسبة مئوية"), (FIXED, "مبلغ ثابت")]

    invoice_number = models.PositiveIntegerField(unique=True, editable=False)
    patient = models.ForeignKey(Patient, on_delete=models.PROTECT, related_name="invoices")

    discount_type = models.CharField(max_length=10, choices=DISCOUNT_TYPE_CHOICES, default=PERCENTAGE)
    discount_pct = models.FloatField(default=0)
    discount_fixed_amount = models.PositiveIntegerField(default=0, help_text="يُستخدم فقط إذا كان discount_type = fixed")
    discount_reason_key = models.CharField(max_length=20, choices=DISCOUNT_REASON_CHOICES, blank=True, default="")
    discount_reason_custom = models.CharField(max_length=200, blank=True, default="")
    discount_entered_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="discounts_entered")
    discount_approved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="discounts_approved")

    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, blank=True, default="")
    amount_paid = models.FloatField(default=0)
    payment_status = models.CharField(max_length=20, choices=PAYMENT_STATUS_CHOICES, default=UNPAID)
    cancel_refund_reason = models.TextField(blank=True, default="")

    is_locked = models.BooleanField(default=False, help_text="يُقفل تلقائياً عند تسجيل الدفع الكامل")
    last_correction_reason = models.TextField(blank=True, default="")
    last_correction_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoice_corrections")
    # The doctor corrects a locked invoice immediately, without being asked
    # for a reason in the moment (clinic workflow: documenting *why* is the
    # secretary's job, done afterward). A correction is "pending" a reason
    # whenever last_correction_by is set but last_correction_reason is empty.
    correction_reason_recorded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoice_correction_reasons_recorded")

    notes = models.TextField(blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoices_created")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    whatsapp_sent_at = models.DateTimeField(null=True, blank=True, help_text="آخر مرة أُرسلت فيها الفاتورة إلكترونياً عبر واتساب")
    # Optional: the visit this invoice bills. Standalone invoices (some
    # services/treatments) leave it empty. Must be the same patient.
    visit = models.ForeignKey("ClinicVisit", null=True, blank=True, on_delete=models.SET_NULL, related_name="invoices")

    class Meta:
        ordering = ["-created_at"]

    def compute_discount(self, subtotal):
        """The one place that turns discount_type + its value into an IQD
        amount — every view/report/export calls this instead of
        re-deriving it, so a percentage vs. fixed-amount discount is never
        computed two different ways. Fixed amounts are capped to the
        subtotal so a total_due can never go negative."""
        if self.discount_type == self.FIXED:
            return min(self.discount_fixed_amount or 0, subtotal)
        return round(subtotal * (self.discount_pct or 0) / 100)

    def total_due(self):
        """Subtotal minus discount, computed fresh from the invoice's
        current items — the one source of truth other code reaches for
        instead of re-deriving subtotal/discount separately (see
        InvoiceActionView's record_payment action and
        views._recompute_payment_status).

        Deliberately queries InvoiceItem directly instead of
        self.items.all(): callers often hold an `invoice` that was fetched
        with prefetch_related("items") *before* an item was just
        added/removed/edited in the same request (see _invoice_or_404) —
        self.items.all() would then return that now-stale cached list
        instead of hitting the database again."""
        subtotal = sum(item.line_total() for item in InvoiceItem.objects.filter(invoice_id=self.pk))
        return subtotal - self.compute_discount(subtotal)

    def __str__(self):
        return f"فاتورة #{self.invoice_number} - {self.patient.user.full_name}"


class InvoiceItem(models.Model):
    """A single billed line. `item_name`/`unit_price` are a frozen snapshot
    taken when the item was added — Service/ServiceVariant are kept only as
    a soft reference for reporting, so renaming or repricing a service later
    never changes a past invoice."""
    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    service = models.ForeignKey(Service, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoice_items")
    service_variant = models.ForeignKey(ServiceVariant, null=True, blank=True, on_delete=models.SET_NULL, related_name="invoice_items")
    item_name = models.CharField(max_length=200)
    unit_price = models.PositiveIntegerField(default=0)
    quantity = models.PositiveIntegerField(default=1)
    is_free_followup = models.BooleanField(default=False)
    is_bundled = models.BooleanField(
        default=False,
        help_text="تمت إضافته تلقائياً كجزء من بند آخر (مثل النظام الغذائي مع الكشفية) — لا يُحذف بشكل منفرد",
    )
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]

    def line_total(self):
        return self.unit_price * self.quantity

    def __str__(self):
        return f"{self.item_name} x{self.quantity} - فاتورة #{self.invoice_id}"


class NutritionAIRequestLog(models.Model):
    """Audit trail for every "إنشاء خطة بالذكاء الاصطناعي" request — one row
    per ai-suggest call (status successful/failed) and one per ai-apply call
    (status applied). Deliberately stores NO raw prompt and NO patient-
    identifying free text (see clinic/services/nutrition_ai/context.py's
    docstring for what's excluded and why) — only technical/clinical
    metadata, so this table is safe to browse from /admin without exposing
    anything sensitive. Create-only, like AuditLogEntry/MounjaroCorrectionLog."""
    SUCCESSFUL, FAILED, APPLIED = "successful", "failed", "applied"
    STATUS_CHOICES = [(SUCCESSFUL, "نجح"), (FAILED, "فشل"), (APPLIED, "تم التطبيق")]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="nutrition_ai_requests")
    plan = models.ForeignKey(NutritionPlan, null=True, blank=True, on_delete=models.SET_NULL, related_name="ai_requests")
    doctor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="nutrition_ai_requests")

    provider = models.CharField(max_length=30, blank=True, default="")
    model = models.CharField(max_length=60, blank=True, default="")
    status = models.CharField(max_length=12, choices=STATUS_CHOICES)

    input_tokens = models.PositiveIntegerField(null=True, blank=True)
    output_tokens = models.PositiveIntegerField(null=True, blank=True)
    estimated_cost_usd = models.FloatField(null=True, blank=True)
    warning_count = models.PositiveIntegerField(default=0)

    # Short machine-readable label only (e.g. "timeout", "validation_failed",
    # "high_risk_pathway") — never a raw exception message or provider body.
    error_category = models.CharField(max_length=60, blank=True, default="")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "Nutrition AI request logs"

    def __str__(self):
        return f"AI {self.status} - {self.patient.file_number if self.patient_id else '?'} - {self.created_at:%Y-%m-%d %H:%M}"


class NutritionAISettings(models.Model):
    """Singleton row (always pk=1) letting the OpenAI API key be changed
    from /admin without touching Railway env vars or redeploying. Read via
    NutritionAISettings.get_solo() from
    clinic/services/nutrition_ai/openai_provider.py — if openai_api_key is
    blank here, the OPENAI_API_KEY environment variable is used instead, so
    nothing changes for a deployment that only sets the env var and never
    touches this table."""
    openai_api_key = models.CharField(
        max_length=255, blank=True, default="",
        help_text="مفتاح OpenAI API. اتركه فارغاً لاستخدام متغير البيئة OPENAI_API_KEY على الخادم بدلاً منه.",
    )

    # Fixed سناك1/سناك2 content applied automatically to every plan — NOT
    # generated by the AI at all (excluded from its allowed meal types in
    # services/nutrition_ai/schemas.py's AI_SELECTABLE_MEAL_TYPES). Doctor
    # request: snacks kept coming back inconsistent/problematic from AI
    # generation, so they're now a single clinic-wide default the doctor
    # sets once here (same food for every patient) — but the QUANTITY isn't
    # fixed; it's a percentage of that specific patient's own calorie_target
    # (e.g. 5% of a 2000-kcal plan vs. 5% of a 1500-kcal plan give different
    # quantities of the same food), recomputed by views._sync_auto_snack
    # every time the plan's calorie target is saved
    # (NutritionPlanDetailView.put) — see MealItem.is_auto_snack for how a
    # doctor's manual override of that item's quantity/food stops it from
    # being auto-updated again. Left blank (food=None or pct=None) means "no
    # default" — new plans get an empty سناك1/سناك2 row exactly like before
    # this feature existed.
    default_snack1_food = models.ForeignKey(
        Food, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="الصنف الافتراضي لوجبة سناك 1 — يُضاف تلقائياً لكل خطة جديدة. اتركه فارغاً لعدم إضافة أي شيء تلقائياً.",
    )
    default_snack1_calorie_pct = models.FloatField(
        null=True, blank=True,
        help_text="نسبة سناك 1 من مجموع السعرات اليومية المستهدفة للخطة (مثال: أدخل 5 لتعني 5%) — الكمية تُحسب تلقائياً لكل مريضة حسب هدفها الخاص.",
    )
    default_snack2_food = models.ForeignKey(
        Food, null=True, blank=True, on_delete=models.SET_NULL, related_name="+",
        help_text="الصنف الافتراضي لوجبة سناك 2 — يُضاف تلقائياً لكل خطة جديدة. اتركه فارغاً لعدم إضافة أي شيء تلقائياً.",
    )
    default_snack2_calorie_pct = models.FloatField(
        null=True, blank=True,
        help_text="نسبة سناك 2 من مجموع السعرات اليومية المستهدفة للخطة (مثال: أدخل 5 لتعني 5%) — الكمية تُحسب تلقائياً لكل مريضة حسب هدفها الخاص.",
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "إعدادات الذكاء الاصطناعي"
        verbose_name_plural = "إعدادات الذكاء الاصطناعي"

    def save(self, *args, **kwargs):
        self.pk = 1  # enforce singleton regardless of how it's constructed
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        pass  # singleton row is never actually deleted

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    def __str__(self):
        return "إعدادات الذكاء الاصطناعي (OpenAI)"


class AuditLogEntry(models.Model):
    """Append-only trail for anything money-related (invoice create/edit/
    cancel/refund, discounts, service price changes, locked-invoice
    corrections). Never exposed for update/delete via the API or admin."""
    actor = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=50)
    invoice = models.ForeignKey(Invoice, null=True, blank=True, on_delete=models.SET_NULL, related_name="audit_entries")
    detail = models.TextField(blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name_plural = "Audit log entries"

    def __str__(self):
        return f"{self.action} - {self.created_at:%Y-%m-%d %H:%M}"


class TreatmentRecord(models.Model):
    """One printed treatments sheet for a patient (من صفحة العلاجات). Saved
    automatically when the doctor/secretary prints with a patient selected,
    so the doctor can later open the patient's file and see everything that
    was prescribed ("تاريخ العلاجات"). `items` is a snapshot list of
    {name, count, time, interval, details} exactly as printed — a snapshot,
    not a FK, so later edits to the Treatment catalog never rewrite history."""
    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="treatment_records")
    rx_date = models.DateField("تاريخ الوصفة")
    items = models.JSONField("العلاجات", default=list, blank=True)
    extra_notes = models.TextField("ملاحظات إضافية", blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="treatment_records_written")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-rx_date", "-created_at"]
        verbose_name = "علاجات مطبوعة لمريض"
        verbose_name_plural = "تاريخ العلاجات"

    def __str__(self):
        return f"{self.patient.file_number} - {self.rx_date}"


class ClinicVisit(models.Model):
    """One appointment or attendance for one patient — the attendance
    record the dashboards count (design:
    docs/superpowers/specs/2026-12-14-clinic-attendance-design.md).

    Unlike Assessment (one row per patient, overwritten on every new
    booking), a patient gets a new row per visit, so history is kept.
    Write to it only through clinic/visits.py, which also keeps
    Assessment mirrored for the reminders and older screens.

    Time convention: `scheduled_at` follows booking.services.clinic_datetime
    (the Baghdad wall-clock time stored as if it were UTC, same as
    Assessment.visit_date); every *_at event timestamp below it is a real
    UTC instant (timezone.now()). clinic/visit_time.py converts both."""
    CONFIRMED, CHECKED_IN, IN_PROGRESS, COMPLETED = "confirmed", "checked_in", "in_progress", "completed"
    NO_SHOW, CANCELLED, RESCHEDULED, NEEDS_REVIEW = "no_show", "cancelled", "rescheduled", "needs_review"
    STATUS_CHOICES = [
        (CONFIRMED, "مؤكد"), (CHECKED_IN, "وصل"), (IN_PROGRESS, "قيد المعاينة"), (COMPLETED, "مكتملة"),
        (NO_SHOW, "لم يحضر"), (CANCELLED, "ملغى"), (RESCHEDULED, "مؤجل"), (NEEDS_REVIEW, "يحتاج مراجعة"),
    ]
    # Statuses that prove the patient actually attended.
    ATTENDED = (CHECKED_IN, IN_PROGRESS, COMPLETED)
    OPEN_ATTENDANCE = (CHECKED_IN, IN_PROGRESS)

    SOURCE_WEBSITE, SOURCE_MANUAL, SOURCE_WALK_IN, SOURCE_HISTORICAL = "website", "manual", "walk_in", "historical"
    SOURCE_CHOICES = [
        (SOURCE_WEBSITE, "حجز إلكتروني"), (SOURCE_MANUAL, "حجز من العيادة"),
        (SOURCE_WALK_IN, "بدون حجز"), (SOURCE_HISTORICAL, "بيانات سابقة"),
    ]
    TYPE_CLINIC, TYPE_ONLINE, TYPE_UNKNOWN = "clinic", "online", "unknown"
    TYPE_CHOICES = [(TYPE_CLINIC, "زيارة العيادة"), (TYPE_ONLINE, "أونلاين"), (TYPE_UNKNOWN, "غير معروف")]

    patient = models.ForeignKey(Patient, on_delete=models.CASCADE, related_name="visits")
    booking_request = models.ForeignKey("booking.BookingRequest", null=True, blank=True, on_delete=models.SET_NULL, related_name="visits")
    scheduled_at = models.DateTimeField(null=True, blank=True)
    visit_at = models.DateTimeField(null=True, blank=True)
    checked_in_at = models.DateTimeField(null=True, blank=True)
    checked_in_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    started_at = models.DateTimeField(null=True, blank=True)
    completed_at = models.DateTimeField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=CONFIRMED, db_index=True)
    source = models.CharField(max_length=20, choices=SOURCE_CHOICES, default=SOURCE_MANUAL)
    visit_type = models.CharField(max_length=10, choices=TYPE_CHOICES, default=TYPE_CLINIC)
    cancellation_reason = models.CharField(max_length=255, blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancelled_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    no_show_at = models.DateTimeField(null=True, blank=True)
    previous_visit = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="next_visits")
    # Latest reason given for a manual status correction (full trail in AuditLogEntry).
    status_note = models.CharField(max_length=255, blank=True, default="")
    created_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-scheduled_at", "-created_at"]
        verbose_name = "زيارة"
        verbose_name_plural = "الزيارات"
        constraints = [
            # One upcoming appointment per patient — the same rule the
            # reminders and Assessment mirror already assume.
            models.UniqueConstraint(fields=["patient"], condition=models.Q(status="confirmed"),
                                    name="visit_one_confirmed_per_patient"),
            # One open attendance per patient — stops a double "المريض وصل".
            models.UniqueConstraint(fields=["patient"], condition=models.Q(status__in=["checked_in", "in_progress"]),
                                    name="visit_one_open_attendance_per_patient"),
            # Per online booking: at most one upcoming appointment and at most
            # one attendance. Missed / unresolved / rescheduled / cancelled
            # visits are history, so a booking can be re-booked after them.
            models.UniqueConstraint(fields=["booking_request"],
                                    condition=models.Q(booking_request__isnull=False, status="confirmed"),
                                    name="visit_one_confirmed_per_booking"),
            models.UniqueConstraint(fields=["booking_request"],
                                    condition=models.Q(booking_request__isnull=False,
                                                       status__in=["checked_in", "in_progress", "completed"]),
                                    name="visit_one_attendance_per_booking"),
        ]
        indexes = [
            models.Index(fields=["status", "scheduled_at"], name="visit_status_sched_idx"),
            models.Index(fields=["status", "checked_in_at"], name="visit_status_checkin_idx"),
            models.Index(fields=["patient", "scheduled_at"], name="visit_patient_sched_idx"),
        ]

    def __str__(self):
        return f"{self.patient.file_number} - {self.get_status_display()}"


class PaymentTransaction(models.Model):
    """One payment received or refund paid out, with its own date — the
    ledger "collected revenue" is computed from. Invoice.amount_paid stays
    the cumulative figure the rest of the system uses; rows only exist for
    payments recorded after this ledger was introduced (no invented dates).
    Append-only: never edited or deleted through the API."""
    PAYMENT, REFUND = "payment", "refund"
    TYPE_CHOICES = [(PAYMENT, "دفعة"), (REFUND, "استرداد")]

    invoice = models.ForeignKey(Invoice, on_delete=models.PROTECT, related_name="transactions")
    amount = models.FloatField()
    transaction_type = models.CharField(max_length=10, choices=TYPE_CHOICES)
    payment_method = models.CharField(max_length=20, blank=True, default="")
    transaction_at = models.DateTimeField(default=timezone.now, db_index=True)
    recorded_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    # A retried / double-clicked payment submit with the same key is recorded once.
    idempotency_key = models.CharField(max_length=64, unique=True)
    note = models.CharField(max_length=255, blank=True, default="")

    class Meta:
        ordering = ["-transaction_at"]
        verbose_name = "عملية دفع"
        verbose_name_plural = "سجل عمليات الدفع"

    def __str__(self):
        return f"{self.get_transaction_type_display()} {self.amount} — فاتورة #{self.invoice.invoice_number}"
