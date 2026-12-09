from rest_framework import status as http
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.response import Response
from rest_framework.views import APIView

from clinic.models import Patient
from clinic.permissions import IsClinicStaff, IsDoctor

from . import services as svc
from .models import IVSession


def _patient(pid):
    try:
        return Patient.objects.get(id=pid)
    except Patient.DoesNotExist:
        raise NotFound("المريض غير موجود")


class IVOverviewView(APIView):
    """السكرتيرة تحصل على قائمة الخدمات فقط؛ النتائج المسجلة للطبيبة وحدها."""
    permission_classes = [IsClinicStaff]

    def get(self, request, patient_id):
        patient = _patient(patient_id)
        doctor = request.user.role == "doctor"
        out = {"meta": svc.meta(), "sessions": [], "history": [
            svc.serialize_log(l, doctor) for l in patient.iv_logs.select_related("actor")]}
        if doctor:
            out["sessions"] = [svc.serialize(s) for s in patient.iv_sessions.select_related("created_by")]
        return Response(out)


class IVSessionListView(APIView):
    permission_classes = [IsClinicStaff]

    def post(self, request, patient_id):
        patient = _patient(patient_id)
        clean, errors = svc.validate(request.data, can_set_iron=request.user.role == "doctor")
        if errors:
            raise ValidationError(errors)
        s = IVSession.objects.create(patient=patient, created_by=request.user, **clean)
        svc.log(patient, request.user, "create", s)
        # السكرتيرة لا ترى النتائج: تأكيد الحفظ فقط.
        if request.user.role == "doctor":
            return Response(svc.serialize(s), status=http.HTTP_201_CREATED)
        return Response({"id": s.id}, status=http.HTTP_201_CREATED)


class IVSessionDetailView(APIView):
    permission_classes = [IsDoctor]

    def _get(self, pid, sid):
        try:
            return IVSession.objects.get(id=sid, patient_id=pid)
        except IVSession.DoesNotExist:
            raise NotFound("السجل غير موجود")

    def put(self, request, patient_id, session_id):
        s = self._get(patient_id, session_id)
        clean, errors = svc.validate(request.data)
        if errors:
            raise ValidationError(errors)
        before = list(s.services)
        for k, v in clean.items():
            setattr(s, k, v)
        s.updated_by = request.user
        s.save()
        svc.log(s.patient, request.user, "update", s, before)
        return Response(svc.serialize(s))

    def delete(self, request, patient_id, session_id):
        s = self._get(patient_id, session_id)
        svc.log(s.patient, request.user, "delete", s)
        s.delete()
        return Response(status=http.HTTP_204_NO_CONTENT)
