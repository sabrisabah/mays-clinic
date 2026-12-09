from django.db import IntegrityError, transaction
from rest_framework import status as http
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from clinic.models import Patient
from clinic.permissions import IsClinicStaff, IsDoctor

from . import services as svc
from .models import (
    AREA_LABELS, AREA_MEASURES, MEASURE_LABELS, ContourPlan, ContourSession, Device,
    SessionAuditLog,
)


def _patient(patient_id):
    try:
        return Patient.objects.select_related("user").get(id=patient_id)
    except Patient.DoesNotExist:
        raise NotFound("المريض غير موجود")


def _audit(request, patient, action, number=None, detail=""):
    SessionAuditLog.objects.create(
        patient=patient, actor=request.user, action=action, session_number=number, detail=detail[:2000])


def _meta():
    devices = []
    for d in Device.objects.prefetch_related("setting_fields"):
        devices.append({
            "id": d.id, "name": d.name, "is_active": d.is_active,
            "default_energy_unit": d.default_energy_unit,
            "fields": [{
                "id": f.id, "label": f.label, "field_type": f.field_type, "unit": f.unit,
                "choices": f.choices_list(), "is_required": f.is_required,
            } for f in d.setting_fields.all() if f.is_active],
        })
    return {
        "statuses": [{"value": v, "label": l} for v, l in ContourSession.STATUS_CHOICES],
        "procedures": [{"value": v, "label": l} for v, l in ContourSession.PROCEDURE_CHOICES],
        "areas": [{"value": k, "label": v, "measures": AREA_MEASURES[k]} for k, v in AREA_LABELS.items()],
        "measure_labels": MEASURE_LABELS,
        "devices": devices,
        "energy_units": ["J/cm²", "J", "W", "%", "مستوى"],
    }


def _overview(patient):
    sessions = patient.contour_sessions.select_related("device")
    p = patient
    return {
        "patient": {"id": p.id, "file_number": p.file_number, "full_name": p.user.full_name,
                    "age": p.age, "gender": p.gender},
        "latest": svc.latest_body_data(p),
        "plan": svc.plan_summary(p),
        "next_session_number": ContourSession.next_number(p),
        "sessions": [svc.serialize_session(s) for s in sessions],
        "meta": _meta(),
    }


# الصلاحيات: السكرتيرة تُدخل الجلسات والخطة وتقرأ الصفحة؛ التعديل والحذف للطبيبة فقط.
class ContourOverviewView(APIView):
    permission_classes = [IsClinicStaff]

    def get(self, request, patient_id):
        return Response(_overview(_patient(patient_id)))


class ContourSessionListView(APIView):
    permission_classes = [IsClinicStaff]

    def post(self, request, patient_id):
        patient = _patient(patient_id)
        clean, errors = svc.validate_session_payload(request.data)
        if errors:
            raise ValidationError(errors)
        for _ in range(3):  # تعارض نادر إن حُفظت جلستان بنفس اللحظة
            try:
                with transaction.atomic():
                    s = ContourSession.objects.create(
                        patient=patient, session_number=ContourSession.next_number(patient),
                        created_by=request.user, **clean)
                break
            except IntegrityError:
                continue
        else:
            raise ValidationError({"detail": "تعذر إنشاء رقم الجلسة، أعد المحاولة"})
        _audit(request, patient, "create", s.session_number, f"{s.get_status_display()} — {s.device_name}")
        return Response(svc.serialize_session(s), status=http.HTTP_201_CREATED)


class ContourSessionDetailView(APIView):
    permission_classes = [IsDoctor]  # تعديل/حذف: الطبيبة فقط

    def _get(self, patient_id, session_id):
        patient = _patient(patient_id)
        try:
            return patient, ContourSession.objects.select_related("device").get(id=session_id, patient=patient)
        except ContourSession.DoesNotExist:
            raise NotFound("الجلسة غير موجودة")

    def put(self, request, patient_id, session_id):
        patient, s = self._get(patient_id, session_id)
        clean, errors = svc.validate_session_payload(request.data, current_device=s.device)
        if errors:
            raise ValidationError(errors)
        changed = [k for k, v in clean.items() if getattr(s, k) != v]
        for k, v in clean.items():
            setattr(s, k, v)
        s.save()
        _audit(request, patient, "update", s.session_number, "حقول معدّلة: " + ", ".join(changed))
        return Response(svc.serialize_session(s))

    def delete(self, request, patient_id, session_id):
        patient, s = self._get(patient_id, session_id)
        num, label = s.session_number, f"{s.session_date} — {s.get_status_display()} — {s.device_name}"
        s.delete()
        _audit(request, patient, "delete", num, label)
        return Response(status=http.HTTP_204_NO_CONTENT)


class ContourPlanView(APIView):
    permission_classes = [IsClinicStaff]

    def put(self, request, patient_id):
        patient = _patient(patient_id)
        clean, errors = svc.parse_plan_payload(request.data)
        if errors:
            raise ValidationError(errors)
        plan, _ = ContourPlan.objects.get_or_create(patient=patient)
        for k, v in clean.items():
            setattr(plan, k, v)
        plan.updated_by = request.user
        plan.save()
        _audit(request, patient, "plan_update", None, f"المقررة: {plan.planned_sessions}")
        return Response(svc.plan_summary(patient))
