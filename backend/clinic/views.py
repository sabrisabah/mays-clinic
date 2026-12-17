import io
import time
import uuid
from datetime import date, datetime, timedelta
from urllib.parse import quote
from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Q, ProtectedError
from django.http import HttpResponse
from django.utils import timezone
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.exceptions import PermissionDenied, NotFound, ValidationError
from rest_framework_simplejwt.tokens import RefreshToken

from .visit_time import wallclock_now
from . import visits as visits_service
from .visits import check_in, schedule_visit
from rest_framework import status

from .models import (
    User, Patient, Assessment, NutritionPlan, ProgressEntry, DoctorNote, FollowUpRecord, MounjaroDose,
    MounjaroCorrectionLog, OzempicDose, OzempicCorrectionLog, RetatrutideDose, RetatrutideCorrectionLog, HealthStatusNote, LabTestEntry,
    MedicationCategory, Medication, MedicationDose, Prescription, PrescriptionItem,
    Food, Meal, MealItem,
    Service, ServiceVariant, Invoice, InvoiceItem, AuditLogEntry, NutritionAIRequestLog,
    NutritionAISettings,
    Treatment, TreatmentRecord, ClinicVisit, PaymentTransaction,
)
from .permissions import IsDoctor, IsClinicStaff, IsSecretary
from .export import build_patient_workbook, build_invoice_workbook
from .utils import (
    compute_bmi,
    compute_whr,
    compute_whr_class,
    compute_activity_level,
    next_file_number,
    normalize_height_m,
    compute_bmr,
    compute_tdee,
    next_invoice_number,
    log_action,
    macros_from_percentages,
    generate_patient_password,
    PEDIATRIC_AGE_CUTOFF,
)
from reminders.services.whatsapp import send_via_bridge, normalize_phone, WhatsAppServiceError
from . import serializers as sz
from .services.nutrition_ai import get_nutrition_ai_provider
from .services.nutrition_ai.base import NutritionAIError
from .services.nutrition_ai.context import build_ai_context, compute_cycle_length_days
from .services.nutrition_ai.validators import validate_proposal


def issue_token_response(user, patient_id=None):
    refresh = RefreshToken.for_user(user)
    return {
        "access_token": str(refresh.access_token),
        "token_type": "bearer",
        "user_id": user.id,
        "role": user.role,
        "full_name": user.full_name,
        "patient_id": patient_id,
        "profile_photo_url": user.profile_photo.url if user.profile_photo else None,
    }


def get_patient_or_403(request, patient_id):
    try:
        patient = Patient.objects.select_related("user").get(id=patient_id)
    except Patient.DoesNotExist:
        raise NotFound("المريض غير موجود")
    if request.user.role == "patient" and patient.user_id != request.user.id:
        raise PermissionDenied("غير مصرح لك بالوصول لهذا الملف")
    return patient


# ---------------- AUTH ----------------

class RegisterView(APIView):
    """Staff-only patient registration — always creates a PATIENT account,
    identified by phone number + a numeric password (PIN). Patients can no
    longer sign themselves up online: only logged-in clinic staff (the
    secretary, or the doctor) may create the account, so an anonymous or
    patient-role request is rejected (401/403). Doctor accounts are created
    by clinic staff via /admin or the seed_doctor command and keep using
    email.

    The PIN itself is never typed by the secretary: it's generated here
    (generate_patient_password) and sent to the patient directly over
    WhatsApp right after the account is created, so the secretary has no
    way to see or choose it either. If the WhatsApp send fails (bridge
    down, bad/missing phone, etc.) the registration itself still succeeds
    — losing a brand-new patient record over a messaging hiccup would be
    worse than the inconvenience — but the response then includes the
    generated PIN so the secretary can relay it to the patient herself as
    a fallback."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def post(self, request):
        serializer = sz.RegisterSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Django's user model still needs a technical unique "email" internally
        # (it's the USERNAME_FIELD doctors use); patients never see or use it.
        placeholder_email = f"patient-{data['phone']}@mays.local"
        full_name = " ".join(
            part for part in [data["name_first"], data["name_father"], data.get("name_grandfather", "")] if part
        ).strip()

        visit_time = data.get("visit_time") or datetime.min.time()
        visit_datetime = timezone.make_aware(datetime.combine(data["visit_date"], visit_time))
        # Weight/height are optional at registration (secretary may not have
        # them yet) — accept height in cm or m like the rest of the app, and
        # compute BMI immediately if both were given so the doctor's file
        # already shows it on first open.
        weight = data.get("weight", 0) or 0
        height = normalize_height_m(data.get("height", 0))
        bmi, bmi_class = compute_bmi(weight, height)

        # next_file_number() derives the next file number from a plain
        # Patient.objects.count(), which is unsafe if two registrations land
        # close together (double-click on the submit button, two secretaries
        # registering at once, etc.) — both can read the same count and then
        # collide on Patient.file_number's unique constraint. Retry the
        # whole creation, wrapped in one atomic block per attempt so a
        # collision rolls back the User row too (otherwise the user ends up
        # created but orphaned — no Patient/Assessment — and every retry
        # with the same phone number then fails validation instead of
        # actually completing the registration).
        generated_password = generate_patient_password()
        user = patient = None
        last_error = None
        for _attempt in range(5):
            try:
                with transaction.atomic():
                    user = User.objects.create_user(
                        email=placeholder_email,
                        password=generated_password,
                        full_name=full_name,
                        phone=data["phone"],
                        role="patient",
                    )
                    patient = Patient.objects.create(
                        user=user,
                        file_number=next_file_number(),
                        national_id=data["national_id"],
                        name_first=data["name_first"],
                        name_father=data["name_father"],
                        name_grandfather=data.get("name_grandfather", ""),
                        address=data.get("address", ""),
                        age=data["age"],
                        gender=data["gender"],
                        occupation=data.get("occupation", ""),
                    )
                    Assessment.objects.create(
                        patient=patient, visit_date=visit_datetime,
                        weight=weight, height=height, bmi=bmi, bmi_class=bmi_class,
                    )
                break
            except IntegrityError as exc:
                last_error = exc
                user = patient = None
                continue
        else:
            raise last_error

        # Send the generated PIN to the patient over WhatsApp — this is a
        # best-effort notification, not a condition of registration
        # succeeding, so any failure here is caught and reported back
        # instead of rolling back the account that was just created.
        whatsapp_sent = False
        whatsapp_error = None
        try:
            to_phone = normalize_phone(patient.user.phone)
            send_via_bridge(
                to_phone,
                f"مرحباً {full_name}،\n"
                f"تم تسجيلك في نظام عيادة دكتورة ميس الربيعي.\n"
                f"رقم الهاتف: {patient.user.phone}\n"
                f"كلمة المرور: {generated_password}",
            )
            whatsapp_sent = True
        except WhatsAppServiceError as exc:
            whatsapp_error = exc.user_message
            log_action(
                request.user, "patient_registered_whatsapp_failed",
                detail=f"مريض #{patient.file_number} ({patient.user.phone}): {whatsapp_error}",
            )

        # No login token is issued: the caller is clinic staff creating an
        # account for someone else, not the patient signing in.
        response_data = {
            "patient_id": patient.id, "role": user.role, "full_name": user.full_name,
            "whatsapp_sent": whatsapp_sent,
        }
        if not whatsapp_sent:
            # Fallback only: the secretary no longer has a password field in
            # the registration form, so if the WhatsApp message didn't go
            # out she needs the PIN to relay it to the patient some other
            # way (phone call, in person, etc.).
            response_data["temp_password"] = generated_password
            response_data["whatsapp_error"] = whatsapp_error
        return Response(response_data, status=status.HTTP_201_CREATED)


class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = sz.LoginSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        identifier = serializer.validated_data["identifier"].strip()
        password = serializer.validated_data["password"]

        # Patients log in with their phone number; doctors log in with email.
        if "@" in identifier:
            user = User.objects.filter(email__iexact=identifier).first()
        else:
            user = User.objects.filter(phone=identifier).first()

        if not user or not user.check_password(password) or not user.is_active:
            return Response({"detail": "بيانات الدخول غير صحيحة"}, status=401)

        patient_id = None
        if user.role == "patient" and hasattr(user, "patient"):
            patient_id = user.patient.id

        return Response(issue_token_response(user, patient_id))


class MeView(APIView):
    def get(self, request):
        return Response(sz.MeSerializer(request.user).data)


# ---------------- PATIENTS ----------------

class PatientListView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        search = request.query_params.get("search")
        qs = Patient.objects.select_related("user").order_by("-id")
        if search:
            qs = qs.filter(
                Q(user__full_name__icontains=search)
                | Q(file_number__icontains=search)
                | Q(national_id__icontains=search)
                | Q(user__phone__icontains=search)
            )

        results = []
        for p in qs:
            last_entry = p.progress_entries.order_by("-date").first()
            assessment = getattr(p, "assessment", None)
            latest_weight = last_entry.weight if last_entry else (assessment.weight if assessment else None)
            latest_bmi = last_entry.bmi if last_entry else (assessment.bmi if assessment else None)
            last_visit = last_entry.date if last_entry else (assessment.visit_date if assessment else None)
            results.append({
                "patient_id": p.id,
                "full_name": p.user.full_name,
                "age": p.age,
                "gender": p.gender,
                "phone": p.user.phone,
                "file_number": p.file_number,
                "latest_weight": latest_weight,
                "latest_bmi": latest_bmi,
                "last_visit": last_visit,
                "next_visit_at": assessment.visit_date if assessment else None,
                "checked_in": assessment.checked_in if assessment else False,
                "appointment_booked": assessment.appointment_booked if assessment else False,
                "goal_type": assessment.goal_type if assessment else "",
            })

        # Newest last-visit first (doctor's "قائمة المراجعين والمواعيد" table
        # request) — last_visit is computed above, not a DB column, so this
        # has to be a Python sort rather than an order_by(). Patients with no
        # visit at all (last_visit=None) sort to the bottom, same convention
        # used for the secretary dashboard's missing-appointment handling.
        very_old = timezone.now() - timedelta(days=365000)
        results.sort(key=lambda r: r["last_visit"] or very_old, reverse=True)

        return Response(sz.PatientListItemSerializer(results, many=True).data)


class PatientDetailView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        # First time a doctor opens this file, the case moves from front-desk
        # intake to clinical care — lock the treatment-goal section against
        # further secretary edits from this point on (see AssessmentView.put).
        if request.user.role == "doctor" and patient.doctor_first_opened_at is None:
            patient.doctor_first_opened_at = timezone.now()
            patient.save(update_fields=["doctor_first_opened_at"])
        return Response(sz.PatientProfileSerializer(patient).data)

    def put(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        serializer = sz.PatientProfileUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        if "national_id" in data:
            nid = data["national_id"].strip()
            if nid and Patient.objects.exclude(id=patient.id).filter(national_id=nid).exists():
                raise ValidationError({"national_id": "رقم البطاقة الموحدة مسجّل مسبقاً لمريض آخر"})
            patient.national_id = nid
        if "name_first" in data:
            patient.name_first = data["name_first"]
        if "name_father" in data:
            patient.name_father = data["name_father"]
        if "name_grandfather" in data:
            patient.name_grandfather = data["name_grandfather"]
        if "address" in data:
            patient.address = data["address"]

        # Keep the derived single-string full_name in sync (used for login
        # greeting, admin display, JWT payload, patient list, etc.)
        if any(k in data for k in ("name_first", "name_father", "name_grandfather")):
            patient.user.full_name = " ".join(
                part for part in [patient.name_first, patient.name_father, patient.name_grandfather] if part
            ).strip()

        if "phone" in data:
            new_phone = data["phone"].strip() or None
            if new_phone and User.objects.exclude(id=patient.user_id).filter(phone=new_phone).exists():
                raise ValidationError({"phone": "رقم الهاتف مستخدم مسبقاً"})
            patient.user.phone = new_phone
        try:
            patient.user.save()
        except IntegrityError:
            raise ValidationError({"phone": "رقم الهاتف مستخدم مسبقاً"})

        if "age" in data:
            patient.age = data["age"]
        if "gender" in data:
            patient.gender = data["gender"]
        if "occupation" in data:
            patient.occupation = data["occupation"]
        patient.save()

        return Response(sz.PatientProfileSerializer(patient).data)

    def delete(self, request, patient_id):
        """Permanently deletes a patient's entire file — doctor-only,
        irreversible. Deleting patient.user (not just the Patient row)
        cascades through every clinical record tied to them (assessment,
        follow-up file, progress/dose/lab logs, prescriptions, nutrition
        plans, notes — all CASCADE from Patient). Invoice.patient is
        on_delete=PROTECT on purpose (the revenue module's whole design is
        "financial records are never silently destroyed"), so this fails
        loudly with a clear message instead of quietly cascading billing
        history away — the doctor has to resolve invoices separately first.
        """
        if request.user.role != "doctor":
            raise PermissionDenied("حذف ملف المريض متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)

        summary = f"{patient.file_number} - {patient.user.full_name}"
        try:
            patient.user.delete()
        except ProtectedError:
            raise ValidationError({
                "detail": (
                    "لا يمكن حذف هذا المريض لأن لديه فواتير مسجّلة — السجلات المالية "
                    "لا تُحذف نهائياً. راجعي الفواتير من صفحة الفواتير (إلغاء/استرداد "
                    "إن لزم) قبل حذف ملف المريض."
                )
            })
        log_action(request.user, "patient_deleted", detail=f"حذف ملف المريض بالكامل: {summary}")

        return Response(status=204)


# ---------------- ASSESSMENT ----------------

# Once a doctor has opened the patient's file (Patient.doctor_first_opened_at
# set), these treatment-goal fields become doctor-only — the secretary can
# still edit every other section of the assessment freely.
GOAL_SECTION_FIELDS = ["goal_type", "current_weight", "target_weight", "goal_duration"]


class AssessmentView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        assessment, _ = Assessment.objects.get_or_create(patient=patient)
        return Response(sz.AssessmentSerializer(assessment).data)

    def put(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        assessment, _ = Assessment.objects.get_or_create(patient=patient)

        # Once a patient has submitted their assessment once, it locks —
        # only a doctor can make further edits.
        if request.user.role == "patient" and assessment.is_submitted:
            raise PermissionDenied(
                "تم حفظ الاستمارة مسبقاً ولا يمكن تعديلها إلا من قبل الطبيب. يرجى التواصل مع العيادة لإجراء أي تعديل."
            )

        serializer = sz.AssessmentSerializer(assessment, data=request.data, partial=False)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        # Treatment-goal section locks against secretary edits once a doctor
        # has opened this patient's file — the rest of the form stays open.
        if request.user.role == "secretary" and patient.doctor_first_opened_at is not None:
            changed_goal_fields = [
                f for f in GOAL_SECTION_FIELDS
                if f in data and data[f] != getattr(assessment, f)
            ]
            if changed_goal_fields:
                raise PermissionDenied(
                    "قسم الهدف العلاجي أصبح مقفلاً بعد فتح الطبيب لملف المريض — لا يمكن للسكرتيرة تعديله. "
                    "يرجى التواصل مع الطبيب لأي تعديل على الهدف أو الوزن الحالي/المستهدف."
                )

        # "الوزن الحالي" becomes a permanent baseline the moment it's first
        # saved with a non-zero value — it's the starting weight for the
        # treatment goal, so from then on the secretary and the patient can
        # no longer change it through this endpoint; it just displays for
        # them going forward. The doctor can still correct it (e.g. a wrong
        # baseline that was entered by mistake).
        if (
            assessment.current_weight
            and "current_weight" in data
            and data["current_weight"] != assessment.current_weight
            and request.user.role != "doctor"
        ):
            raise PermissionDenied(
                "الوزن الحالي أصبح ثابتاً منذ أول حفظ له ولا يمكن تعديله إلا من قبل الطبيب — "
                "هو وزن البداية عند تحديد الهدف العلاجي."
            )

        # Accept height typed in cm (e.g. 170) or meters (1.70); always store meters.
        if "height" in data:
            data["height"] = normalize_height_m(data.get("height", 0))

        # BMI/WHR/activity_level are derived from weight/height/waist/hip/
        # sport_days_per_week — but the frontend now saves anthropometrics+
        # goal and the rest of the assessment as two separate partial PUTs,
        # so a field not present in THIS request doesn't mean it's 0; it
        # means "unchanged", and the derived values must be recomputed from
        # the assessment's current (possibly just-updated-above) state, not
        # from this request's payload alone.
        bmi, bmi_class = compute_bmi(
            data.get("weight", assessment.weight), data.get("height", assessment.height)
        )
        whr = compute_whr(data.get("waist", assessment.waist), data.get("hip", assessment.hip))
        whr_class = compute_whr_class(whr, patient.gender)
        activity_level = compute_activity_level(data.get("sport_days_per_week", assessment.sport_days_per_week))

        for field, value in data.items():
            setattr(assessment, field, value)
        assessment.bmi = bmi
        assessment.bmi_class = bmi_class
        assessment.whr = whr
        assessment.whr_class = whr_class
        assessment.activity_level = activity_level
        if request.user.role == "patient":
            assessment.is_submitted = True
        assessment.save()

        return Response(sz.AssessmentSerializer(assessment).data)


# ---------------- NUTRITION PLAN (خطة غذائية) ----------------
# Versioned/append-only like Prescription: approving a plan (status=Active)
# locks it — further edits go through "revise" (clones a new Draft) rather
# than mutating the approved record. Doctor-only end to end, except the
# patient's own read-only access to their current Active plan.

MEAL_TYPES_ORDER = ["فطور", "سناك1", "غداء", "سناك2", "عشاء"]


def _snapshot_bmr_tdee(patient, activity_level):
    """Computes BMR/TDEE from the patient's latest assessment weight/height
    and Patient.age/gender. Returns (bmr, tdee) — both 0 if there isn't
    enough data yet (assessment not filled in)."""
    assessment = getattr(patient, "assessment", None)
    weight = assessment.weight if assessment else 0
    height = assessment.height if assessment else 0
    bmr = compute_bmr(weight, height, patient.age, patient.gender)
    tdee = compute_tdee(bmr, activity_level)
    return bmr, tdee


def _create_plan_with_meals(patient, data, created_by, version=1, parent_plan=None):
    activity_level = data.get("activity_level", "")
    bmr, tdee = _snapshot_bmr_tdee(patient, activity_level)
    plan = NutritionPlan.objects.create(
        patient=patient,
        created_by=created_by,
        version=version,
        parent_plan=parent_plan,
        bmr=bmr, tdee=tdee,
        **{k: v for k, v in data.items() if k not in ("id", "status", "version", "parent_plan", "bmr", "tdee")}
    )
    for i, meal_type in enumerate(MEAL_TYPES_ORDER):
        meal = Meal.objects.create(plan=plan, meal_type=meal_type, order=i)
        _sync_auto_snack(meal, plan)
    return plan


def _sync_auto_snack(meal, plan):
    """سناك1/سناك2 are no longer generated by the AI at all (doctor
    request — snacks kept coming back inconsistent from AI generation; see
    schemas.AI_SELECTABLE_MEAL_TYPES). Instead every plan gets the single
    clinic-wide default food the doctor configured once in /admin
    (NutritionAISettings.default_snack1_food, likewise for snack2) — but its
    QUANTITY is not fixed: it's computed as a percentage
    (default_snack1_calorie_pct) of THIS plan's own calorie_target, so the
    same food scales to a different quantity per patient (5% of a
    2000-kcal target vs. 5% of a 1500-kcal target). Because the calorie
    target usually isn't known yet the instant a plan is created (the
    doctor fills it in afterward), this is called both at plan creation
    (_create_plan_with_meals — a no-op until calorie_target is set) AND
    every time the plan is saved with a calorie_target
    (NutritionPlanDetailView.put), so the quantity stays in sync as the
    target changes.

    Never touches a meal where the doctor already owns an item — the
    moment she edits the auto item's food/quantity herself
    (MealItemDetailView.put) it flips MealItem.is_auto_snack to False and
    becomes a completely ordinary, manually-owned item this function will
    never again create, update, or delete."""
    if meal.meal_type not in ("سناك1", "سناك2"):
        return
    settings_row = NutritionAISettings.get_solo()
    if meal.meal_type == "سناك1":
        food, pct = settings_row.default_snack1_food, settings_row.default_snack1_calorie_pct
    else:
        food, pct = settings_row.default_snack2_food, settings_row.default_snack2_calorie_pct
    if not food or not pct or not plan.calorie_target:
        return
    if meal.items.exclude(is_auto_snack=True).exists():
        return  # doctor already owns this slot with her own item(s) — never touch it
    if not food.calories_per_unit:
        return
    quantity = round((plan.calorie_target * pct / 100.0) / food.calories_per_unit, 1)
    if quantity <= 0:
        return
    values = dict(
        food=food, custom_food_name="", quantity=quantity, unit=food.unit,
        calories=food.calories_per_unit * quantity,
        protein=food.protein_per_unit * quantity,
        carbs=food.carbs_per_unit * quantity,
        fat=food.fat_per_unit * quantity,
        patient_visible=True, is_auto_snack=True,
    )
    auto_item = meal.items.filter(is_auto_snack=True).first()
    if auto_item:
        for field, value in values.items():
            setattr(auto_item, field, value)
        auto_item.save()
    else:
        MealItem.objects.create(meal=meal, order=0, **values)


def _get_plan_or_404(patient, plan_id):
    try:
        return patient.nutrition_plans.get(id=plan_id)
    except NutritionPlan.DoesNotExist:
        raise NotFound("الخطة الغذائية غير موجودة")


def _require_draft(plan):
    if plan.status != NutritionPlan.DRAFT:
        raise PermissionDenied("لا يمكن تعديل خطة معتمدة أو مؤرشفة — استخدم 'إنشاء نسخة معدّلة' لتعديلها")


# ---------------- NUTRITION AI ("إنشاء خطة بالذكاء الاصطناعي") ----------------
# See clinic/services/nutrition_ai/ for the provider abstraction, prompt,
# JSON-schema validation and anonymised-context builder. Everything here is
# orchestration + the two things that must never move out of Django: the
# doctor-only/Draft-only/high-risk gating, and turning a validated proposal
# into real Meal/MealItem rows with server-recomputed nutrition values.

NUTRITION_AI_PROPOSAL_SALT = "clinic.nutrition_ai.proposal"
NUTRITION_AI_PROPOSAL_MAX_AGE_SECONDS = 15 * 60  # doctor has 15 min to review+apply a given proposal


def _nutrition_ai_plan_targets(plan):
    """Server-side truth for calorie/macro targets — same computation the
    plan serializer already uses (NutritionPlanSerializer._macro_grams),
    duplicated here rather than imported to keep the AI service module
    independent of the serializer layer."""
    if plan.protein_grams_override:
        protein_g = plan.protein_grams_override
        _, carbs_g, fat_g = macros_from_percentages(plan.calorie_target, 0, plan.carbs_pct, plan.fat_pct)
    else:
        protein_g, carbs_g, fat_g = macros_from_percentages(plan.calorie_target, plan.protein_pct, plan.carbs_pct, plan.fat_pct)
    return {"calories": plan.calorie_target or 0, "protein": protein_g, "carbs": carbs_g, "fat": fat_g}


def _nutrition_ai_high_risk_reason(patient, plan):
    """Mirrors NutritionPlanSerializer.get_requires_special_pathway_notes —
    if any of these apply, the AI must never auto-generate a standard plan
    (spec: pregnant/lactating/eating-disorder risk/medically unstable/under
    18 all require a specialised clinical pathway, not a generic proposal)."""
    reasons = []
    if plan.is_pregnant:
        reasons.append("حامل")
    if plan.is_lactating:
        reasons.append("مرضعة")
    if plan.eating_disorder_risk:
        reasons.append("خطر اضطراب أكل")
    if plan.medically_unstable:
        reasons.append("عدم استقرار طبي")
    if patient.age and patient.age < PEDIATRIC_AGE_CUTOFF:
        reasons.append("تحت 18 سنة")
    if not reasons:
        return None
    return (
        "هذا المريض ضمن فئة تتطلب مساراً سريرياً خاصاً (" + "، ".join(reasons) + ") — "
        "لا يمكن توليد خطة قياسية تلقائياً بالذكاء الاصطناعي لهذه الحالة. "
        "يرجى بناء الخطة يدوياً وفق تقييم سريري متخصص وتوثيق ملاحظات المسار الخاص."
    )


def _nutrition_ai_sign_proposal(proposal, *, patient_id, plan_id, doctor_id):
    """Server-signed token embedding the FULL validated proposal — ai-apply
    only ever trusts what's inside this token, never a proposal re-sent as
    raw JSON in the apply request body, so nothing about it can be edited
    client-side between preview and apply without invalidating the
    signature. Uses Django's own SECRET_KEY-backed signing (no new
    dependency), same trust boundary as the JWT auth tokens already in use."""
    payload = {"patient_id": patient_id, "plan_id": plan_id, "doctor_id": doctor_id, "proposal": proposal}
    return signing.dumps(payload, salt=NUTRITION_AI_PROPOSAL_SALT)


def _nutrition_ai_verify_proposal(token, *, patient_id, plan_id, doctor_id):
    try:
        payload = signing.loads(token, salt=NUTRITION_AI_PROPOSAL_SALT, max_age=NUTRITION_AI_PROPOSAL_MAX_AGE_SECONDS)
    except signing.SignatureExpired:
        raise ValidationError({"detail": "انتهت صلاحية هذا المقترح — يرجى توليد مقترح جديد"})
    except signing.BadSignature:
        raise ValidationError({"detail": "رمز المقترح غير صالح"})
    if payload.get("patient_id") != patient_id or payload.get("plan_id") != plan_id or payload.get("doctor_id") != doctor_id:
        raise ValidationError({"detail": "رمز المقترح لا يطابق هذا المريض/الخطة/الطبيب"})
    return payload["proposal"]


def _nutrition_ai_log(patient, plan, doctor, *, req_status, provider="", model="", input_tokens=None, output_tokens=None, warning_count=0, error_category=""):
    return NutritionAIRequestLog.objects.create(
        patient=patient, plan=plan, doctor=doctor,
        provider=provider, model=model, status=req_status,
        input_tokens=input_tokens, output_tokens=output_tokens,
        warning_count=warning_count, error_category=error_category,
    )


class NutritionPlanAISuggestView(APIView):
    """POST — generates a PREVIEW-ONLY AI proposal. Never touches Meal/
    MealItem or the plan itself; the doctor must call ai-apply explicitly
    (with the returned proposal_token) to actually save anything."""

    def post(self, request, patient_id, plan_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        _require_draft(plan)

        high_risk = _nutrition_ai_high_risk_reason(patient, plan)
        if high_risk:
            _nutrition_ai_log(patient, plan, request.user, req_status=NutritionAIRequestLog.FAILED, error_category="high_risk_pathway")
            raise ValidationError({"detail": high_risk})

        # Basic abuse/cost guard — independent of the frontend's own
        # duplicate-click protection.
        recent_count = NutritionAIRequestLog.objects.filter(
            doctor=request.user, created_at__gte=timezone.now() - timedelta(hours=1),
        ).count()
        if recent_count >= settings.NUTRITION_AI_RATE_LIMIT_PER_HOUR:
            raise ValidationError({"detail": "تم تجاوز الحد المسموح به لطلبات الذكاء الاصطناعي خلال ساعة — يرجى المحاولة لاحقاً"})

        req = sz.NutritionAISuggestRequestSerializer(data=request.data)
        req.is_valid(raise_exception=True)
        opts = req.validated_data
        num_meals = min(opts["num_meals"], settings.NUTRITION_AI_MAX_MEALS)

        try:
            provider = get_nutrition_ai_provider()
        except NutritionAIError as exc:
            _nutrition_ai_log(patient, plan, request.user, req_status=NutritionAIRequestLog.FAILED, error_category=exc.category)
            raise ValidationError({"detail": exc.message})

        # Rotating-cycle length — computed ONCE here from the plan's own
        # duration fields and reused for both the prompt (context.py) and
        # the response validation below, so the AI is never validated
        # against a different number than it was told to target.
        cycle_length_days = compute_cycle_length_days(plan.duration_value, plan.duration_unit)

        active_foods = list(Food.objects.filter(is_active=True))
        context = build_ai_context(
            patient, plan,
            num_meals=num_meals, style=opts.get("style", ""), doctor_instructions=opts.get("doctor_instructions", ""),
            foods_queryset=active_foods, cycle_length_days=cycle_length_days,
        )

        foods_by_id = {f.id: f for f in active_foods}
        assessment = getattr(patient, "assessment", None)

        # One automatic retry when the model returns a response that PARSES
        # fine but validates as empty/invalid (e.g. a genuine real incident:
        # a completed — not truncated — response with just 301 output tokens
        # and zero meals, confirmed via NutritionAIRequestLog's token counts
        # for that request; not a timeout, the model just gave up instead of
        # attempting a best-effort plan). Gated to cycle_length_days == 1
        # only: a retry doubles worst-case wall time, and a multi-day
        # request's own per-call timeout (_scaled_limits in openai_provider)
        # already sits close to gunicorn's 90s worker timeout on its own —
        # doubling that would risk reintroducing the exact WORKER TIMEOUT
        # 500 this project already had to fix once. NEVER retries on
        # NutritionAIError (timeout/network/auth/rate-limit) — those are
        # either already slow (retrying only makes it slower) or not
        # something an immediate retry fixes.
        #
        # A single-day attempt's own HTTP timeout can itself be up to 60s
        # (NUTRITION_AI_TIMEOUT_SECONDS default), so a SUCCESSFUL-but-
        # invalid first attempt that happened to take, say, 55s would leave
        # a full fresh 60s-budget retry with nowhere near enough of
        # gunicorn's 90s left — that combination (slow-but-parseable first
        # attempt + validation failure) would silently reintroduce WORKER
        # TIMEOUT. _retry_start tracks elapsed wall time so the retry is
        # skipped (falling straight through to the first attempt's own
        # errors) whenever it wouldn't safely fit.
        SAFE_RETRY_ELAPSED_BUDGET_SECONDS = 25
        max_attempts = 2 if cycle_length_days == 1 else 1
        proposal, warnings, errors = None, [], []
        _retry_start = time.monotonic()
        for attempt in range(1, max_attempts + 1):
            if attempt > 1 and (time.monotonic() - _retry_start) > SAFE_RETRY_ELAPSED_BUDGET_SECONDS:
                break
            try:
                raw = provider.generate_plan(context)
            except NutritionAIError as exc:
                _nutrition_ai_log(
                    patient, plan, request.user, req_status=NutritionAIRequestLog.FAILED,
                    provider=provider.name, model=getattr(settings, "OPENAI_NUTRITION_MODEL", ""), error_category=exc.category,
                )
                raise ValidationError({"detail": exc.message})

            usage = raw.get("usage") or {}
            proposal, warnings, errors = validate_proposal(
                raw, foods_by_id=foods_by_id, targets=_nutrition_ai_plan_targets(plan),
                allergy_text=assessment.food_allergy if assessment else "",
                disliked_text=assessment.disliked_foods if assessment else "",
                max_meals=settings.NUTRITION_AI_MAX_MEALS, max_items_per_meal=settings.NUTRITION_AI_MAX_ITEMS_PER_MEAL,
                calorie_tolerance_pct=settings.NUTRITION_AI_CALORIE_TOLERANCE_PCT,
                macro_tolerance_pct=settings.NUTRITION_AI_MACRO_TOLERANCE_PCT,
                cycle_length_days=cycle_length_days,
            )
            if not errors:
                break

        if errors:
            _nutrition_ai_log(
                patient, plan, request.user, req_status=NutritionAIRequestLog.FAILED,
                provider=provider.name, model=getattr(settings, "OPENAI_NUTRITION_MODEL", ""),
                input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
                warning_count=len(warnings), error_category="validation_failed",
            )
            raise ValidationError({"detail": "المقترح الناتج من الذكاء الاصطناعي غير صالح: " + "؛ ".join(errors[:5])})

        _nutrition_ai_log(
            patient, plan, request.user, req_status=NutritionAIRequestLog.SUCCESSFUL,
            provider=provider.name, model=getattr(settings, "OPENAI_NUTRITION_MODEL", ""),
            input_tokens=usage.get("input_tokens"), output_tokens=usage.get("output_tokens"),
            warning_count=len(warnings),
        )
        token = _nutrition_ai_sign_proposal(proposal, patient_id=patient.id, plan_id=plan.id, doctor_id=request.user.id)
        return Response({
            "proposal": proposal,
            "warnings": warnings,
            "proposal_token": token,
            "usage": usage,
        })


class NutritionPlanAIApplyView(APIView):
    """POST {"proposal_token": "..."} — the ONLY way an AI proposal's meal
    items actually get saved. Re-validates everything against a fresh Food
    query (never trusts anything cached in the token beyond the proposal
    shape itself) and recomputes every nutrition value server-side before
    writing, inside one atomic transaction."""

    def post(self, request, patient_id, plan_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        _require_draft(plan)

        req = sz.NutritionAIApplyRequestSerializer(data=request.data)
        req.is_valid(raise_exception=True)
        proposal = _nutrition_ai_verify_proposal(
            req.validated_data["proposal_token"], patient_id=patient.id, plan_id=plan.id, doctor_id=request.user.id,
        )

        foods_by_id = {f.id: f for f in Food.objects.filter(is_active=True)}
        assessment = getattr(patient, "assessment", None)
        # Re-derived from the plan's CURRENT duration rather than trusted
        # from the token — if the doctor changed "المدة" between ai-suggest
        # and ai-apply, a day_number the old cycle used but the new one no
        # longer covers correctly fails validation below (same "did
        # anything relevant change" recheck philosophy as foods_by_id).
        cycle_length_days = compute_cycle_length_days(plan.duration_value, plan.duration_unit)
        # Re-validate the ALREADY-normalized proposal against a fresh
        # catalogue snapshot — validate_proposal() accepts its own normalized
        # output unchanged (same shape), so this doubles as a straightforward
        # "did anything relevant change since ai-suggest" recheck (e.g. a
        # food got deactivated in the meantime).
        proposal, warnings, errors = validate_proposal(
            proposal, foods_by_id=foods_by_id, targets=_nutrition_ai_plan_targets(plan),
            allergy_text=assessment.food_allergy if assessment else "",
            disliked_text=assessment.disliked_foods if assessment else "",
            max_meals=settings.NUTRITION_AI_MAX_MEALS, max_items_per_meal=settings.NUTRITION_AI_MAX_ITEMS_PER_MEAL,
            calorie_tolerance_pct=settings.NUTRITION_AI_CALORIE_TOLERANCE_PCT,
            macro_tolerance_pct=settings.NUTRITION_AI_MACRO_TOLERANCE_PCT,
            cycle_length_days=cycle_length_days,
        )
        if errors:
            raise ValidationError({"detail": "تعذّر تطبيق المقترح: " + "؛ ".join(errors[:5]) + " — يرجى توليد مقترح جديد"})

        with transaction.atomic():
            # Re-check Draft status inside the transaction too — belt and
            # braces against a concurrent approve/archive between the GET
            # that rendered the preview and this POST.
            plan.refresh_from_db()
            _require_draft(plan)

            # Keyed by (meal_type, day_number) rather than just meal_type —
            # a manually-built Draft always has exactly the 5 fixed
            # meal_type rows at day_number=1 (from _create_plan_with_meals),
            # which get reused/updated in place exactly as before when the
            # proposal is a single day (cycle_length_days == 1, the common
            # case). A multi-day proposal needs additional Meal rows for
            # day_number 2..cycle_length_days, created on demand here — and
            # any (meal_type, day_number) row from a PREVIOUS apply that
            # this new proposal no longer covers (e.g. the doctor
            # regenerated with a shorter duration/cycle) gets deleted so
            # nothing stale is left behind.
            existing_meals = {(m.meal_type, m.day_number): m for m in plan.meals.all()}
            keep_keys = set()
            for meal_data in proposal["meals"]:
                key = (meal_data["meal_type"], meal_data["day_number"])
                keep_keys.add(key)
                meal = existing_meals.get(key)
                if meal is None:
                    meal = Meal.objects.create(
                        plan=plan, meal_type=meal_data["meal_type"], day_number=meal_data["day_number"],
                        order=MEAL_TYPES_ORDER.index(meal_data["meal_type"]),
                    )
                    existing_meals[key] = meal
                meal.time = datetime.strptime(meal_data["time"], "%H:%M").time() if meal_data["time"] else None
                meal.save(update_fields=["time"])
                meal.items.all().delete()
                for item_data in meal_data["items"]:
                    food = foods_by_id.get(item_data["food_id"]) if item_data["food_id"] else None
                    if food:
                        calories = round(food.calories_per_unit * item_data["quantity"], 1)
                        protein = round(food.protein_per_unit * item_data["quantity"], 1)
                        carbs = round(food.carbs_per_unit * item_data["quantity"], 1)
                        fat = round(food.fat_per_unit * item_data["quantity"], 1)
                    else:
                        # Custom food — never invent nutrition values; the
                        # doctor fills these in manually afterward via the
                        # existing meal-item editor, same as any other
                        # custom item added by hand.
                        calories = protein = carbs = fat = 0
                    MealItem.objects.create(
                        meal=meal, food=food,
                        custom_food_name=item_data["custom_food_name"],
                        quantity=item_data["quantity"], unit=item_data["unit"], food_state=item_data["food_state"],
                        calories=calories, protein=protein, carbs=carbs, fat=fat,
                        alternative_text=item_data["alternative_text"], instructions=item_data["instructions"],
                        patient_visible=item_data["patient_visible"], order=item_data["order"],
                    )

            # Prune stale extra-day rows from an EARLIER apply that this
            # proposal no longer covers (e.g. regenerated with a shorter
            # cycle). day_number == 1 rows are never pruned here — those are
            # the plan's permanent 5 fixed meal-type rows created up front
            # by _create_plan_with_meals, and a meal_type simply absent from
            # this proposal (e.g. the doctor picked fewer than 5 meal types)
            # has always been left untouched rather than deleted, same as
            # before this multi-day feature existed.
            for key, meal in list(existing_meals.items()):
                if key not in keep_keys and key[1] > 1:
                    meal.delete()

            _nutrition_ai_log(patient, plan, request.user, req_status=NutritionAIRequestLog.APPLIED, warning_count=len(warnings))

        plan = patient.nutrition_plans.prefetch_related("meals__items").get(id=plan.id)
        return Response({
            "plan": sz.NutritionPlanSerializer(plan, context={"request": request}).data,
            "warnings": warnings,
        })


class FoodListCreateView(APIView):
    def get(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        foods = Food.objects.filter(is_active=True)
        return Response(sz.FoodSerializer(foods, many=True).data)

    def post(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        serializer = sz.FoodSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        food = serializer.save(created_by=request.user)
        return Response(sz.FoodSerializer(food).data, status=status.HTTP_201_CREATED)


class NutritionPlanListCreateView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        if request.user.role == "patient":
            plans = patient.nutrition_plans.filter(status=NutritionPlan.ACTIVE)
        elif request.user.role == "doctor":
            plans = patient.nutrition_plans.all()
        else:
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        plans = plans.prefetch_related("meals__items")
        return Response(sz.NutritionPlanSerializer(plans, many=True, context={"request": request}).data)

    def post(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.NutritionPlanSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        plan = _create_plan_with_meals(patient, serializer.validated_data, request.user)
        plan = patient.nutrition_plans.prefetch_related("meals__items").get(id=plan.id)
        return Response(sz.NutritionPlanSerializer(plan, context={"request": request}).data, status=status.HTTP_201_CREATED)


class NutritionPlanDetailView(APIView):
    def get(self, request, patient_id, plan_id):
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        if request.user.role == "patient" and plan.status != NutritionPlan.ACTIVE:
            raise PermissionDenied("غير مصرح بعرض هذه الخطة")
        return Response(sz.NutritionPlanSerializer(plan, context={"request": request}).data)

    def put(self, request, patient_id, plan_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        _require_draft(plan)

        serializer = sz.NutritionPlanSerializer(plan, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data
        if "activity_level" in data and data["activity_level"] != plan.activity_level:
            data["bmr"], data["tdee"] = _snapshot_bmr_tdee(patient, data["activity_level"])
        plan = serializer.save(**{k: data[k] for k in ("bmr", "tdee") if k in data})
        if "calorie_target" in data:
            # Keep the percentage-of-calories سناك1/سناك2 defaults in sync
            # with whatever target this save just set — see
            # _sync_auto_snack's docstring. No-op for any slot the doctor
            # has already made her own.
            for meal in plan.meals.filter(meal_type__in=("سناك1", "سناك2")):
                _sync_auto_snack(meal, plan)
        return Response(sz.NutritionPlanSerializer(plan).data)


class NutritionPlanActionView(APIView):
    """Handles the plan-level actions from the spec's 'Plan actions' row:
    approve (lock + auto-archive any other Active plan for this patient),
    archive, duplicate (clone as a new Draft, version resets to 1, no
    parent), and revise (clone as a new Draft version+1 with parent_plan set
    — the only way to edit an Active/Archived plan's content)."""
    def post(self, request, patient_id, plan_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        action = request.data.get("action")

        if action == "approve":
            _require_draft(plan)
            serialized = sz.NutritionPlanSerializer(plan).data
            errors = {}
            if serialized["requires_target_reason"] and not (plan.target_reason or "").strip():
                errors["target_reason"] = "الفرق عن TDEE كبير — الرجاء توضيح السبب السريري قبل الاعتماد"
            if serialized["requires_special_pathway_notes"] and not (plan.special_pathway_notes or "").strip():
                errors["special_pathway_notes"] = "المريض ضمن فئة تتطلب مساراً سريرياً خاصاً (حمل/رضاعة/خطر اضطراب أكل/عدم استقرار طبي/تحت 18 سنة) — الرجاء توثيق الملاحظات قبل الاعتماد"
            if errors:
                raise ValidationError(errors)
            patient.nutrition_plans.filter(status=NutritionPlan.ACTIVE).update(status=NutritionPlan.ARCHIVED)
            plan.status = NutritionPlan.ACTIVE
            plan.approved_at = timezone.now()
            plan.save(update_fields=["status", "approved_at"])

        elif action == "archive":
            plan.status = NutritionPlan.ARCHIVED
            plan.save(update_fields=["status"])

        elif action in ("duplicate", "revise"):
            is_revise = action == "revise"
            new_plan = NutritionPlan.objects.create(
                patient=patient,
                created_by=request.user,
                version=(plan.version + 1) if is_revise else 1,
                parent_plan=plan if is_revise else None,
                name=plan.name, start_date=plan.start_date,
                duration_value=plan.duration_value, duration_unit=plan.duration_unit,
                treatment_objective=plan.treatment_objective,
                activity_level=plan.activity_level, bmr=plan.bmr, tdee=plan.tdee,
                calorie_target=plan.calorie_target, target_reason=plan.target_reason,
                protein_pct=plan.protein_pct, carbs_pct=plan.carbs_pct, fat_pct=plan.fat_pct,
                protein_grams_override=plan.protein_grams_override,
                is_pregnant=plan.is_pregnant, is_lactating=plan.is_lactating,
                eating_disorder_risk=plan.eating_disorder_risk, medically_unstable=plan.medically_unstable,
                special_pathway_notes=plan.special_pathway_notes,
                plan_notes=plan.plan_notes, patient_notes=plan.patient_notes,
            )
            for meal in plan.meals.all():
                new_meal = Meal.objects.create(plan=new_plan, meal_type=meal.meal_type, time=meal.time, order=meal.order)
                for item in meal.items.all():
                    MealItem.objects.create(
                        meal=new_meal, food=item.food, custom_food_name=item.custom_food_name,
                        quantity=item.quantity, unit=item.unit, food_state=item.food_state,
                        calories=item.calories, protein=item.protein, carbs=item.carbs, fat=item.fat,
                        alternative_text=item.alternative_text, instructions=item.instructions,
                        patient_visible=item.patient_visible, order=item.order,
                        is_auto_snack=item.is_auto_snack,
                    )
            plan = new_plan
        else:
            raise ValidationError({"action": "إجراء غير معروف"})

        plan = patient.nutrition_plans.prefetch_related("meals__items").get(id=plan.id)
        return Response(sz.NutritionPlanSerializer(plan).data)


class MealDetailView(APIView):
    def put(self, request, patient_id, plan_id, meal_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        _require_draft(plan)
        try:
            meal = plan.meals.get(id=meal_id)
        except Meal.DoesNotExist:
            raise NotFound("الوجبة غير موجودة")
        serializer = sz.MealSerializer(meal, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)


class MealItemListCreateView(APIView):
    def post(self, request, patient_id, plan_id, meal_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan = _get_plan_or_404(patient, plan_id)
        _require_draft(plan)
        try:
            meal = plan.meals.get(id=meal_id)
        except Meal.DoesNotExist:
            raise NotFound("الوجبة غير موجودة")
        serializer = sz.MealItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save(meal=meal)
        return Response(sz.MealItemSerializer(item).data, status=status.HTTP_201_CREATED)


class MealItemDetailView(APIView):
    def _get_item(self, patient, plan_id, meal_id, item_id):
        plan = _get_plan_or_404(patient, plan_id)
        try:
            return plan, MealItem.objects.get(id=item_id, meal_id=meal_id, meal__plan=plan)
        except MealItem.DoesNotExist:
            raise NotFound("الصنف غير موجود")

    def put(self, request, patient_id, plan_id, meal_id, item_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan, item = self._get_item(patient, plan_id, meal_id, item_id)
        _require_draft(plan)
        if item.is_auto_snack and any(k in request.data for k in ("quantity", "food", "custom_food_name")):
            # Doctor is deliberately editing what she's served/quantity for
            # a system-generated سناك1/سناك2 item — it stops being
            # auto-managed from here on (_sync_auto_snack will never touch
            # it again, even if the plan's calorie_target changes later).
            item.is_auto_snack = False
            item.save(update_fields=["is_auto_snack"])
        serializer = sz.MealItemSerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, patient_id, plan_id, meal_id, item_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        plan, item = self._get_item(patient, plan_id, meal_id, item_id)
        _require_draft(plan)
        item.delete()
        return Response({"ok": True})


# ---------------- FOLLOW-UP RECORD ----------------

class FollowUpRecordView(APIView):
    """Doctor's clinical follow-up file. Viewable by both roles (read-only
    for the patient); only a doctor may create/edit it."""

    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        record, _ = FollowUpRecord.objects.get_or_create(patient=patient)
        return Response(sz.FollowUpRecordSerializer(record).data)

    def put(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        patient = get_patient_or_403(request, patient_id)
        record, _ = FollowUpRecord.objects.get_or_create(patient=patient)

        serializer = sz.FollowUpRecordSerializer(record, data=request.data)
        serializer.is_valid(raise_exception=True)
        record = serializer.save(created_by=request.user)

        # Setting "المتابعة بعد ___ يوم/أسبوع" here is how doctors/secretaries
        # actually expect to book the next visit — not just an informational
        # estimate. So automatically (re)book the real appointment (same
        # fields the secretary's "حفظ الموعد" button sets) from today +
        # the interval, so it shows up immediately on the secretary dashboard
        # without a second manual step. Only acts when an interval was given;
        # clearing it back to 0 doesn't touch any appointment already booked.
        if record.followup_interval_value and record.followup_interval_value > 0:
            days = (
                record.followup_interval_value * 7
                if record.followup_interval_unit == "أسبوع"
                else record.followup_interval_value
            )
            # Wall-clock convention (see clinic/visit_time.py), like every
            # other appointment, so reminders show the right clock time.
            schedule_visit(patient, (wallclock_now() + timedelta(days=days)).replace(second=0, microsecond=0),
                           by=request.user)

        return Response(sz.FollowUpRecordSerializer(record).data)


# ---------------- APPOINTMENT SCHEDULING ----------------
# Doctor/secretary-only: (re)schedule a patient's next visit date+time, and
# mark them as checked-in/arrived. Powers the front-desk schedule and the
# "patient hasn't arrived" red alert on the secretary/doctor dashboards.

class AppointmentView(APIView):
    def put(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.AppointmentUpdateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        visit_time = data.get("visit_time") or datetime.min.time()
        # Each booking is its own ClinicVisit (history kept); the service
        # also mirrors it into Assessment exactly as this view used to.
        visit = schedule_visit(patient, timezone.make_aware(datetime.combine(data["visit_date"], visit_time)),
                               by=request.user)
        assessment = Assessment.objects.get(patient=patient)

        return Response({
            "visit_date": assessment.visit_date,
            "checked_in": assessment.checked_in,
            "appointment_booked": assessment.appointment_booked,
            "visit_id": visit.id,
        })

    def post(self, request, patient_id):
        # Mark the patient as arrived — dismisses the "hasn't shown up" alert.
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        patient = get_patient_or_403(request, patient_id)
        visit_id = request.data.get("visit_id")
        try:
            visit_id = int(visit_id) if visit_id not in (None, "") else None
        except (TypeError, ValueError):
            raise ValidationError({"detail": "visit_id غير صالح"})
        visit = check_in(patient, by=request.user, visit_id=visit_id)
        assessment = Assessment.objects.get(patient=patient)
        return Response({"visit_date": assessment.visit_date, "checked_in": assessment.checked_in, "visit_id": visit.id})


# ---------------- PROGRESS ----------------

class ProgressListView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        entries = patient.progress_entries.order_by("date")
        return Response(sz.ProgressEntrySerializer(entries, many=True).data)

    def post(self, request, patient_id):
        # Secretary can also log a follow-up weigh-in from her consolidated
        # "ملف المتابعة" tab (متابعة وزن) — deletion stays doctor-only below.
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.ProgressEntryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        height = patient.assessment.height if hasattr(patient, "assessment") else 0
        bmi, _ = compute_bmi(data["weight"], height)

        entry = ProgressEntry.objects.create(
            patient=patient,
            weight=data["weight"],
            bmi=bmi,
            notes=data.get("notes", ""),
            commitment=data.get("commitment", ""),
            created_by=request.user,
        )
        return Response(sz.ProgressEntrySerializer(entry).data, status=status.HTTP_201_CREATED)


class ProgressDeleteView(APIView):
    def delete(self, request, patient_id, entry_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        ProgressEntry.objects.filter(id=entry_id, patient=patient).delete()
        return Response({"ok": True})


# ---------------- MOUNJARO DOSE TRACKING ----------------
# Weekly weight + dose log for patients on Mounjaro. Both doctor and
# secretary can log entries and adjust the dose (full parity — the
# secretary is often the one doing the weekly weigh-in/injection); the
# patient can only view their own log read-only. A secretary deleting an
# entry must document why — logged to MounjaroCorrectionLog, doctor-only
# visible — a doctor's own deletions need no reason and aren't logged.

def _with_chosen_day(current_dt, new_day):
    """Return current_dt moved to the calendar day new_day (clinic time zone),
    keeping its time of day so newest-first ordering stays stable within a day."""
    local = current_dt.astimezone(sz.CLINIC_TZ)
    return local.replace(year=new_day.year, month=new_day.month, day=new_day.day)


class MounjaroDoseListView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        entries = patient.mounjaro_doses.order_by("-date")  # newest first
        return Response(sz.MounjaroDoseSerializer(entries, many=True).data)

    def post(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.MounjaroDoseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry = MounjaroDose.objects.create(
            patient=patient,
            weight=data["weight"],
            dose_mg=data["dose_mg"],
            notes=data.get("notes", ""),
            created_by=request.user,
        )
        # Doctor and secretary may both choose the date (past or future).
        if data.get("date"):
            entry.date = _with_chosen_day(entry.date, data["date"])
            entry.save(update_fields=["date"])
        return Response(sz.MounjaroDoseSerializer(entry).data, status=status.HTTP_201_CREATED)


class MounjaroDoseDetailView(APIView):
    # Doctor and secretary may add and edit entries; deleting is doctor-only.
    def put(self, request, patient_id, entry_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("تعديل سجل موجود متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = MounjaroDose.objects.get(id=entry_id, patient=patient)
        except MounjaroDose.DoesNotExist:
            raise NotFound("السجل غير موجود")

        serializer = sz.MounjaroDoseCreateSerializer(
            data=request.data, context={"current_dose": entry.dose_mg}
        )
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry.weight = data["weight"]
        entry.dose_mg = data["dose_mg"]
        entry.notes = data.get("notes", "")
        fields = ["weight", "dose_mg", "notes"]
        new_day = data.get("date")
        # The server runs in UTC but the clinic (and the date the doctor
        # sees/picks in the browser) is Baghdad time — compare in that zone.
        local = entry.date.astimezone(sz.CLINIC_TZ)
        if new_day and new_day != local.date():
            # Move the entry to the chosen day, keeping its original time of
            # day so the newest-first ordering stays stable within a day.
            entry.date = local.replace(year=new_day.year, month=new_day.month, day=new_day.day)
            fields.append("date")
        entry.save(update_fields=fields)
        return Response(sz.MounjaroDoseSerializer(entry).data)

    def delete(self, request, patient_id, entry_id):
        if request.user.role != "doctor":
            raise PermissionDenied("حذف السجل متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = MounjaroDose.objects.get(id=entry_id, patient=patient)
        except MounjaroDose.DoesNotExist:
            return Response({"ok": True})

        if request.user.role == "secretary":
            reason = request.data.get("reason", "").strip()
            if not reason:
                raise ValidationError({"reason": "سبب حذف/تصحيح السجل مطلوب"})
            MounjaroCorrectionLog.objects.create(
                patient=patient,
                actor=request.user,
                original_date=entry.date,
                original_weight=entry.weight,
                original_dose_mg=entry.dose_mg,
                reason=reason,
            )

        entry.delete()
        return Response({"ok": True})


class MounjaroCorrectionLogListView(APIView):
    def get(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("سجل التصحيحات متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        logs = patient.mounjaro_corrections.select_related("actor")
        return Response(sz.MounjaroCorrectionLogSerializer(logs, many=True).data)


# ---------------- OZEMPIC DOSE TRACKING ----------------
# Exact structural mirror of MOUNJARO DOSE TRACKING above, for the
# secretary's consolidated "ملف المتابعة" tab (متابعة أوزمبك). Same
# permission model: doctor+secretary can add, only doctor can edit in
# place, secretary deletions require a documented reason logged to
# OzempicCorrectionLog (doctor-only visible), doctor deletions are
# unlogged.

class OzempicDoseListView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        entries = patient.ozempic_doses.order_by("-date")  # newest first
        return Response(sz.OzempicDoseSerializer(entries, many=True).data)

    def post(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.OzempicDoseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry = OzempicDose.objects.create(
            patient=patient,
            weight=data["weight"],
            dose_mg=data["dose_mg"],
            pen_strength=data.get("pen_strength", ""),
            notes=data.get("notes", ""),
            created_by=request.user,
        )
        return Response(sz.OzempicDoseSerializer(entry).data, status=status.HTTP_201_CREATED)


class OzempicDoseDetailView(APIView):
    def put(self, request, patient_id, entry_id):
        if request.user.role != "doctor":
            raise PermissionDenied("تعديل سجل موجود متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = OzempicDose.objects.get(id=entry_id, patient=patient)
        except OzempicDose.DoesNotExist:
            raise NotFound("السجل غير موجود")

        serializer = sz.OzempicDoseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry.weight = data["weight"]
        entry.dose_mg = data["dose_mg"]
        entry.pen_strength = data.get("pen_strength", "")
        entry.notes = data.get("notes", "")
        entry.save(update_fields=["weight", "dose_mg", "pen_strength", "notes"])
        return Response(sz.OzempicDoseSerializer(entry).data)

    def delete(self, request, patient_id, entry_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = OzempicDose.objects.get(id=entry_id, patient=patient)
        except OzempicDose.DoesNotExist:
            return Response({"ok": True})

        if request.user.role == "secretary":
            reason = request.data.get("reason", "").strip()
            if not reason:
                raise ValidationError({"reason": "سبب حذف/تصحيح السجل مطلوب"})
            OzempicCorrectionLog.objects.create(
                patient=patient,
                actor=request.user,
                original_date=entry.date,
                original_weight=entry.weight,
                original_dose_mg=entry.dose_mg,
                reason=reason,
            )

        entry.delete()
        return Response({"ok": True})


class OzempicCorrectionLogListView(APIView):
    def get(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("سجل التصحيحات متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        logs = patient.ozempic_corrections.select_related("actor")
        return Response(sz.OzempicCorrectionLogSerializer(logs, many=True).data)


# ---------------- RETATRUTIDE DOSE TRACKING ----------------
# Exact structural mirror of MOUNJARO DOSE TRACKING above, for the
# secretary's consolidated "ملف المتابعة" tab (متابعة ريتاتروتايد). Same
# permission model: doctor+secretary can add, only doctor can edit in
# place, secretary deletions require a documented reason logged to
# RetatrutideCorrectionLog (doctor-only visible), doctor deletions are
# unlogged.

class RetatrutideDoseListView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        entries = patient.retatrutide_doses.order_by("-date")  # newest first
        return Response(sz.RetatrutideDoseSerializer(entries, many=True).data)

    def post(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.RetatrutideDoseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry = RetatrutideDose.objects.create(
            patient=patient,
            weight=data["weight"],
            dose_mg=data["dose_mg"],
            notes=data.get("notes", ""),
            created_by=request.user,
        )
        # Doctor and secretary may both choose the date (past or future).
        if data.get("date"):
            entry.date = _with_chosen_day(entry.date, data["date"])
            entry.save(update_fields=["date"])
        return Response(sz.RetatrutideDoseSerializer(entry).data, status=status.HTTP_201_CREATED)


class RetatrutideDoseDetailView(APIView):
    def put(self, request, patient_id, entry_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("تعديل سجل موجود متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = RetatrutideDose.objects.get(id=entry_id, patient=patient)
        except RetatrutideDose.DoesNotExist:
            raise NotFound("السجل غير موجود")

        serializer = sz.RetatrutideDoseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry.weight = data["weight"]
        entry.dose_mg = data["dose_mg"]
        entry.notes = data.get("notes", "")
        fields = ["weight", "dose_mg", "notes"]
        new_day = data.get("date")
        if new_day and new_day != entry.date.astimezone(sz.CLINIC_TZ).date():
            entry.date = _with_chosen_day(entry.date, new_day)
            fields.append("date")
        entry.save(update_fields=fields)
        return Response(sz.RetatrutideDoseSerializer(entry).data)

    def delete(self, request, patient_id, entry_id):
        if request.user.role != "doctor":
            raise PermissionDenied("حذف السجل متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            entry = RetatrutideDose.objects.get(id=entry_id, patient=patient)
        except RetatrutideDose.DoesNotExist:
            return Response({"ok": True})

        if request.user.role == "secretary":
            reason = request.data.get("reason", "").strip()
            if not reason:
                raise ValidationError({"reason": "سبب حذف/تصحيح السجل مطلوب"})
            RetatrutideCorrectionLog.objects.create(
                patient=patient,
                actor=request.user,
                original_date=entry.date,
                original_weight=entry.weight,
                original_dose_mg=entry.dose_mg,
                reason=reason,
            )

        entry.delete()
        return Response({"ok": True})


class RetatrutideCorrectionLogListView(APIView):
    def get(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("سجل التصحيحات متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        logs = patient.retatrutide_corrections.select_related("actor")
        return Response(sz.RetatrutideCorrectionLogSerializer(logs, many=True).data)


# ---------------- HEALTH STATUS NOTES ----------------
# Simple free-text log for the secretary's consolidated "ملف المتابعة" tab
# (متابعة حالة صحية) — both doctor and secretary can add/view; append-only,
# no edit/delete (same create-only spirit as ProgressEntry/LabTestEntry).

class HealthStatusNoteListView(APIView):
    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        notes = patient.health_status_notes.select_related("created_by")
        return Response(sz.HealthStatusNoteSerializer(notes, many=True).data)

    def post(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)
        note_text = request.data.get("note", "").strip()
        if not note_text:
            raise ValidationError({"note": "الملاحظة مطلوبة"})
        note = HealthStatusNote.objects.create(patient=patient, note=note_text, created_by=request.user)
        return Response(sz.HealthStatusNoteSerializer(note).data, status=status.HTTP_201_CREATED)


# ---------------- NEXT FOLLOW-UP DATE ----------------
# A simple, separate "موعد المتابعة القادمة" note field on Patient — distinct
# from Assessment.visit_date/appointment_booked (the actual appointment-
# booking mechanism used elsewhere). Secretary-managed from her
# consolidated "ملف المتابعة" tab.

class NextFollowupDateView(APIView):
    def put(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح للطبيب أو السكرتيرة فقط")
        patient = get_patient_or_403(request, patient_id)
        serializer = sz.NextFollowupDateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        patient.next_followup_date = serializer.validated_data["next_followup_date"]
        patient.save(update_fields=["next_followup_date"])
        return Response({"next_followup_date": patient.next_followup_date})


# ---------------- LAB TEST TRACKING (monthly, doctor-only) ----------------
# Labs get repeated roughly every month, so this is a historical log (like
# ProgressEntry/MounjaroDose) rather than a single overwritten snapshot.
# Unlike those, this is doctor-only end to end — not shown to the patient.

class LabTestEntryListView(APIView):
    def get(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        entries = patient.lab_test_entries.order_by("date")
        return Response(sz.LabTestEntrySerializer(entries, many=True).data)

    def post(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)

        serializer = sz.LabTestEntryCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        entry = LabTestEntry.objects.create(
            patient=patient,
            lab_results=data.get("lab_results", {}),
            other_notes=data.get("other_notes", ""),
            created_by=request.user,
        )
        return Response(sz.LabTestEntrySerializer(entry).data, status=status.HTTP_201_CREATED)


class LabTestEntryDeleteView(APIView):
    def delete(self, request, patient_id, entry_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        LabTestEntry.objects.filter(id=entry_id, patient=patient).delete()
        return Response({"ok": True})


# ---------------- DOCTOR NOTES ----------------
# Written by the doctor, but visible (read-only) to the patient on their own
# profile. Only a doctor may create, edit, or delete a note.

class NotesListView(APIView):
    def get(self, request, patient_id):
        # get_patient_or_403 already restricts a patient to their own record;
        # a doctor may view any patient's notes.
        patient = get_patient_or_403(request, patient_id)
        notes = patient.notes.order_by("-created_at")
        return Response(sz.DoctorNoteSerializer(notes, many=True).data)

    def post(self, request, patient_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        note_text = request.data.get("note", "").strip()
        if not note_text:
            raise ValidationError({"note": "الملاحظة مطلوبة"})
        note = DoctorNote.objects.create(patient=patient, note=note_text, created_by=request.user)
        return Response(sz.DoctorNoteSerializer(note).data, status=status.HTTP_201_CREATED)


class NoteDetailView(APIView):
    def put(self, request, patient_id, note_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        note_text = request.data.get("note", "").strip()
        if not note_text:
            raise ValidationError({"note": "الملاحظة مطلوبة"})
        try:
            note = DoctorNote.objects.get(id=note_id, patient=patient)
        except DoctorNote.DoesNotExist:
            raise NotFound("الملاحظة غير موجودة")
        note.note = note_text
        note.save()
        return Response(sz.DoctorNoteSerializer(note).data)

    def delete(self, request, patient_id, note_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        DoctorNote.objects.filter(id=note_id, patient=patient).delete()
        return Response({"ok": True})


# ---------------- DOCTOR DASHBOARD — PERIOD STATS ----------------
# Powers the doctor dashboard's "إحصائيات الفترة" section: activity counts
# filterable by week / month / year, computed from whatever dated record
# best represents each metric (see comments below).

class DoctorDashboardStatsView(APIView):
    """Doctor's summary indicators. Attendance comes from ClinicVisit
    (clinic/visit_stats.py) — never from patient registration, file opens,
    follow-up record edits, ProgressEntry or invoices.

    Periods: legacy rolling week/month/year (last 7/30/365 days), Baghdad
    calendar today/this_week/this_month/this_year, or date_from/date_to.
    Every key the old version returned is still returned; BMI/goal keys now
    describe patients who actually attended, by their latest assessment."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        from bodycontour.models import ContourSession
        from .visit_stats import attendance_stats, attended_patient_ids, window_for

        try:
            w = window_for(request.query_params)
        except ValueError:
            raise ValidationError({"detail": "صيغة التاريخ غير صحيحة (YYYY-MM-DD)"})
        stats = attendance_stats(w)
        attended_ids = list(attended_patient_ids(w))

        # BMI classes and treatment goals — attended patients only, by their
        # latest measurement (follow-up weigh-in, else the assessment form).
        obese = overweight = normal = underweight = 0
        goal_counts = {"نزول وزن": 0, "زيادة وزن": 0, "تثبيت": 0, "تحسين صحي": 0}
        for pt in Patient.objects.filter(id__in=attended_ids).select_related("assessment"):
            last_entry = pt.progress_entries.order_by("-date").first()
            assessment = getattr(pt, "assessment", None)
            bmi = last_entry.bmi if last_entry else (assessment.bmi if assessment else None)
            if bmi:
                if bmi >= 30:
                    obese += 1
                elif bmi >= 25:
                    overweight += 1
                elif bmi >= 18.5:
                    normal += 1
                else:
                    underweight += 1
            if assessment and assessment.goal_type in goal_counts:
                goal_counts[assessment.goal_type] += 1

        def dosed(model):
            return (model.objects.filter(date__gte=w.event_lo, date__lt=w.event_hi, dose_mg__gt=0)
                    .values("patient_id").distinct().count())

        # Diet / fat-dissolving have no dated log, so count attended patients
        # whose follow-up file has them (a file edit alone is not attendance).
        attended_followups = FollowUpRecord.objects.filter(patient_id__in=attended_ids)
        contour_ids = set(ContourSession.objects.filter(
            status=ContourSession.COMPLETED, session_date__gte=w.d_from, session_date__lte=w.d_to,
        ).values_list("patient_id", flat=True))
        fat_burning_ids = {f.patient_id for f in attended_followups
                           if f.treatment_fat_burning_sessions or "إبر تذويب" in (f.treatment_injections or [])}

        return Response({
            "period": w.label,
            "date_from": w.d_from,
            "date_to": w.d_to,
            **stats,
            # ---- legacy keys (kept for older consumers) ----
            "total_patients": stats["registered_patients"],
            "bmi_basis": "attended_latest_assessment",
            "obese": obese,
            "overweight": overweight,
            "normal": normal,
            "underweight": underweight,
            "goal_loss": goal_counts["نزول وزن"],
            "goal_gain": goal_counts["زيادة وزن"],
            "goal_maintain": goal_counts["تثبيت"],
            "goal_health": goal_counts["تحسين صحي"],
            "bookings": (stats["confirmed_appointments"] + stats["no_show_appointments"]
                         + (stats["actual_visits"] - stats["walk_in_visits"])),
            "followups": stats["returning_patients"],
            "mounjaro": dosed(MounjaroDose),
            "ozempic": dosed(OzempicDose),
            "retatrutide": dosed(RetatrutideDose),
            "diet": sum(1 for f in attended_followups if (f.diet_type or "").strip()),
            "fat_burning": len(fat_burning_ids | contour_ids),
            "body_contouring": len(contour_ids),
        })


# ---------------- TREATMENTS PAGE (صفحة العلاجات) ----------------
# Simple catalog managed from /admin and printed on the clinic's A5
# prescription paper from frontend/doctor/treatments.html.

class TreatmentListView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        qs = Treatment.objects.filter(is_active=True).order_by("sort_order", "name")
        return Response([
            {"id": t.id, "name": t.name, "details": t.details} for t in qs
        ])


def _treatment_record_json(r):
    return {
        "id": r.id,
        "rx_date": r.rx_date.isoformat(),
        "items": r.items or [],
        "extra_notes": r.extra_notes,
        "created_by": r.created_by.full_name if r.created_by_id else "",
        "created_at": r.created_at.isoformat(),
    }


def _clean_treatment_payload(data):
    """Validate/clean the body shared by create (POST) and edit (PUT):
    returns (items, rx_date, extra_notes). Items are a snapshot list of
    {name, count, time, interval, details}."""
    fields = ("name", "count", "time", "interval", "details")
    raw_items = data.get("items") or []
    if not isinstance(raw_items, list):
        raise ValidationError({"items": "صيغة غير صحيحة"})
    items = []
    for it in raw_items[:50]:
        if not isinstance(it, dict):
            continue
        clean = {f: str(it.get(f) or "").strip()[:2000] for f in fields}
        if clean["name"]:
            items.append(clean)
    if not items:
        raise ValidationError({"items": "اختر علاجاً واحداً على الأقل"})
    rx_date = data.get("rx_date")
    try:
        rx_date = datetime.strptime(str(rx_date), "%Y-%m-%d").date() if rx_date else timezone.localdate()
    except ValueError:
        raise ValidationError({"rx_date": "تاريخ غير صحيح"})
    return items, rx_date, (data.get("extra_notes") or "").strip()[:5000]


class TreatmentRecordListView(APIView):
    """تاريخ العلاجات — every treatments sheet saved for this patient.
    GET: doctor + secretary. POST: saved by treatments.html (زر الحفظ, or
    automatically when printing with a patient selected; doctor + secretary)."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        qs = patient.treatment_records.select_related("created_by")
        return Response([_treatment_record_json(r) for r in qs])

    def post(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        items, rx_date, extra_notes = _clean_treatment_payload(request.data)
        record = TreatmentRecord.objects.create(
            patient=patient,
            rx_date=rx_date,
            items=items,
            extra_notes=extra_notes,
            created_by=request.user,
        )
        return Response(_treatment_record_json(record), status=status.HTTP_201_CREATED)


class TreatmentRecordDetailView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def put(self, request, patient_id, record_id):
        """Edit a saved sheet. Doctor: any record. Secretary: only records
        she created herself (so she can keep saving the sheet she is on)."""
        patient = get_patient_or_403(request, patient_id)
        try:
            record = TreatmentRecord.objects.get(id=record_id, patient=patient)
        except TreatmentRecord.DoesNotExist:
            raise NotFound("السجل غير موجود")
        if request.user.role != "doctor" and record.created_by_id != request.user.id:
            raise PermissionDenied("تعديل سجل العلاجات متاح للطبيب فقط")
        items, rx_date, extra_notes = _clean_treatment_payload(request.data)
        record.items = items
        record.rx_date = rx_date
        record.extra_notes = extra_notes
        record.save(update_fields=["items", "rx_date", "extra_notes"])
        return Response(_treatment_record_json(record))

    def delete(self, request, patient_id, record_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        deleted, _ = TreatmentRecord.objects.filter(id=record_id, patient=patient).delete()
        if not deleted:
            raise NotFound("السجل غير موجود")
        return Response({"ok": True})


# ---------------- MEDICATIONS / PRESCRIPTIONS (العلاج والوصفة الطبية) ----------------
# Lives inside the doctor's "ملف المتابعة" tab for a patient. Prescriptions
# are an append-only dated log (like MounjaroDose/LabTestEntry) so the full
# treatment history survives every new visit — never overwritten in place.
# Viewing is clinic-staff level (doctor + secretary); writing is doctor-only.

class MedicationCatalogView(APIView):
    """Full nested catalog (category -> medications -> doses), loaded once by
    the frontend and filtered client-side for the cascading dropdowns —
    the catalog is small enough (~90 medications) that this is simpler and
    faster than several round trips per keystroke."""
    def get(self, request):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        categories = (
            MedicationCategory.objects.filter(is_active=True)
            .prefetch_related("medications__doses")
            .order_by("group", "name")
        )
        return Response(sz.MedicationCategorySerializer(categories, many=True).data)


class CustomMedicationCreateView(APIView):
    """'+ إضافة دواء أو مكمل غير موجود بالقائمة' — creates an inactive,
    doctor-specific Medication row (is_custom=True) that this prescription
    can reference immediately, without appearing in other doctors' pickers
    until an admin activates it from /admin."""
    def post(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        serializer = sz.CustomMedicationCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        data = serializer.validated_data

        medication = Medication.objects.create(
            name=data["name"],
            medication_type=data["medication_type"],
            is_custom=True,
            is_active=False,
            created_by=request.user,
        )
        dose = None
        if data.get("dose"):
            dose = MedicationDose.objects.create(
                medication=medication, dose_value=data["dose"], dose_unit=data.get("unit", ""),
            )
        return Response({
            "medication": sz.MedicationCatalogSerializer(medication).data,
            "dose_id": dose.id if dose else None,
        }, status=status.HTTP_201_CREATED)


class PrescriptionListCreateView(APIView):
    def get(self, request, patient_id):
        if request.user.role not in ("doctor", "secretary"):
            raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
        patient = get_patient_or_403(request, patient_id)
        prescriptions = patient.prescriptions.prefetch_related(
            "items", "items__medication", "items__medication_dose"
        )
        return Response(sz.PrescriptionSerializer(prescriptions, many=True).data)

    def post(self, request, patient_id):
        """Creates a new prescription ('visit'). With `copy_from` set to a
        previous prescription's id, its items are copied over (fresh ids,
        status reset to مستمر) so the doctor can then edit/remove/add before
        the visit is done — implements 'نسخ الوصفة السابقة'."""
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)

        prescription = Prescription.objects.create(
            patient=patient,
            general_notes=(request.data.get("general_notes") or "").strip(),
            created_by=request.user,
        )

        copy_from_id = request.data.get("copy_from")
        if copy_from_id:
            try:
                source = patient.prescriptions.get(id=copy_from_id)
            except Prescription.DoesNotExist:
                raise NotFound("الوصفة المطلوب نسخها غير موجودة")
            for item in source.items.all():
                PrescriptionItem.objects.create(
                    prescription=prescription,
                    medication=item.medication,
                    medication_dose=item.medication_dose,
                    custom_medication_name=item.custom_medication_name,
                    custom_dose=item.custom_dose,
                    route=item.route,
                    frequency=item.frequency,
                    timing=item.timing,
                    duration_value=item.duration_value,
                    duration_unit=item.duration_unit,
                    start_date=item.start_date,
                    end_date=item.end_date,
                    quantity=item.quantity,
                    instructions=item.instructions,
                    notes=item.notes,
                    treatment_status="مستمر",
                )

        prescription.refresh_from_db()
        return Response(sz.PrescriptionSerializer(prescription).data, status=status.HTTP_201_CREATED)


class PrescriptionItemListCreateView(APIView):
    def post(self, request, patient_id, prescription_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        try:
            prescription = patient.prescriptions.get(id=prescription_id)
        except Prescription.DoesNotExist:
            raise NotFound("الوصفة غير موجودة")

        serializer = sz.PrescriptionItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        item = serializer.save(prescription=prescription)
        return Response(sz.PrescriptionItemSerializer(item).data, status=status.HTTP_201_CREATED)


class PrescriptionItemDetailView(APIView):
    def _get_item(self, patient, prescription_id, item_id):
        try:
            return PrescriptionItem.objects.get(
                id=item_id, prescription_id=prescription_id, prescription__patient=patient
            )
        except PrescriptionItem.DoesNotExist:
            raise NotFound("العلاج غير موجود")

    def put(self, request, patient_id, prescription_id, item_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        item = self._get_item(patient, prescription_id, item_id)
        serializer = sz.PrescriptionItemSerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data)

    def delete(self, request, patient_id, prescription_id, item_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        patient = get_patient_or_403(request, patient_id)
        item = self._get_item(patient, prescription_id, item_id)
        item.delete()
        return Response({"ok": True})


# ---------------- REVENUE / BILLING (نظام الإيرادات) ----------------
# Doctor: full access (services/prices, discount approval, cancel/refund,
# reports). Secretary: create invoices, record payments, apply a discount
# (must name a doctor who approved it), print receipts — but can never edit
# a locked (fully paid) invoice, cancel, refund, or see the reports
# dashboard. Patients have no access to this module at all.

CONSULTATION_SERVICE_NAME = "كشفية الطبيب"
# Mandatory bundle: every time the consultation is billed, the diet plan is
# billed alongside it automatically (clinic policy — not optional at the
# secretary's discretion). Triggers once per invoice; the secretary can
# still add a second, independent diet-plan item later (e.g. a renewal),
# which is NOT marked is_bundled and behaves like any normal line.
DIET_PLAN_SERVICE_NAME = "إعداد النظام الغذائي"


def _format_iqd(amount):
    return f"{amount:,.0f} د.ع"


def _build_invoice_whatsapp_text(invoice):
    """Plain-text invoice summary sent to the patient over WhatsApp — same
    figures as the printed receipt (see invoice.html::printReceipt), just
    as a message instead of an HTML page."""
    subtotal = sum(item.line_total() for item in invoice.items.all())
    discount_amount = invoice.compute_discount(subtotal)
    total_due = subtotal - discount_amount
    remaining_due = total_due - (invoice.amount_paid or 0)

    lines = [
        "عيادة دكتورة ميس الربيعي",
        f"إيصال فاتورة #{invoice.invoice_number}",
        f"المريض: {invoice.patient.user.full_name}",
        "",
    ]
    for item in invoice.items.all():
        lines.append(f"- {item.item_name} × {item.quantity}: {_format_iqd(item.line_total())}")
    lines.append("")
    lines.append(f"المجموع قبل الخصم: {_format_iqd(subtotal)}")
    if discount_amount:
        discount_label = "مبلغ ثابت" if invoice.discount_type == Invoice.FIXED else f"{invoice.discount_pct}%"
        lines.append(f"الخصم ({discount_label}): -{_format_iqd(discount_amount)}")
    lines.append(f"المبلغ المستحق: {_format_iqd(total_due)}")
    if invoice.amount_paid:
        lines.append(f"المدفوع: {_format_iqd(invoice.amount_paid)}")
    if remaining_due > 0:
        lines.append(f"المتبقي: {_format_iqd(remaining_due)}")
    lines.append(f"حالة الدفع: {invoice.payment_status}")
    return "\n".join(lines)


def _bundle_diet_plan_with_consultation(invoice):
    """Called right after a consultation item is added. Adds the diet-plan
    item too, unless an auto-bundled one is already on this invoice."""
    already_bundled = invoice.items.filter(is_bundled=True, item_name=DIET_PLAN_SERVICE_NAME).exists()
    if already_bundled:
        return
    diet_service = Service.objects.filter(name=DIET_PLAN_SERVICE_NAME).first()
    price = diet_service.effective_price if diet_service else 0
    order = invoice.items.count()
    InvoiceItem.objects.create(
        invoice=invoice, service=diet_service, item_name=DIET_PLAN_SERVICE_NAME,
        unit_price=price, quantity=1, is_bundled=True, order=order,
    )


class DoctorListView(APIView):
    """Minimal read-only roster of active doctor accounts — powers the
    'من وافق على الخصم' picker when a secretary applies a discount."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        doctors = User.objects.filter(role="doctor", is_active=True).order_by("full_name")
        return Response([{"id": d.id, "full_name": d.full_name} for d in doctors])


class ServiceListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        services = Service.objects.prefetch_related("variants")
        if not (request.user.role == "doctor" and request.query_params.get("all")):
            services = services.filter(is_active=True)
        return Response(sz.ServiceSerializer(services, many=True).data)

    def post(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        serializer = sz.ServiceSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        service = serializer.save(created_by=request.user)
        log_action(request.user, "service_created", detail=f"إضافة خدمة: {service.name}")
        return Response(sz.ServiceSerializer(service).data, status=status.HTTP_201_CREATED)


class ServiceDetailView(APIView):
    def put(self, request, service_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        try:
            service = Service.objects.get(id=service_id)
        except Service.DoesNotExist:
            raise NotFound("الخدمة غير موجودة")
        old_price = service.price
        old_offer_active = service.offer_active
        serializer = sz.ServiceSerializer(service, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        new_price = serializer.validated_data.get("price", old_price)
        new_offer_active = serializer.validated_data.get("offer_active", old_offer_active)
        new_offer_price = serializer.validated_data.get("offer_price", service.offer_price)
        extra = {}
        if new_price != old_price:
            extra["price_updated_at"] = timezone.now()
        service = serializer.save(**extra)
        if new_price != old_price:
            log_action(request.user, "service_price_changed", detail=f"{service.name}: {old_price} -> {new_price} د.ع")
        if new_offer_active != old_offer_active:
            if new_offer_active:
                log_action(request.user, "service_offer_activated", detail=f"{service.name}: عرض بسعر {new_offer_price} د.ع")
            else:
                log_action(request.user, "service_offer_deactivated", detail=f"{service.name}")
        return Response(sz.ServiceSerializer(service).data)


class ServiceVariantListCreateView(APIView):
    def post(self, request, service_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        try:
            service = Service.objects.get(id=service_id)
        except Service.DoesNotExist:
            raise NotFound("الخدمة غير موجودة")
        serializer = sz.ServiceVariantSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        variant = serializer.save(service=service)
        log_action(request.user, "service_variant_added", detail=f"{service.name} - {variant.name}")
        return Response(sz.ServiceVariantSerializer(variant).data, status=status.HTTP_201_CREATED)


class ServiceVariantDetailView(APIView):
    def put(self, request, service_id, variant_id):
        if request.user.role != "doctor":
            raise PermissionDenied("هذا الإجراء متاح للطبيب فقط")
        try:
            variant = ServiceVariant.objects.get(id=variant_id, service_id=service_id)
        except ServiceVariant.DoesNotExist:
            raise NotFound("الخيار غير موجود")
        old_price = variant.price
        serializer = sz.ServiceVariantSerializer(variant, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        variant = serializer.save()
        if variant.price != old_price:
            log_action(request.user, "service_variant_price_changed", detail=f"{variant.service.name} - {variant.name}: {old_price} -> {variant.price} د.ع")
        return Response(sz.ServiceVariantSerializer(variant).data)


def _invoice_or_404(invoice_id):
    try:
        return Invoice.objects.prefetch_related("items").get(id=invoice_id)
    except Invoice.DoesNotExist:
        raise NotFound("الفاتورة غير موجودة")


# Price/discount control lives with the doctor (clinic policy); day-to-day
# invoice operations (adding catalog items, recording payments, notes,
# printing/exporting/sending) stay with the secretary. See
# _check_invoice_editable's `allowed_roles` and _authoritative_unit_price.
DISCOUNT_FIELDS = {
    "discount_type", "discount_pct", "discount_fixed_amount",
    "discount_reason_key", "discount_reason_custom", "discount_approved_by",
}


def _check_invoice_editable(request, invoice, allowed_roles=("secretary",)):
    """Shared gate for anything that mutates an invoice or its items.
    Cancelled/refunded invoices are terminal — nobody edits them. Day-to-day
    editing (items, payment, notes) is secretary-only; price/discount
    changes require `allowed_roles=("doctor",)` from the caller (see
    InvoiceDetailView.put and _authoritative_unit_price). The one exception
    to all of this: a locked (fully paid) invoice can only be touched by a
    doctor — nobody else can edit a locked invoice at all. The doctor is NOT
    asked for a reason here: documenting *why* is the secretary's job, done
    afterward via InvoiceActionView's "record_correction_reason" action (see
    that action, and Invoice.last_correction_reason/last_correction_by)."""
    if invoice.payment_status in (Invoice.CANCELLED, Invoice.REFUNDED):
        raise PermissionDenied("لا يمكن تعديل فاتورة ملغاة أو مستردة")
    if invoice.is_locked:
        if request.user.role != "doctor":
            raise PermissionDenied("الفاتورة مقفلة بعد الدفع — التصحيح متاح للطبيب فقط")
        # A fresh correction supersedes any reason recorded for a previous
        # one — it goes back to "pending" until the secretary documents
        # this one too.
        invoice.last_correction_reason = ""
        invoice.last_correction_by = request.user
        invoice.correction_reason_recorded_by = None
        invoice.save(update_fields=["last_correction_reason", "last_correction_by", "correction_reason_recorded_by"])
        log_action(request.user, "invoice_corrected", invoice=invoice)
    elif request.user.role not in allowed_roles:
        if allowed_roles == ("doctor",):
            raise PermissionDenied("تعديل السعر أو الخصم متاح للطبيب فقط")
        raise PermissionDenied("تعديل الفاتورة متاح للسكرتيرة فقط")


def _recompute_payment_status(invoice):
    """Keep payment_status/is_locked in sync with the invoice's current
    total_due vs. amount_paid. A correction that adds/removes/reprices an
    item, or changes the discount, can move total_due without touching
    amount_paid at all — without this, a locked (PAID) invoice that just
    had a new service added to it would keep showing "مدفوعة" even though
    money is now owed again. Called after anything that can change
    total_due; never touches a terminal (cancelled/refunded) invoice."""
    if invoice.payment_status in (Invoice.CANCELLED, Invoice.REFUNDED):
        return
    total_due = invoice.total_due()
    amount_paid = invoice.amount_paid or 0
    if amount_paid >= total_due:
        new_status, new_locked = Invoice.PAID, True
    elif amount_paid > 0:
        new_status, new_locked = Invoice.PARTIAL, False
    else:
        new_status, new_locked = Invoice.UNPAID, False
    if new_status != invoice.payment_status or new_locked != invoice.is_locked:
        invoice.payment_status = new_status
        invoice.is_locked = new_locked
        invoice.save(update_fields=["payment_status", "is_locked"])


def _authoritative_unit_price(service, service_variant):
    """The only place that decides what an invoice item is actually billed
    at for a catalog-linked item — never trusts a unit_price the client
    sent. Returns None when there's no service (a custom/free-text item,
    which has no catalog price to pin and is gated to doctor-only instead —
    see InvoiceItemListCreateView.post)."""
    if service_variant is not None:
        return service_variant.price
    if service is not None:
        return service.effective_price
    return None


def _visit_for_invoice(raw_visit_id, patient):
    """Resolve an optional visit id for an invoice; it must belong to the
    invoice's patient. None/"" means a standalone invoice."""
    if raw_visit_id in (None, ""):
        return None
    try:
        visit = ClinicVisit.objects.get(id=int(raw_visit_id))
    except (ClinicVisit.DoesNotExist, TypeError, ValueError):
        raise ValidationError({"visit": "الزيارة غير موجودة"})
    if visit.patient_id != patient.id:
        raise ValidationError({"visit": "الزيارة تخص مريضاً آخر غير مريض الفاتورة"})
    return visit


class InvoiceListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        qs = Invoice.objects.prefetch_related("items").select_related("patient__user", "created_by", "visit__booking_request")

        patient_id = request.query_params.get("patient")
        if patient_id:
            qs = qs.filter(patient_id=patient_id)
        date_from = request.query_params.get("date_from")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        date_to = request.query_params.get("date_to")
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        payment_method = request.query_params.get("payment_method")
        if payment_method:
            qs = qs.filter(payment_method=payment_method)
        payment_status = request.query_params.get("payment_status")
        if payment_status:
            qs = qs.filter(payment_status=payment_status)
        created_by = request.query_params.get("created_by")
        if created_by:
            qs = qs.filter(created_by_id=created_by)
        service_id = request.query_params.get("service")
        if service_id:
            qs = qs.filter(items__service_id=service_id).distinct()
        search = request.query_params.get("search")
        if search:
            qs = qs.filter(
                Q(invoice_number__icontains=search)
                | Q(patient__user__full_name__icontains=search)
                | Q(patient__file_number__icontains=search)
                | Q(patient__national_id__icontains=search)
            )

        return Response(sz.InvoiceSerializer(qs, many=True).data)

    def post(self, request):
        if request.user.role != "secretary":
            raise PermissionDenied("إنشاء فاتورة جديدة متاح للسكرتيرة فقط")
        patient_id = request.data.get("patient")
        if not patient_id:
            raise ValidationError({"patient": "اختر المريض"})
        patient = get_patient_or_403(request, patient_id)
        visit = _visit_for_invoice(request.data.get("visit"), patient)

        # A patient shouldn't end up with two open (unpaid/partially-paid)
        # invoices at once — that just splits one visit's billing across
        # two documents. If one is already open, hand it back instead of
        # creating a new one, so the secretary keeps adding to it. Once an
        # invoice is PAID (locked) it's done — a new visit/service (e.g. a
        # new Mounjaro dose) gets its own fresh invoice as usual.
        open_invoice = (
            Invoice.objects.filter(patient=patient, payment_status__in=(Invoice.UNPAID, Invoice.PARTIAL))
            .order_by("-created_at")
            .first()
        )
        if open_invoice:
            data = sz.InvoiceSerializer(open_invoice).data
            # Never silently re-attribute an existing open invoice to a visit
            # (it may already bill other services) — staff link it explicitly.
            if visit and open_invoice.visit_id != visit.id:
                data["visit_not_linked"] = True
            return Response(data, status=status.HTTP_200_OK)

        invoice = Invoice.objects.create(
            invoice_number=next_invoice_number(),
            patient=patient,
            visit=visit,
            notes=(request.data.get("notes") or "").strip(),
            created_by=request.user,
        )
        log_action(request.user, "invoice_created", invoice=invoice, detail=f"فاتورة #{invoice.invoice_number}")
        return Response(sz.InvoiceSerializer(invoice).data, status=status.HTTP_201_CREATED)


class InvoiceDetailView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request, invoice_id):
        invoice = _invoice_or_404(invoice_id)
        return Response(sz.InvoiceSerializer(invoice).data)

    def put(self, request, invoice_id):
        invoice = _invoice_or_404(invoice_id)

        data = dict(request.data)
        data.pop("correction_reason", None)

        # Discount fields are doctor-only (price/discount control is the
        # doctor's — see DISCOUNT_FIELDS); everything else this endpoint
        # touches (currently just notes) stays secretary day-to-day work.
        touches_discount = bool(DISCOUNT_FIELDS & set(data.keys()))
        _check_invoice_editable(request, invoice, allowed_roles=("doctor",) if touches_discount else ("secretary",))

        discount_type = data.get("discount_type", invoice.discount_type)
        is_discounting = (
            float(data.get("discount_fixed_amount") or 0) > 0 if discount_type == Invoice.FIXED
            else float(data.get("discount_pct") or 0) > 0
        )
        if is_discounting:
            # Only a doctor can reach this point (the gate above already
            # enforced it), so she's always her own approver.
            data.setdefault("discount_approved_by", request.user.id)
            subtotal = sum(item.line_total() for item in invoice.items.all())
            if subtotal <= 0:
                raise ValidationError({"discount_pct": "لا يمكن تطبيق خصم على فاتورة بمجموع صفر (مثل المتابعة المجانية وحدها)"})

        serializer = sz.InvoiceSerializer(invoice, data=data, partial=True)
        serializer.is_valid(raise_exception=True)
        extra = {}
        if touches_discount:
            extra["discount_entered_by"] = request.user
        invoice = serializer.save(**extra)
        if touches_discount:
            _recompute_payment_status(invoice)
        return Response(sz.InvoiceSerializer(invoice).data)


class InvoiceItemListCreateView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def post(self, request, invoice_id):
        invoice = _invoice_or_404(invoice_id)
        serializer = sz.InvoiceItemSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        service = serializer.validated_data.get("service")
        service_variant = serializer.validated_data.get("service_variant")
        authoritative_price = _authoritative_unit_price(service, service_variant)
        # A custom (non-catalog) item has no pinned price to fall back on —
        # that's typing in an arbitrary price, so only the doctor can add
        # one. A catalog item is priced from the catalog either way, so the
        # doctor can add those too (mirrors her being able to delete any
        # item — see InvoiceItemDetailView.delete).
        allowed_roles = ("secretary", "doctor") if authoritative_price is not None else ("doctor",)
        _check_invoice_editable(request, invoice, allowed_roles=allowed_roles)
        order = invoice.items.count()
        extra = {"invoice": invoice, "order": order}
        if authoritative_price is not None:
            extra["unit_price"] = authoritative_price
        item = serializer.save(**extra)
        if item.item_name == CONSULTATION_SERVICE_NAME:
            _bundle_diet_plan_with_consultation(invoice)
        _recompute_payment_status(invoice)
        return Response(sz.InvoiceItemSerializer(item).data, status=status.HTTP_201_CREATED)


class InvoiceItemDetailView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def _get_item(self, invoice, item_id):
        try:
            return InvoiceItem.objects.get(id=item_id, invoice=invoice)
        except InvoiceItem.DoesNotExist:
            raise NotFound("البند غير موجود")

    def put(self, request, invoice_id, item_id):
        invoice = _invoice_or_404(invoice_id)
        item = self._get_item(invoice, item_id)
        serializer = sz.InvoiceItemSerializer(item, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        service = serializer.validated_data.get("service", item.service)
        service_variant = serializer.validated_data.get("service_variant", item.service_variant)
        authoritative_price = _authoritative_unit_price(service, service_variant)
        allowed_roles = ("secretary", "doctor") if authoritative_price is not None else ("doctor",)
        _check_invoice_editable(request, invoice, allowed_roles=allowed_roles)
        extra = {}
        if authoritative_price is not None:
            extra["unit_price"] = authoritative_price
        serializer.save(**extra)
        _recompute_payment_status(invoice)
        return Response(serializer.data)

    def delete(self, request, invoice_id, item_id):
        invoice = _invoice_or_404(invoice_id)
        # Mirrors the add-item exception: the doctor can always remove an
        # item (hers or the secretary's), even on a non-locked invoice she
        # otherwise can't touch, since undoing a priced item is the same
        # kind of call as adding one.
        _check_invoice_editable(request, invoice, allowed_roles=("secretary", "doctor"))
        item = self._get_item(invoice, item_id)
        if item.is_free_followup:
            raise PermissionDenied("لا يمكن حذف بند المتابعة المجانية بشكل منفرد")
        if item.is_bundled:
            raise PermissionDenied("هذا البند جزء من بكج تلقائي — لحذفه احذف البند الأساسي (الكشفية)")
        item.delete()
        # Removing the consultation takes its mandatory, auto-added diet-plan
        # bundle item down with it (but leaves any manually-added diet-plan item).
        if item.item_name == CONSULTATION_SERVICE_NAME:
            invoice.items.filter(is_bundled=True, item_name=DIET_PLAN_SERVICE_NAME).delete()
        _recompute_payment_status(invoice)
        return Response({"ok": True})


class InvoiceActionView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def post(self, request, invoice_id):
        invoice = _invoice_or_404(invoice_id)
        action = request.data.get("action")

        if action == "record_payment":
            _check_invoice_editable(request, invoice)
            payment_method = request.data.get("payment_method")
            if payment_method not in dict(Invoice.PAYMENT_METHOD_CHOICES):
                raise ValidationError({"payment_method": "اختر طريقة الدفع"})
            try:
                amount_paid = float(request.data.get("amount_paid", 0) or 0)
            except (TypeError, ValueError):
                raise ValidationError({"amount_paid": "قيمة غير صالحة"})
            idempotency_key = str(request.data.get("idempotency_key") or "").strip()[:64] or uuid.uuid4().hex
            with transaction.atomic():
                invoice = Invoice.objects.select_for_update().get(id=invoice.id)
                # Same submit again (double click / network retry): already counted.
                if not PaymentTransaction.objects.filter(idempotency_key=idempotency_key).exists():
                    total_due = invoice.total_due()

                    # The form always offers "the remaining balance" as the amount
                    # to collect right now (see remaining_due), so this has to add
                    # to what's already been received, not replace it — otherwise
                    # topping up a partially-paid invoice would erase the record of
                    # whatever was collected earlier.
                    invoice.payment_method = payment_method
                    invoice.amount_paid = (invoice.amount_paid or 0) + amount_paid
                    if invoice.amount_paid >= total_due:
                        invoice.payment_status = Invoice.PAID
                        invoice.is_locked = True
                    elif invoice.amount_paid > 0:
                        invoice.payment_status = Invoice.PARTIAL
                    else:
                        invoice.payment_status = Invoice.UNPAID
                    invoice.save(update_fields=["payment_method", "amount_paid", "payment_status", "is_locked"])
                    if amount_paid > 0:
                        # Dated ledger row — the source of "collected revenue".
                        PaymentTransaction.objects.create(
                            invoice=invoice, amount=amount_paid, transaction_type=PaymentTransaction.PAYMENT,
                            payment_method=payment_method, recorded_by=request.user, idempotency_key=idempotency_key,
                        )
                    log_action(request.user, "payment_recorded", invoice=invoice, detail=f"{amount_paid} د.ع عبر {payment_method}")

        elif action == "cancel":
            if request.user.role != "doctor":
                raise PermissionDenied("إلغاء الفاتورة متاح للطبيب فقط")
            if invoice.payment_status in (Invoice.CANCELLED, Invoice.REFUNDED):
                raise ValidationError({"action": "الفاتورة ملغاة أو مستردة مسبقاً"})
            reason = (request.data.get("reason") or "").strip()
            if not reason:
                raise ValidationError({"reason": "إلغاء الفاتورة يتطلب توثيق السبب"})
            invoice.payment_status = Invoice.CANCELLED
            invoice.cancel_refund_reason = reason
            invoice.save(update_fields=["payment_status", "cancel_refund_reason"])
            log_action(request.user, "invoice_cancelled", invoice=invoice, detail=reason)

        elif action == "refund":
            if request.user.role != "doctor":
                raise PermissionDenied("استرداد الفاتورة متاح للطبيب فقط")
            if invoice.payment_status not in (Invoice.PAID, Invoice.PARTIAL):
                raise ValidationError({"action": "لا يمكن استرداد فاتورة غير مدفوعة"})
            reason = (request.data.get("reason") or "").strip()
            if not reason:
                raise ValidationError({"reason": "استرداد الفاتورة يتطلب توثيق السبب"})
            with transaction.atomic():
                invoice = Invoice.objects.select_for_update().get(id=invoice.id)
                if invoice.amount_paid and invoice.amount_paid > 0:
                    # The refund pays back what was collected; amount_paid itself
                    # stays as-is (existing screens/reports rely on it).
                    PaymentTransaction.objects.create(
                        invoice=invoice, amount=invoice.amount_paid, transaction_type=PaymentTransaction.REFUND,
                        payment_method=invoice.payment_method, recorded_by=request.user,
                        idempotency_key=f"refund-{invoice.id}", note=reason[:255],
                    )
                invoice.payment_status = Invoice.REFUNDED
                invoice.cancel_refund_reason = reason
                invoice.save(update_fields=["payment_status", "cancel_refund_reason"])
                log_action(request.user, "invoice_refunded", invoice=invoice, detail=reason)

        elif action == "link_visit":
            if request.user.role not in ("doctor", "secretary"):
                raise PermissionDenied("هذا الإجراء متاح لطاقم العيادة فقط")
            if invoice.payment_status in (Invoice.CANCELLED, Invoice.REFUNDED):
                raise ValidationError({"action": "لا يمكن ربط فاتورة ملغاة أو مستردة بزيارة"})
            visit = _visit_for_invoice(request.data.get("visit"), invoice.patient)
            invoice.visit = visit
            invoice.save(update_fields=["visit"])
            log_action(request.user, "invoice_visit_linked", invoice=invoice,
                       detail=f"زيارة #{visit.id}" if visit else "إلغاء الربط بالزيارة")

        elif action == "add_free_followup":
            _check_invoice_editable(request, invoice)
            has_paid_consultation = InvoiceItem.objects.filter(
                invoice__patient=invoice.patient,
                invoice__payment_status=Invoice.PAID,
                item_name=CONSULTATION_SERVICE_NAME,
            ).exclude(invoice=invoice).exists()
            if not has_paid_consultation:
                raise ValidationError({"action": "لا توجد كشفية سابقة مدفوعة لهذا المريض — لا يمكن اعتماد متابعة مجانية"})
            consultation_service = Service.objects.filter(name=CONSULTATION_SERVICE_NAME).first()
            order = invoice.items.count()
            InvoiceItem.objects.create(
                invoice=invoice, service=consultation_service, item_name="متابعة مجانية",
                unit_price=0, quantity=1, is_free_followup=True, order=order,
            )
            log_action(request.user, "free_followup_added", invoice=invoice)

        elif action == "send_whatsapp":
            if request.user.role != "secretary":
                raise PermissionDenied("إرسال الفاتورة عبر واتساب متاح للسكرتيرة فقط")
            from reminders.services.whatsapp import WhatsAppServiceError, normalize_phone, send_via_bridge

            phone = invoice.patient.user.phone
            message_text = _build_invoice_whatsapp_text(invoice)
            try:
                to_phone = normalize_phone(phone)
                send_via_bridge(to_phone, message_text)
            except WhatsAppServiceError as e:
                log_action(request.user, "invoice_whatsapp_failed", invoice=invoice, detail=e.user_message)
                raise ValidationError({"action": e.user_message})
            invoice.whatsapp_sent_at = timezone.now()
            invoice.save(update_fields=["whatsapp_sent_at"])
            log_action(request.user, "invoice_sent_whatsapp", invoice=invoice, detail=f"إلى {phone}")

        elif action == "record_correction_reason":
            if request.user.role != "secretary":
                raise PermissionDenied("توثيق سبب التصحيح متاح للسكرتيرة فقط")
            if invoice.last_correction_by_id is None:
                raise ValidationError({"action": "لا يوجد تصحيح على هذه الفاتورة بانتظار توثيق السبب"})
            reason = (request.data.get("reason") or "").strip()
            if not reason:
                raise ValidationError({"reason": "توثيق سبب التصحيح يتطلب كتابة السبب"})
            invoice.last_correction_reason = reason
            invoice.correction_reason_recorded_by = request.user
            invoice.save(update_fields=["last_correction_reason", "correction_reason_recorded_by"])
            log_action(request.user, "invoice_correction_reason_recorded", invoice=invoice, detail=reason)

        else:
            raise ValidationError({"action": "إجراء غير معروف"})

        invoice = _invoice_or_404(invoice_id)
        return Response(sz.InvoiceSerializer(invoice).data)


class InvoiceExportView(APIView):
    """Secretary-only: exports ONE invoice (header fields + line items) to
    .xlsx — see clinic/export.py::build_invoice_workbook. Narrower than,
    and unrelated to, PatientExportView below (that one is the doctor-only
    full patient-record dump, which happens to include billing)."""
    permission_classes = [IsSecretary]

    def get(self, request, invoice_id):
        invoice = _invoice_or_404(invoice_id)
        wb = build_invoice_workbook(invoice)
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        filename = f"invoice_{invoice.invoice_number}.xlsx"
        response = HttpResponse(
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return response


class AuditLogListView(APIView):
    def get(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("سجل التدقيق متاح للطبيب فقط")
        qs = AuditLogEntry.objects.select_related("actor", "invoice")
        invoice_id = request.query_params.get("invoice")
        if invoice_id:
            qs = qs.filter(invoice_id=invoice_id)
        return Response(sz.AuditLogEntrySerializer(qs[:200], many=True).data)


class RevenueReportView(APIView):
    """Doctor-only summary + filterable breakdowns for the revenue
    dashboard. Fixed-period totals (today/week/month/year) are always
    returned as reference points; the detailed breakdowns respect whatever
    filters were passed."""

    def get(self, request):
        if request.user.role != "doctor":
            raise PermissionDenied("التقارير متاحة للطبيب فقط")

        def revenue_since(dt):
            return sum(
                inv.amount_paid for inv in
                Invoice.objects.filter(created_at__gte=dt).exclude(payment_status__in=[Invoice.CANCELLED, Invoice.REFUNDED])
            )

        now = timezone.now()
        today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        totals = {
            "today": revenue_since(today_start),
            "this_week": revenue_since(now - timedelta(days=7)),
            "this_month": revenue_since(now - timedelta(days=30)),
            "this_year": revenue_since(now - timedelta(days=365)),
        }

        qs = Invoice.objects.prefetch_related("items", "items__service", "items__service_variant").select_related("patient__user")
        date_from = request.query_params.get("date_from")
        if date_from:
            qs = qs.filter(created_at__date__gte=date_from)
        date_to = request.query_params.get("date_to")
        if date_to:
            qs = qs.filter(created_at__date__lte=date_to)
        payment_method = request.query_params.get("payment_method")
        if payment_method:
            qs = qs.filter(payment_method=payment_method)
        payment_status = request.query_params.get("payment_status")
        if payment_status:
            qs = qs.filter(payment_status=payment_status)
        created_by = request.query_params.get("created_by")
        if created_by:
            qs = qs.filter(created_by_id=created_by)
        service_id = request.query_params.get("service")
        if service_id:
            qs = qs.filter(items__service_id=service_id).distinct()

        by_service = {}
        by_payment_method = {}
        status_counts = {choice[0]: 0 for choice in Invoice.PAYMENT_STATUS_CHOICES}
        discount_total_count = 0
        discount_total_value = 0
        discount_by_reason = {}
        discount_by_user = {}
        mounjaro = {}

        billable = [inv for inv in qs if inv.payment_status not in (Invoice.CANCELLED, Invoice.REFUNDED)]

        for inv in qs:
            status_counts[inv.payment_status] = status_counts.get(inv.payment_status, 0) + 1

        for inv in billable:
            if inv.payment_method:
                by_payment_method[inv.payment_method] = by_payment_method.get(inv.payment_method, 0) + inv.amount_paid
            subtotal = sum(item.line_total() for item in inv.items.all())
            discount_amount = inv.compute_discount(subtotal)
            if discount_amount:
                discount_total_count += 1
                discount_total_value += discount_amount
                reason = inv.discount_reason_key or "-"
                discount_by_reason[reason] = discount_by_reason.get(reason, 0) + discount_amount
                enterer = inv.discount_entered_by.full_name if inv.discount_entered_by_id else "-"
                discount_by_user[enterer] = discount_by_user.get(enterer, 0) + discount_amount

            for item in inv.items.all():
                name = item.item_name
                if name not in by_service:
                    by_service[name] = {"count": 0, "revenue": 0}
                by_service[name]["count"] += item.quantity
                by_service[name]["revenue"] += item.line_total()

                if item.service_id and item.service and item.service.name == "جرعات مونجارو":
                    dose = item.service_variant.name if item.service_variant_id else "غير محدد"
                    if dose not in mounjaro:
                        mounjaro[dose] = {"count": 0, "revenue": 0}
                    mounjaro[dose]["count"] += item.quantity
                    mounjaro[dose]["revenue"] += item.line_total()

        # ---- Collected revenue (payment ledger, by payment date) vs value
        # of invoices created (by creation date) — two different questions.
        from .visit_time import event_bounds, period_dates

        def collected_between(lo, hi):
            rows = PaymentTransaction.objects.filter(transaction_at__gte=lo, transaction_at__lt=hi)
            paid = sum(t.amount for t in rows if t.transaction_type == PaymentTransaction.PAYMENT)
            refunded = sum(t.amount for t in rows if t.transaction_type == PaymentTransaction.REFUND)
            return paid - refunded

        def invoiced_between(lo, hi):
            return sum(inv.total_due() for inv in Invoice.objects.filter(created_at__gte=lo, created_at__lt=hi)
                       .exclude(payment_status__in=[Invoice.CANCELLED, Invoice.REFUNDED]))

        collected, invoiced = {}, {}
        for key, period in (("today", "today"), ("this_week", "week"), ("this_month", "month"), ("this_year", "year")):
            lo, hi = event_bounds(*period_dates(period))
            collected[key] = collected_between(lo, hi)
            invoiced[key] = invoiced_between(lo, hi)
        collected_in_range = invoiced_in_range = None
        if date_from or date_to:
            try:
                r_lo, r_hi = event_bounds(date.fromisoformat(date_from or date_to), date.fromisoformat(date_to or date_from))
            except ValueError:
                raise ValidationError({"detail": "صيغة التاريخ غير صحيحة (YYYY-MM-DD)"})
            collected_in_range = collected_between(r_lo, r_hi)
            invoiced_in_range = invoiced_between(r_lo, r_hi)
        first_txn = PaymentTransaction.objects.order_by("transaction_at").first()

        return Response({
            "totals": totals,
            "collected": collected,
            "invoiced": invoiced,
            "collected_in_range": collected_in_range,
            "invoiced_in_range": invoiced_in_range,
            "ledger_since": first_txn.transaction_at if first_txn else None,
            "by_service": [{"name": k, **v} for k, v in sorted(by_service.items(), key=lambda x: -x[1]["revenue"])],
            "by_payment_method": [{"method": k, "revenue": v} for k, v in by_payment_method.items()],
            "status_counts": status_counts,
            "discounts": {
                "count": discount_total_count,
                "total_value": discount_total_value,
                "by_reason": [{"reason": k, "value": v} for k, v in discount_by_reason.items()],
                "by_user": [{"user": k, "value": v} for k, v in discount_by_user.items()],
            },
            "mounjaro": [{"dose": k, **v} for k, v in mounjaro.items()],
            "invoice_count": qs.count(),
        })


class PatientExportView(APIView):
    """Doctor-only: dumps every record the clinic holds on one patient
    (profile, assessment, follow-up file, progress/dose/lab logs,
    prescriptions, nutrition plans, notes, and billing) into a single
    multi-sheet .xlsx file — see clinic/export.py::build_patient_workbook
    for the actual sheet layout. Excludes the secretary from this endpoint
    on purpose since it surfaces invoice/billing data ("الحسابات")."""
    permission_classes = [IsDoctor]

    def get(self, request, patient_id):
        patient = get_patient_or_403(request, patient_id)
        wb = build_patient_workbook(patient)
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)

        safe_name = (patient.user.full_name or patient.file_number).strip().replace(" ", "_")
        filename = f"{patient.file_number}_{safe_name}.xlsx"
        response = HttpResponse(
            buffer.getvalue(),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
        return response


# ---------------- VISITS (attendance) ----------------
# Staff-only. All writes go through clinic/visits.py, which enforces the
# per-role rules (secretary vs doctor) server-side.

def _visit_window(params):
    """(date_from, date_to) from ?period= or ?date_from=&date_to= (Baghdad days)."""
    from .visit_time import PERIODS, period_dates
    period = params.get("period")
    if params.get("date_from") or params.get("date_to"):
        try:
            d_from = date.fromisoformat(params.get("date_from") or params.get("date_to"))
            d_to = date.fromisoformat(params.get("date_to") or params.get("date_from"))
        except ValueError:
            raise ValidationError({"detail": "صيغة التاريخ غير صحيحة (YYYY-MM-DD)"})
        if d_to < d_from:
            d_from, d_to = d_to, d_from
        return d_from, d_to
    if period and period not in PERIODS:
        raise ValidationError({"detail": "فترة غير معروفة"})
    return period_dates(period or "today")


class VisitListView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        from .visit_time import event_bounds, scheduled_bounds
        params = request.query_params
        qs = (ClinicVisit.objects.select_related("patient__user", "booking_request", "checked_in_by")
              .exclude(status=ClinicVisit.RESCHEDULED))
        d_from = d_to = None
        patient_id = params.get("patient")
        if patient_id:
            # One patient's visit history (e.g. the invoice page's "link to
            # visit" picker): every date unless a period is also given.
            qs = qs.filter(patient_id=patient_id)
        if not patient_id or params.get("period") or params.get("date_from") or params.get("date_to"):
            d_from, d_to = _visit_window(params)
            s_lo, s_hi = scheduled_bounds(d_from, d_to)
            e_lo, e_hi = event_bounds(d_from, d_to)
            qs = qs.filter(Q(scheduled_at__gte=s_lo, scheduled_at__lt=s_hi)
                           | Q(scheduled_at__isnull=True, checked_in_at__gte=e_lo, checked_in_at__lt=e_hi))
        visit_type = request.query_params.get("visit_type")
        if visit_type:
            qs = qs.filter(visit_type=visit_type)
        q = (request.query_params.get("q") or "").strip()
        if q:
            qs = qs.filter(Q(patient__user__full_name__icontains=q) | Q(patient__file_number__icontains=q)
                           | Q(patient__user__phone__icontains=q))
        payment = request.query_params.get("payment")
        if payment:
            from .visit_stats import PAYMENT_STATES, payment_state_q
            if payment not in PAYMENT_STATES:
                raise ValidationError({"detail": "حالة دفع غير معروفة"})
            qs = qs.filter(payment_state_q(payment))
        qs = qs.prefetch_related("invoices")

        counts = {row["status"]: row["n"] for row in qs.values("status").annotate(n=Count("id"))}
        summary = {
            "total": sum(counts.values()),
            "confirmed": counts.get(ClinicVisit.CONFIRMED, 0),
            "attended": sum(counts.get(s, 0) for s in ClinicVisit.ATTENDED),
            "waiting": counts.get(ClinicVisit.CHECKED_IN, 0),
            "in_progress": counts.get(ClinicVisit.IN_PROGRESS, 0),
            "completed": counts.get(ClinicVisit.COMPLETED, 0),
            "no_show": counts.get(ClinicVisit.NO_SHOW, 0),
            "cancelled": counts.get(ClinicVisit.CANCELLED, 0),
            "needs_review": counts.get(ClinicVisit.NEEDS_REVIEW, 0),
        }
        status_filter = request.query_params.get("status")
        if status_filter:
            qs = qs.filter(status__in=status_filter.split(","))
        qs = qs.order_by(F("scheduled_at").asc(nulls_last=True), "checked_in_at", "id")
        from booking.models import BookingSettings
        return Response({
            "date_from": d_from, "date_to": d_to, "summary": summary,
            "grace_minutes": BookingSettings.load().no_show_grace_minutes,
            "results": sz.ClinicVisitSerializer(qs, many=True).data,
        })


class VisitOverdueView(APIView):
    """Appointments whose time (+ grace) passed with no attendance decision,
    plus visits flagged needs_review by a rebooking (historical imports
    are reviewed separately)."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        from booking.models import BookingSettings
        from .visit_time import wallclock_now
        cutoff = wallclock_now() - timedelta(minutes=BookingSettings.load().no_show_grace_minutes)
        qs = (ClinicVisit.objects.select_related("patient__user", "booking_request", "checked_in_by").prefetch_related("invoices")
              .filter(Q(status=ClinicVisit.CONFIRMED, scheduled_at__lt=cutoff)
                      | (Q(status=ClinicVisit.NEEDS_REVIEW) & ~Q(source=ClinicVisit.SOURCE_HISTORICAL)))
              .order_by("scheduled_at"))
        return Response(sz.ClinicVisitSerializer(qs, many=True).data)


class VisitWalkInView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def post(self, request):
        try:
            patient = Patient.objects.get(id=int(request.data.get("patient_id")))
        except (Patient.DoesNotExist, TypeError, ValueError):
            raise ValidationError({"detail": "المريض غير موجود"})
        visit_type = request.data.get("visit_type") or ClinicVisit.TYPE_CLINIC
        if visit_type not in (ClinicVisit.TYPE_CLINIC, ClinicVisit.TYPE_ONLINE):
            raise ValidationError({"detail": "نوع الزيارة غير صحيح"})
        visit = visits_service.register_walk_in(patient, by=request.user, visit_type=visit_type)
        return Response(sz.ClinicVisitSerializer(visit).data, status=status.HTTP_201_CREATED)


class VisitActionView(APIView):
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def post(self, request, visit_id):
        try:
            visit = ClinicVisit.objects.select_related("patient").get(id=visit_id)
        except ClinicVisit.DoesNotExist:
            raise NotFound("الزيارة غير موجودة")
        action = request.data.get("action")
        reason = str(request.data.get("reason", "") or "")
        user = request.user
        if action == "check_in":
            visit = visits_service.check_in(visit.patient, by=user, visit_id=visit.id)
        elif action == "no_show":
            visit = visits_service.mark_no_show(visit, by=user)
        elif action == "cancel":
            if visit.booking_request_id and visit.status == ClinicVisit.CONFIRMED:
                raise ValidationError({"detail": "هذا الموعد من حجز إلكتروني — ألغيه من صفحة الحجز حتى يُحدَّث الطلب أيضاً",
                                       "booking_id": str(visit.booking_request_id)})
            visit = visits_service.cancel_visit(visit, by=user, reason=reason)
        elif action == "start":
            visit = visits_service.start_visit(visit, by=user)
        elif action == "complete":
            visit = visits_service.complete_visit(visit, by=user)
        elif action == "correct":
            visit = visits_service.correct_status(visit, request.data.get("status"), by=user, reason=reason)
        elif action == "reschedule":
            visit = self._reschedule(request, visit)
        else:
            raise ValidationError({"detail": "إجراء غير معروف"})
        visit.refresh_from_db()
        return Response(sz.ClinicVisitSerializer(visit).data)

    @staticmethod
    def _reschedule(request, visit):
        from booking.services import clinic_datetime
        if visit.booking_request_id:
            raise ValidationError({"detail": "هذا الموعد من حجز إلكتروني — أجّليه من صفحة الحجز حتى يُحدَّث الطلب أيضاً",
                                   "booking_id": str(visit.booking_request_id)})
        if visit.status not in (ClinicVisit.CONFIRMED, ClinicVisit.NEEDS_REVIEW, ClinicVisit.NO_SHOW):
            raise ValidationError({"detail": "التأجيل متاح للمواعيد القائمة فقط"})
        try:
            d = date.fromisoformat(str(request.data.get("scheduled_date")))
            t = datetime.strptime(str(request.data.get("scheduled_time") or "00:00"), "%H:%M").time()
        except ValueError:
            raise ValidationError({"detail": "التاريخ أو الوقت غير صحيح"})
        visit_type = visit.visit_type if visit.visit_type != ClinicVisit.TYPE_UNKNOWN else ClinicVisit.TYPE_CLINIC
        return visits_service.schedule_visit(visit.patient, clinic_datetime(d, t), by=request.user, visit_type=visit_type)


class VisitQueueView(APIView):
    """The doctor's queue: everyone currently in the clinic (checked in or
    being seen — from any day, so an unfinished visit never silently drops
    off) plus visits completed today (Baghdad day)."""
    permission_classes = [IsAuthenticated, IsClinicStaff]

    def get(self, request):
        from .visit_time import event_bounds, period_dates
        lo, hi = event_bounds(*period_dates("today"))
        base = (ClinicVisit.objects.select_related("patient__user", "booking_request", "checked_in_by")
                .prefetch_related("invoices").order_by("checked_in_at", "id"))
        return Response({
            "waiting": sz.ClinicVisitSerializer(base.filter(status=ClinicVisit.CHECKED_IN), many=True).data,
            "in_progress": sz.ClinicVisitSerializer(base.filter(status=ClinicVisit.IN_PROGRESS), many=True).data,
            "completed": sz.ClinicVisitSerializer(
                base.filter(status=ClinicVisit.COMPLETED, completed_at__gte=lo, completed_at__lt=hi), many=True).data,
        })
