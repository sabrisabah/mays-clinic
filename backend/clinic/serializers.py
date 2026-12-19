import datetime
from zoneinfo import ZoneInfo
from django.utils import timezone
from rest_framework import serializers

# The clinic's local time zone (the server itself runs in UTC). Used where a
# calendar date picked in the browser must be interpreted as the clinic's day.
CLINIC_TZ = ZoneInfo("Asia/Baghdad")
from .models import (
    User, Patient, Assessment, NutritionPlan, ProgressEntry, DoctorNote, FollowUpRecord, MounjaroDose,
    MounjaroCorrectionLog, OzempicDose, OzempicCorrectionLog, RetatrutideDose, RetatrutideCorrectionLog, HealthStatusNote, LabTestEntry,
    MedicationCategory, Medication, MedicationDose, Prescription, PrescriptionItem,
    Food, Meal, MealItem,
    Service, ServiceVariant, Invoice, InvoiceItem, AuditLogEntry,
)
from .utils import (
    compute_suggested_calories, macros_from_percentages, protein_first_breakdown,
    CALORIE_TARGET_DEVIATION_THRESHOLD_KCAL, PEDIATRIC_AGE_CUTOFF,
)


class RegisterSerializer(serializers.Serializer):
    """Public registration — always creates a PATIENT account, identified by
    phone number (not email). Doctor accounts are provisioned separately via
    Django admin / seed_doctor command and keep logging in with email."""
    # Optional at registration — the secretary may not have it on hand yet.
    # Still digits-only when given.
    national_id = serializers.RegexField(
        regex=r"^\d{1,20}$", max_length=20, required=False, allow_blank=True, default="",
        error_messages={"invalid": "رقم البطاقة الموحدة يجب أن يتكون من أرقام فقط"},
    )
    name_first = serializers.CharField(max_length=50)
    name_father = serializers.CharField(max_length=50)
    name_grandfather = serializers.CharField(max_length=50, required=False, allow_blank=True, default="")
    address = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    age = serializers.IntegerField(min_value=0, max_value=120)
    gender = serializers.ChoiceField(choices=["ذكر", "أنثى"])
    phone = serializers.CharField(max_length=30)
    occupation = serializers.CharField(max_length=150, required=False, allow_blank=True, default="")
    weight = serializers.FloatField(required=False, min_value=0, default=0)
    height = serializers.FloatField(required=False, min_value=0, default=0)
    # Optional circumferences in cm — saved straight into the patient's
    # assessment so they show (and stay editable) in the profile.
    waist = serializers.FloatField(required=False, min_value=0, default=0)
    hip = serializers.FloatField(required=False, min_value=0, default=0)
    visit_date = serializers.DateField()
    visit_time = serializers.TimeField(required=False, allow_null=True, default=None)
    # No `password` field: the account's PIN is generated server-side and
    # sent to the patient over WhatsApp — see clinic.views.RegisterView and
    # clinic.utils.generate_patient_password. The secretary never sets or
    # sees it, so it has nothing to submit here.

    def validate_national_id(self, value):
        value = value.strip()
        # Blank is allowed (not provided) — only check for a collision when
        # an actual number was given, otherwise every blank-national_id
        # patient after the first would wrongly look like a duplicate.
        if value and Patient.objects.filter(national_id=value).exists():
            raise serializers.ValidationError("رقم البطاقة الموحدة مسجّل مسبقاً لمريض آخر")
        return value

    def validate_phone(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("رقم الهاتف مطلوب")
        if User.objects.filter(phone=value).exists():
            raise serializers.ValidationError("رقم الهاتف مستخدم مسبقاً")
        return value

    def validate_visit_date(self, value):
        if value < datetime.date.today():
            raise serializers.ValidationError("تاريخ الزيارة يجب أن يكون اليوم أو تاريخاً مستقبلياً")
        return value


class LoginSerializer(serializers.Serializer):
    # Patients log in with their phone number; doctors log in with their email.
    identifier = serializers.CharField()
    password = serializers.CharField(write_only=True)


class MeSerializer(serializers.ModelSerializer):
    patient_id = serializers.SerializerMethodField()
    profile_photo_url = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = ["id", "email", "full_name", "phone", "role", "patient_id", "profile_photo_url"]

    def get_patient_id(self, obj):
        if obj.role == "patient" and hasattr(obj, "patient"):
            return obj.patient.id
        return None

    def get_profile_photo_url(self, obj):
        return obj.profile_photo.url if obj.profile_photo else None


class PatientListItemSerializer(serializers.Serializer):
    patient_id = serializers.IntegerField()
    full_name = serializers.CharField()
    age = serializers.IntegerField()
    gender = serializers.CharField()
    phone = serializers.CharField(allow_null=True, allow_blank=True)
    file_number = serializers.CharField()
    latest_weight = serializers.FloatField(allow_null=True)
    latest_bmi = serializers.FloatField(allow_null=True)
    last_visit = serializers.DateTimeField(allow_null=True)
    next_visit_at = serializers.DateTimeField(allow_null=True)
    checked_in = serializers.BooleanField()
    appointment_booked = serializers.BooleanField()
    goal_type = serializers.CharField(allow_blank=True)


class AppointmentUpdateSerializer(serializers.Serializer):
    """Doctor/secretary reschedule a patient's next visit date+time."""
    visit_date = serializers.DateField()
    visit_time = serializers.TimeField(required=False, allow_null=True, default=None)


class PatientProfileSerializer(serializers.Serializer):
    patient_id = serializers.IntegerField(source="id", read_only=True)
    full_name = serializers.CharField(source="user.full_name", read_only=True)
    national_id = serializers.CharField(allow_blank=True)
    name_first = serializers.CharField(allow_blank=True)
    name_father = serializers.CharField(allow_blank=True)
    name_grandfather = serializers.CharField(allow_blank=True)
    address = serializers.CharField(allow_blank=True)
    age = serializers.IntegerField()
    gender = serializers.CharField(allow_blank=True)
    phone = serializers.CharField(source="user.phone", allow_null=True, allow_blank=True)
    occupation = serializers.CharField(allow_blank=True)
    file_number = serializers.CharField(read_only=True)
    email = serializers.EmailField(source="user.email", read_only=True)
    preferred_language = serializers.CharField(read_only=True)
    next_followup_date = serializers.DateTimeField(read_only=True)
    # Informational only, shown read-only in the doctor's profile tab — this
    # is when the patient's file was first created (registration), i.e.
    # their first visit. Never editable, no downstream logic depends on it.
    created_at = serializers.DateTimeField(read_only=True)


class PatientProfileUpdateSerializer(serializers.Serializer):
    national_id = serializers.RegexField(
        regex=r"^\d{1,20}$", max_length=20, required=False, allow_blank=True,
        error_messages={"invalid": "رقم البطاقة الموحدة يجب أن يتكون من أرقام فقط"},
    )
    name_first = serializers.CharField(max_length=50, required=False, allow_blank=True)
    name_father = serializers.CharField(max_length=50, required=False, allow_blank=True)
    name_grandfather = serializers.CharField(max_length=50, required=False, allow_blank=True)
    address = serializers.CharField(max_length=255, required=False, allow_blank=True)
    age = serializers.IntegerField(required=False)
    gender = serializers.CharField(max_length=10, required=False, allow_blank=True)
    phone = serializers.CharField(max_length=30, required=False, allow_blank=True)
    occupation = serializers.CharField(max_length=150, required=False, allow_blank=True)


class AssessmentSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    base_calories = serializers.SerializerMethodField()
    suggested_calories = serializers.SerializerMethodField()

    def _calorie_calc(self, obj):
        # Cache on the instance so base_calories/suggested_calories (two
        # separate serializer fields) don't recompute the same formula twice.
        if not hasattr(obj, "_calorie_calc_cache"):
            patient = obj.patient
            obj._calorie_calc_cache = compute_suggested_calories(
                weight=obj.weight,
                height_m=obj.height,
                age=patient.age,
                gender=patient.gender,
                activity_level=obj.activity_level,
                goal_type=obj.goal_type,
            )
        return obj._calorie_calc_cache

    def get_base_calories(self, obj):
        return self._calorie_calc(obj)[0]

    def get_suggested_calories(self, obj):
        return self._calorie_calc(obj)[1]

    # True once a doctor has opened this patient's file at least once — from
    # that point on the treatment-goal fields below reject secretary edits
    # (enforced server-side in AssessmentView.put; this just lets the
    # frontend show the section as read-only instead of failing on save).
    goal_locked = serializers.SerializerMethodField()

    def get_goal_locked(self, obj):
        return obj.patient.doctor_first_opened_at is not None

    class Meta:
        model = Assessment
        fields = [
            "id", "patient_id", "visit_date",
            "weight", "height", "bmi", "bmi_class", "waist", "hip", "whr", "whr_class",
            "medical_history", "medical_other", "surgeries", "food_allergy", "digestive_issues",
            "current_medications", "weight_loss_meds", "weight_loss_meds_other", "supplements",
            "activity_level", "sport_type", "sport_days_per_week", "sleep_hours", "sleep_quality", "stress_level",
            "appetite", "night_hunger", "sugar_craving", "insulin_resistance", "hormonal_symptoms",
            "meals_per_day", "snack", "eating_type", "favorite_foods", "disliked_foods",
            "water_liters", "coffee_per_day", "sugar_intake",
            "goal_type", "current_weight", "target_weight", "goal_duration", "goal_locked",
            "base_calories", "suggested_calories", "is_submitted", "checked_in", "updated_at",
        ]
        read_only_fields = [
            "id", "patient_id", "visit_date", "bmi", "bmi_class", "whr", "whr_class",
            "activity_level", "base_calories", "suggested_calories", "is_submitted", "checked_in", "updated_at",
            "goal_locked",
        ]


# ---------------- NUTRITION PLAN (خطة غذائية) ----------------

class FoodSerializer(serializers.ModelSerializer):
    class Meta:
        model = Food
        fields = ["id", "name", "category", "unit", "calories_per_unit", "protein_per_unit", "carbs_per_unit", "fat_per_unit", "is_active"]
        read_only_fields = ["id"]


class MealItemSerializer(serializers.ModelSerializer):
    food_name = serializers.SerializerMethodField()

    class Meta:
        model = MealItem
        fields = [
            "id", "meal", "food", "custom_food_name", "food_name",
            "quantity", "unit", "food_state",
            "calories", "protein", "carbs", "fat",
            "alternative_text", "instructions", "patient_visible", "order",
            "is_auto_snack",
        ]
        read_only_fields = ["id", "meal", "is_auto_snack"]

    def get_food_name(self, obj):
        return obj.food.name if obj.food_id else obj.custom_food_name

    def validate(self, attrs):
        food = attrs.get("food", getattr(self.instance, "food", None))
        custom_name = attrs.get("custom_food_name", getattr(self.instance, "custom_food_name", ""))
        if not food and not (custom_name or "").strip():
            raise serializers.ValidationError("اختر صنفاً من قائمة الأطعمة أو أدخل اسماً مخصصاً")
        return attrs


class MealSerializer(serializers.ModelSerializer):
    items = MealItemSerializer(many=True, read_only=True)

    class Meta:
        model = Meal
        fields = ["id", "plan", "meal_type", "day_number", "time", "order", "items"]
        read_only_fields = ["id", "plan", "day_number", "items"]


class NutritionPlanSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    doctor_name = serializers.CharField(source="created_by.full_name", read_only=True, default="")
    meals = MealSerializer(many=True, read_only=True)

    protein_grams = serializers.SerializerMethodField()
    carbs_grams = serializers.SerializerMethodField()
    fat_grams = serializers.SerializerMethodField()
    protein_calories = serializers.SerializerMethodField()
    remaining_calories = serializers.SerializerMethodField()
    tdee_diff = serializers.SerializerMethodField()
    tdee_diff_pct = serializers.SerializerMethodField()
    requires_target_reason = serializers.SerializerMethodField()
    requires_special_pathway_notes = serializers.SerializerMethodField()
    is_under_18 = serializers.SerializerMethodField()
    reconciliation = serializers.SerializerMethodField()

    class Meta:
        model = NutritionPlan
        fields = [
            "id", "patient_id", "name", "start_date", "duration_value", "duration_unit",
            "treatment_objective", "status", "version", "parent_plan",
            "activity_level", "bmr", "tdee", "calorie_target", "target_reason",
            "protein_pct", "carbs_pct", "fat_pct", "protein_grams_override",
            "protein_grams", "carbs_grams", "fat_grams", "protein_calories", "remaining_calories",
            "tdee_diff", "tdee_diff_pct", "requires_target_reason", "requires_special_pathway_notes", "is_under_18",
            "is_pregnant", "is_lactating", "eating_disorder_risk", "medically_unstable", "special_pathway_notes",
            "plan_notes", "patient_notes", "doctor_name", "meals", "reconciliation",
            "approved_at", "created_at", "updated_at",
        ]
        read_only_fields = [
            "id", "patient_id", "version", "parent_plan", "bmr", "tdee", "status",
            "doctor_name", "meals", "approved_at", "created_at", "updated_at",
        ]

    def _macro_grams(self, obj):
        if obj.protein_grams_override:
            protein_g = obj.protein_grams_override
            _, carbs_g, fat_g = macros_from_percentages(obj.calorie_target, 0, obj.carbs_pct, obj.fat_pct)
        else:
            protein_g, carbs_g, fat_g = macros_from_percentages(obj.calorie_target, obj.protein_pct, obj.carbs_pct, obj.fat_pct)
        return protein_g, carbs_g, fat_g

    def get_protein_grams(self, obj):
        return self._macro_grams(obj)[0]

    def get_carbs_grams(self, obj):
        return self._macro_grams(obj)[1]

    def get_fat_grams(self, obj):
        return self._macro_grams(obj)[2]

    def get_protein_calories(self, obj):
        if not obj.protein_grams_override:
            return None
        return protein_first_breakdown(obj.calorie_target, obj.protein_grams_override)[0]

    def get_remaining_calories(self, obj):
        if not obj.protein_grams_override:
            return None
        return protein_first_breakdown(obj.calorie_target, obj.protein_grams_override)[1]

    def get_tdee_diff(self, obj):
        return round((obj.calorie_target or 0) - (obj.tdee or 0))

    def get_tdee_diff_pct(self, obj):
        if not obj.tdee:
            return 0
        return round(((obj.calorie_target or 0) - obj.tdee) / obj.tdee * 100, 1)

    def get_requires_target_reason(self, obj):
        # Doctor's explicit clinical note: fixed 500 kcal cutoff, not a
        # percentage — a 500 kcal deficit means the same thing clinically
        # whether TDEE is 1500 or 3000. Guarded on tdee being computed yet
        # (same as the old percentage check) so an as-yet-unset TDEE of 0
        # doesn't make every calorie_target look like a huge deviation.
        if not obj.tdee:
            return False
        return abs(self.get_tdee_diff(obj)) > CALORIE_TARGET_DEVIATION_THRESHOLD_KCAL

    def get_is_under_18(self, obj):
        return bool(obj.patient_id and obj.patient.age and obj.patient.age < PEDIATRIC_AGE_CUTOFF)

    def get_requires_special_pathway_notes(self, obj):
        flagged = obj.is_pregnant or obj.is_lactating or obj.eating_disorder_risk or obj.medically_unstable
        return bool(flagged or self.get_is_under_18(obj))

    def get_reconciliation(self, obj):
        # calorie_target/macro targets are PER DAY. A manually-built plan
        # only ever has meals at day_number=1 (distinct_days == 1), so this
        # is exactly the same "actual" total as before this field existed.
        # An AI-applied multi-day cycle (see Meal.day_number) has meals
        # spread across several days, so the raw sum must be averaged by
        # the number of distinct days present — otherwise a 7-day cycle
        # would always look like a ~700% calorie overshoot against a
        # single-day target.
        totals = {"calories": 0, "protein": 0, "carbs": 0, "fat": 0}
        distinct_days = set()
        for meal in obj.meals.all():
            distinct_days.add(meal.day_number or 1)
            for item in meal.items.all():
                totals["calories"] += item.calories or 0
                totals["protein"] += item.protein or 0
                totals["carbs"] += item.carbs or 0
                totals["fat"] += item.fat or 0
        num_days = len(distinct_days) or 1
        protein_g, carbs_g, fat_g = self._macro_grams(obj)
        targets = {"calories": obj.calorie_target or 0, "protein": protein_g, "carbs": carbs_g, "fat": fat_g}
        return {
            key: {
                "target": targets[key],
                "actual": round(totals[key] / num_days, 1),
                "diff": round(totals[key] / num_days - targets[key], 1),
            }
            for key in totals
        }

    def to_representation(self, instance):
        data = super().to_representation(instance)
        request = self.context.get("request")
        # plan_notes is explicitly physician-only (see the model's help_text),
        # and meal items flagged patient_visible=False must stay hidden — both
        # enforced here (not just in the frontend) since a patient can always
        # inspect the raw API response.
        if request and getattr(request.user, "role", None) == "patient":
            data.pop("plan_notes", None)
            for meal in data.get("meals", []):
                meal["items"] = [item for item in meal["items"] if item.get("patient_visible")]
        return data


class NutritionAISuggestRequestSerializer(serializers.Serializer):
    """Body of POST .../nutrition-plans/<id>/ai-suggest — everything here is
    the optional content of the "إنشاء خطة بالذكاء الاصطناعي" instructions
    modal. Coarse bounds only (num_meals 1-10) — the authoritative ceiling
    is settings.NUTRITION_AI_MAX_MEALS, enforced in the view/validator."""
    num_meals = serializers.IntegerField(min_value=1, max_value=10, default=5)
    style = serializers.CharField(max_length=200, required=False, allow_blank=True, default="")
    doctor_instructions = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")
    gluten_free = serializers.BooleanField(required=False, default=False)
    ibs_friendly = serializers.BooleanField(required=False, default=False)


class NutritionAIApplyRequestSerializer(serializers.Serializer):
    """Body of POST .../nutrition-plans/<id>/ai-apply — the ONLY thing the
    browser sends back is the opaque, server-signed token issued by
    ai-suggest. The proposal content itself is never re-submitted as raw
    JSON, so nothing about it can be silently edited client-side."""
    proposal_token = serializers.CharField()


class FollowUpRecordSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = FollowUpRecord
        fields = [
            "id", "patient_id",
            "lab_results",
            "diet_type", "diet_details", "diet_calories",
            "treatment_injections", "treatment_medications", "treatment_fat_burning_sessions",
            "followup_interval_value", "followup_interval_unit", "followup_purpose",
            "updated_at",
        ]
        read_only_fields = ["id", "patient_id", "updated_at"]


class LabTestEntrySerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = LabTestEntry
        fields = ["id", "patient_id", "date", "lab_results", "other_notes"]
        read_only_fields = ["id", "patient_id", "date"]


class LabTestEntryCreateSerializer(serializers.Serializer):
    lab_results = serializers.DictField(child=serializers.FloatField(), required=False, default=dict)
    other_notes = serializers.CharField(required=False, allow_blank=True, default="")


class ProgressEntrySerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = ProgressEntry
        fields = ["id", "patient_id", "date", "weight", "bmi", "notes", "commitment"]
        read_only_fields = ["id", "patient_id", "date", "bmi"]


class ProgressEntryCreateSerializer(serializers.Serializer):
    weight = serializers.FloatField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    commitment = serializers.CharField(required=False, allow_blank=True, default="")


class MounjaroDoseSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = MounjaroDose
        fields = ["id", "patient_id", "date", "weight", "dose_mg", "notes"]
        read_only_fields = ["id", "patient_id", "date"]


class MounjaroDoseCreateSerializer(serializers.Serializer):
    weight = serializers.FloatField()
    # Plain FloatField + manual membership check rather than ChoiceField:
    # ChoiceField matches on str(value), and DOSE_CHOICES stores whole-number
    # doses as floats (5.0, 10.0, 15.0) whose string form is "5.0" — but the
    # frontend sends parseFloat("5") -> JSON number 5 -> "5", which never
    # matched "5.0". That silently 400'd every whole-number dose selection.
    dose_mg = serializers.FloatField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")

    # Doctor-chosen day of the dose (past or future, both on add and edit).
    # Omitted = today on add / keep the entry's current date on edit.
    date = serializers.DateField(required=False)

    def validate_dose_mg(self, value):
        # When editing, the entry's own dose stays valid even if that dose has
        # since been removed from the catalog — otherwise an old record could
        # never be edited (every save 400'd with "جرعة غير صالحة").
        keep = self.context.get("current_dose")
        if keep is not None and value == keep:
            return value
        if value not in MounjaroDose.allowed_doses():
            raise serializers.ValidationError("جرعة غير صالحة")
        return value

    def validate(self, attrs):
        # Dose 0 = cancelled injection: the reason (in notes) is mandatory.
        if attrs["dose_mg"] == 0 and not attrs.get("notes", "").strip():
            raise serializers.ValidationError({"notes": "اكتب سبب إلغاء الجرعة في الملاحظات"})
        return attrs


class MounjaroCorrectionLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = MounjaroCorrectionLog
        fields = ["id", "actor_name", "original_date", "original_weight", "original_dose_mg", "reason", "created_at"]
        read_only_fields = fields


class OzempicDoseSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    pen_strength_display = serializers.CharField(source="get_pen_strength_display", read_only=True)

    class Meta:
        model = OzempicDose
        fields = ["id", "patient_id", "date", "weight", "dose_mg", "pen_strength", "pen_strength_display", "notes"]
        read_only_fields = ["id", "patient_id", "date"]


class OzempicDoseCreateSerializer(serializers.Serializer):
    weight = serializers.FloatField()
    dose_mg = serializers.FloatField()
    # Optional — the pen's fixed concentration, distinct from dose_mg (the
    # actual injected amount). Blank means "not recorded".
    pen_strength = serializers.CharField(required=False, allow_blank=True, default="")
    notes = serializers.CharField(required=False, allow_blank=True, default="")

    def validate_dose_mg(self, value):
        if value not in OzempicDose.allowed_doses():
            raise serializers.ValidationError("جرعة غير صالحة")
        return value

    def validate(self, attrs):
        # Dose 0 = cancelled injection: the reason (in notes) is mandatory.
        if attrs["dose_mg"] == 0 and not attrs.get("notes", "").strip():
            raise serializers.ValidationError({"notes": "اكتب سبب إلغاء الجرعة في الملاحظات"})
        return attrs

    def validate_pen_strength(self, value):
        if value and value not in [c[0] for c in OzempicDose.PEN_STRENGTH_CHOICES]:
            raise serializers.ValidationError("تركيز قلم غير صالح")
        return value


class OzempicCorrectionLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = OzempicCorrectionLog
        fields = ["id", "actor_name", "original_date", "original_weight", "original_dose_mg", "reason", "created_at"]
        read_only_fields = fields


class RetatrutideDoseSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = RetatrutideDose
        fields = ["id", "patient_id", "date", "weight", "dose_mg", "notes"]
        read_only_fields = ["id", "patient_id", "date"]


class RetatrutideDoseCreateSerializer(serializers.Serializer):
    weight = serializers.FloatField()
    dose_mg = serializers.FloatField()
    notes = serializers.CharField(required=False, allow_blank=True, default="")
    # Doctor-chosen day of the dose (past or future); omitted = today on add /
    # keep the current date on edit.
    date = serializers.DateField(required=False)

    def validate_dose_mg(self, value):
        if value not in RetatrutideDose.allowed_doses():
            raise serializers.ValidationError("جرعة غير صالحة")
        return value

    def validate(self, attrs):
        # Dose 0 = cancelled injection: the reason (in notes) is mandatory.
        if attrs["dose_mg"] == 0 and not attrs.get("notes", "").strip():
            raise serializers.ValidationError({"notes": "اكتب سبب إلغاء الجرعة في الملاحظات"})
        return attrs


class RetatrutideCorrectionLogSerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = RetatrutideCorrectionLog
        fields = ["id", "actor_name", "original_date", "original_weight", "original_dose_mg", "reason", "created_at"]
        read_only_fields = fields


class HealthStatusNoteSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    created_by_name = serializers.CharField(source="created_by.full_name", read_only=True, default="")

    class Meta:
        model = HealthStatusNote
        fields = ["id", "patient_id", "note", "created_by_name", "created_at"]
        read_only_fields = ["id", "patient_id", "created_by_name", "created_at"]


class NextFollowupDateSerializer(serializers.Serializer):
    next_followup_date = serializers.DateTimeField(allow_null=True)


class DoctorNoteSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)

    class Meta:
        model = DoctorNote
        fields = ["id", "patient_id", "note", "created_at"]
        read_only_fields = ["id", "patient_id", "created_at"]


# ---------------- MEDICATIONS / PRESCRIPTIONS (العلاج والوصفة الطبية) ----------------

class MedicationDoseSerializer(serializers.ModelSerializer):
    class Meta:
        model = MedicationDose
        fields = ["id", "dose_value", "dose_unit", "display_name"]


class MedicationCatalogSerializer(serializers.ModelSerializer):
    """One medication + its available doses — used inside the nested catalog
    response (category -> medications -> doses) that the frontend loads once
    and filters client-side for the cascading dropdowns."""
    doses = MedicationDoseSerializer(many=True, read_only=True)
    category_id = serializers.IntegerField(source="category.id", read_only=True, allow_null=True)

    class Meta:
        model = Medication
        fields = [
            "id", "category_id", "name", "generic_name", "brand_name",
            "medication_type", "dosage_form", "is_custom", "doses",
        ]


class MedicationCategorySerializer(serializers.ModelSerializer):
    medications = serializers.SerializerMethodField()

    class Meta:
        model = MedicationCategory
        fields = ["id", "name", "group", "type", "medications"]

    def get_medications(self, obj):
        meds = [m for m in obj.medications.all() if m.is_active]
        return MedicationCatalogSerializer(meds, many=True).data


class CustomMedicationCreateSerializer(serializers.Serializer):
    """Doctor typing in a drug/supplement that isn't in the catalog yet
    (spec: '+ إضافة دواء أو مكمل غير موجود بالقائمة'). Created inactive
    (is_custom=True, is_active=False) so it stays private to this
    prescription until an admin reviews and activates it from /admin."""
    name = serializers.CharField(max_length=200)
    dose = serializers.CharField(max_length=100, required=False, allow_blank=True, default="")
    unit = serializers.CharField(max_length=20, required=False, allow_blank=True, default="")
    medication_type = serializers.ChoiceField(choices=[c[0] for c in MedicationCategory.TYPE_CHOICES], default=MedicationCategory.MEDICATION)


class PrescriptionItemSerializer(serializers.ModelSerializer):
    medication_name = serializers.SerializerMethodField()
    dose_display = serializers.SerializerMethodField()

    class Meta:
        model = PrescriptionItem
        fields = [
            "id", "prescription", "medication", "medication_dose",
            "custom_medication_name", "custom_dose",
            "medication_name", "dose_display",
            "route", "frequency", "timing",
            "duration_value", "duration_unit", "start_date", "end_date",
            "quantity", "instructions", "notes", "treatment_status", "stop_reason",
            "created_at", "updated_at",
        ]
        read_only_fields = ["id", "prescription", "created_at", "updated_at"]

    def get_medication_name(self, obj):
        return obj.medication.name if obj.medication_id else obj.custom_medication_name

    def get_dose_display(self, obj):
        if obj.medication_dose_id:
            return obj.medication_dose.display_name
        return obj.custom_dose

    def validate(self, attrs):
        medication = attrs.get("medication", getattr(self.instance, "medication", None))
        custom_name = attrs.get("custom_medication_name", getattr(self.instance, "custom_medication_name", ""))
        if not medication and not (custom_name or "").strip():
            raise serializers.ValidationError("اختر دواءً من القائمة أو أدخل اسم دواء مخصص")
        return attrs


class PrescriptionSerializer(serializers.ModelSerializer):
    patient_id = serializers.IntegerField(source="patient.id", read_only=True)
    doctor_name = serializers.CharField(source="created_by.full_name", read_only=True, default="")
    items = PrescriptionItemSerializer(many=True, read_only=True)

    class Meta:
        model = Prescription
        fields = ["id", "patient_id", "prescription_date", "general_notes", "doctor_name", "items", "updated_at"]
        read_only_fields = ["id", "patient_id", "prescription_date", "doctor_name", "items", "updated_at"]


# ---------------- REVENUE / BILLING (نظام الإيرادات) ----------------

class ServiceVariantSerializer(serializers.ModelSerializer):
    class Meta:
        model = ServiceVariant
        fields = ["id", "service", "name", "price", "is_active", "order"]
        read_only_fields = ["id", "service"]


class ServiceSerializer(serializers.ModelSerializer):
    variants = ServiceVariantSerializer(many=True, read_only=True)
    effective_price = serializers.ReadOnlyField()

    class Meta:
        model = Service
        fields = [
            "id", "name", "category", "price", "pricing_note",
            "has_variants", "is_active", "price_updated_at", "variants",
            "offer_price", "offer_active", "effective_price",
        ]
        read_only_fields = ["id", "price_updated_at", "variants", "effective_price"]

    def validate(self, attrs):
        offer_active = attrs.get("offer_active", getattr(self.instance, "offer_active", False))
        offer_price = attrs.get("offer_price", getattr(self.instance, "offer_price", None))
        if offer_active and offer_price is None:
            raise serializers.ValidationError({"offer_price": "حدد سعر العرض قبل تفعيله"})
        return attrs


class InvoiceItemSerializer(serializers.ModelSerializer):
    line_total = serializers.SerializerMethodField()
    is_paid = serializers.SerializerMethodField()

    class Meta:
        model = InvoiceItem
        fields = [
            "id", "invoice", "service", "service_variant", "item_name",
            "unit_price", "quantity", "line_total", "is_free_followup", "is_bundled", "order",
            "is_paid",
        ]
        read_only_fields = ["id", "invoice", "is_free_followup", "is_bundled", "is_paid"]

    def get_line_total(self, obj):
        return obj.line_total()

    def get_is_paid(self, obj):
        """Payment on an invoice is one lump sum, not tracked per item, so
        this is an order-based approximation: items are "checked off" in
        the same order they were added, up to however much has actually
        been paid. It ignores any discount, so it's a visual hint for
        staff (e.g. "which service on this invoice is the new, unpaid
        one after a correction?"), never an accounting figure —
        Invoice.remaining_due stays the one source of truth for what's
        actually still owed."""
        amount_paid = obj.invoice.amount_paid or 0
        cumulative = 0
        for sibling in InvoiceItem.objects.filter(invoice_id=obj.invoice_id).order_by("order", "id"):
            cumulative += sibling.line_total()
            if sibling.id == obj.id:
                return cumulative <= amount_paid
        return False

    def validate(self, attrs):
        service = attrs.get("service", getattr(self.instance, "service", None))
        item_name = attrs.get("item_name", getattr(self.instance, "item_name", ""))
        if not service and not (item_name or "").strip():
            raise serializers.ValidationError("اختر خدمة من الدليل أو أدخل اسماً للبند")
        return attrs


class InvoiceSerializer(serializers.ModelSerializer):
    patient_name = serializers.CharField(source="patient.user.full_name", read_only=True)
    patient_file_number = serializers.CharField(source="patient.file_number", read_only=True)
    items = InvoiceItemSerializer(many=True, read_only=True)
    created_by_name = serializers.CharField(source="created_by.full_name", read_only=True, default="")
    discount_entered_by_name = serializers.CharField(source="discount_entered_by.full_name", read_only=True, default="")
    discount_approved_by_name = serializers.CharField(source="discount_approved_by.full_name", read_only=True, default="")
    last_correction_by_name = serializers.CharField(source="last_correction_by.full_name", read_only=True, default="")
    correction_reason_recorded_by_name = serializers.CharField(source="correction_reason_recorded_by.full_name", read_only=True, default="")
    correction_reason_pending = serializers.SerializerMethodField()

    subtotal = serializers.SerializerMethodField()
    discount_amount = serializers.SerializerMethodField()
    total_due = serializers.SerializerMethodField()
    remaining_due = serializers.SerializerMethodField()
    visit_summary = serializers.SerializerMethodField()
    online_fee_paid_iqd = serializers.SerializerMethodField()

    class Meta:
        model = Invoice
        fields = [
            "id", "invoice_number", "patient", "patient_name", "patient_file_number",
            "items", "subtotal",
            "discount_type", "discount_pct", "discount_fixed_amount",
            "discount_reason_key", "discount_reason_custom",
            "discount_entered_by", "discount_entered_by_name",
            "discount_approved_by", "discount_approved_by_name", "discount_amount",
            "payment_method", "amount_paid", "payment_status", "cancel_refund_reason",
            "total_due", "remaining_due",
            "is_locked", "last_correction_reason", "last_correction_by_name",
            "correction_reason_recorded_by_name", "correction_reason_pending", "notes",
            "created_by", "created_by_name", "created_at", "updated_at",
            "whatsapp_sent_at", "visit", "visit_summary", "online_fee_paid_iqd",
        ]
        read_only_fields = [
            # visit is set only via POST /api/invoices or the link_visit action
            # (both check the patient matches), never by a plain PUT.
            "visit", "visit_summary", "online_fee_paid_iqd",
            "id", "invoice_number", "patient_name", "patient_file_number", "items",
            "subtotal", "discount_entered_by", "discount_entered_by_name",
            "discount_approved_by_name", "discount_amount", "whatsapp_sent_at",
            "payment_status", "cancel_refund_reason", "total_due", "remaining_due",
            "is_locked", "last_correction_reason", "last_correction_by_name",
            "correction_reason_recorded_by_name", "correction_reason_pending",
            "created_by", "created_by_name", "created_at", "updated_at",
        ]

    def get_correction_reason_pending(self, obj):
        return obj.last_correction_by_id is not None and not obj.last_correction_reason

    def get_subtotal(self, obj):
        return sum(item.line_total() for item in obj.items.all())

    def get_discount_amount(self, obj):
        return obj.compute_discount(self.get_subtotal(obj))

    def get_total_due(self, obj):
        return self.get_subtotal(obj) - self.get_discount_amount(obj)

    def get_remaining_due(self, obj):
        return round(self.get_total_due(obj) - (obj.amount_paid or 0))

    def get_visit_summary(self, obj):
        v = obj.visit
        if not v:
            return None
        return {
            "id": v.id, "status": v.status, "status_label": v.get_status_display(),
            "visit_type_label": v.get_visit_type_display(),
            "scheduled_date": v.scheduled_at.strftime("%Y-%m-%d") if v.scheduled_at else None,
            "scheduled_time": v.scheduled_at.strftime("%H:%M") if v.scheduled_at else None,
            "checked_in_at": v.checked_in_at,
        }

    def get_online_fee_paid_iqd(self, obj):
        """The consultation fee the patient already paid through the online
        booking — shown so staff don't charge it a second time."""
        req = obj.visit.booking_request if obj.visit_id and obj.visit.booking_request_id else None
        if req and req.payment_status == "verified":
            return req.fee_iqd or 0
        return 0

    def validate_discount_pct(self, value):
        if value < 0 or value > 100:
            raise serializers.ValidationError("نسبة الخصم يجب أن تكون بين 0 و100")
        return value

    def validate(self, attrs):
        discount_type = attrs.get("discount_type", getattr(self.instance, "discount_type", Invoice.PERCENTAGE))
        discount_pct = attrs.get("discount_pct", getattr(self.instance, "discount_pct", 0))
        discount_fixed_amount = attrs.get("discount_fixed_amount", getattr(self.instance, "discount_fixed_amount", 0))
        has_discount = (discount_fixed_amount or 0) > 0 if discount_type == Invoice.FIXED else bool(discount_pct)

        # Switching type clears the other value, so a leftover percentage
        # from before a switch to "fixed" (or vice versa) is never silently
        # re-applied once the invoice is edited again.
        if discount_type == Invoice.FIXED:
            attrs["discount_pct"] = 0
        else:
            attrs["discount_fixed_amount"] = 0

        if has_discount:
            reason_key = attrs.get("discount_reason_key", getattr(self.instance, "discount_reason_key", ""))
            if not reason_key:
                raise serializers.ValidationError({"discount_reason_key": "اختر سبب الخصم"})
            custom = attrs.get("discount_reason_custom", getattr(self.instance, "discount_reason_custom", ""))
            if reason_key == "سبب مخصص" and not (custom or "").strip():
                raise serializers.ValidationError({"discount_reason_custom": "أدخل السبب المخصص للخصم"})
            approved_by = attrs.get("discount_approved_by", getattr(self.instance, "discount_approved_by", None))
            if not approved_by:
                raise serializers.ValidationError({"discount_approved_by": "الخصم يتطلب اسم الطبيبة التي وافقت عليه"})
            if approved_by.role != "doctor":
                raise serializers.ValidationError({"discount_approved_by": "الموافقة يجب أن تكون من حساب طبيب"})
        return attrs


class AuditLogEntrySerializer(serializers.ModelSerializer):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True, default="")

    class Meta:
        model = AuditLogEntry
        fields = ["id", "actor", "actor_name", "action", "invoice", "detail", "created_at"]
        read_only_fields = fields


class ClinicVisitSerializer(serializers.ModelSerializer):
    """One visit row for the secretary/doctor attendance screens.
    scheduled_date/time are the Baghdad clock time as booked (scheduled_at
    is stored in the wall-clock convention — see clinic/visit_time.py)."""
    patient_id = serializers.IntegerField(read_only=True)
    patient_name = serializers.CharField(source="patient.user.full_name", read_only=True)
    patient_file_number = serializers.CharField(source="patient.file_number", read_only=True)
    patient_phone = serializers.CharField(source="patient.user.phone", read_only=True)
    status_label = serializers.CharField(source="get_status_display", read_only=True)
    source_label = serializers.CharField(source="get_source_display", read_only=True)
    visit_type_label = serializers.CharField(source="get_visit_type_display", read_only=True)
    scheduled_date = serializers.SerializerMethodField()
    scheduled_time = serializers.SerializerMethodField()
    booking_id = serializers.SerializerMethodField()
    booking_tracking_code = serializers.SerializerMethodField()
    checked_in_by_name = serializers.CharField(source="checked_in_by.full_name", read_only=True, default=None)
    payment_state = serializers.SerializerMethodField()
    invoice_id = serializers.SerializerMethodField()

    class Meta:
        from .models import ClinicVisit
        model = ClinicVisit
        fields = [
            "id", "patient_id", "patient_name", "patient_file_number", "patient_phone",
            "status", "status_label", "source", "source_label", "visit_type", "visit_type_label",
            "scheduled_at", "scheduled_date", "scheduled_time", "visit_at", "checked_in_at", "checked_in_by_name",
            "started_at", "completed_at", "no_show_at", "cancelled_at", "cancellation_reason", "status_note",
            "previous_visit", "booking_id", "booking_tracking_code", "created_at", "updated_at",
            "payment_state", "invoice_id",
        ]
        read_only_fields = fields

    def get_scheduled_date(self, obj):
        return obj.scheduled_at.strftime("%Y-%m-%d") if obj.scheduled_at else None

    def get_scheduled_time(self, obj):
        return obj.scheduled_at.strftime("%H:%M") if obj.scheduled_at else None

    def get_booking_id(self, obj):
        return str(obj.booking_request_id) if obj.booking_request_id else None

    def get_booking_tracking_code(self, obj):
        return obj.booking_request.tracking_code if obj.booking_request_id else None

    def get_payment_state(self, obj):
        from .visit_stats import payment_state_of
        return payment_state_of(obj.invoices.all())

    def get_invoice_id(self, obj):
        live = [i for i in obj.invoices.all() if i.payment_status not in (Invoice.CANCELLED, Invoice.REFUNDED)]
        return max(live, key=lambda i: i.created_at).id if live else None
