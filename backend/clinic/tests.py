from datetime import date, timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import MounjaroDose, Patient, Service, ServiceVariant, User
from .serializers import CLINIC_TZ


class MounjaroDoseEditTests(TestCase):
    """Doctor editing an existing Mounjaro dose-log entry (PUT)."""

    def setUp(self):
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        pu = User.objects.create_user("p@test.local", "x", full_name="Pat", role="patient")
        self.patient = Patient.objects.create(user=pu, file_number="T-1")
        self.entry = MounjaroDose.objects.create(patient=self.patient, weight=90, dose_mg=2.5, notes="")
        self.url = f"/api/patients/{self.patient.id}/mounjaro/{self.entry.id}"
        self.client = APIClient()
        self.client.force_authenticate(self.doctor)

    def test_doctor_edits_weight_and_dose(self):
        r = self.client.put(self.url, {"weight": 88.5, "dose_mg": 5, "notes": "ok"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual((self.entry.weight, self.entry.dose_mg, self.entry.notes), (88.5, 5.0, "ok"))

    def test_edit_keeps_old_dose_no_longer_in_catalog(self):
        # The clinic's catalog now only offers 5 and 7.5 — the entry's old
        # 2.5 dose must still be saveable when the doctor edits other fields.
        svc = Service.objects.create(name=MounjaroDose.SERVICE_NAME)
        ServiceVariant.objects.create(service=svc, name="5 ملغم")
        ServiceVariant.objects.create(service=svc, name="7.5 ملغم")
        r = self.client.put(self.url, {"weight": 89, "dose_mg": 2.5, "notes": ""}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.weight, 89)
        # ...but switching to a different dose outside the catalog is refused
        r = self.client.put(self.url, {"weight": 89, "dose_mg": 3, "notes": ""}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_doctor_edits_date(self):
        new_day = date.today() - timedelta(days=10)
        r = self.client.put(self.url, {"weight": 90, "dose_mg": 2.5, "notes": "", "date": new_day.isoformat()}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.date.astimezone(CLINIC_TZ).date(), new_day)

    def test_future_date_allowed(self):
        future = timezone.localdate(timezone=CLINIC_TZ) + timedelta(days=3)
        r = self.client.put(self.url, {"weight": 90, "dose_mg": 2.5, "notes": "", "date": future.isoformat()}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.date.astimezone(CLINIC_TZ).date(), future)

    def test_doctor_adds_dose_with_chosen_date(self):
        base = f"/api/patients/{self.patient.id}/mounjaro"
        for delta in (-7, 5):
            day = timezone.localdate(timezone=CLINIC_TZ) + timedelta(days=delta)
            r = self.client.post(base, {"weight": 90, "dose_mg": 2.5, "notes": "", "date": day.isoformat()}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
            e = MounjaroDose.objects.latest("id")
            self.assertEqual(e.date.astimezone(CLINIC_TZ).date(), day)

    def test_secretary_adds_dose_with_chosen_date(self):
        self.client.force_authenticate(self.secretary)
        for delta in (-3, 4):
            day = timezone.localdate(timezone=CLINIC_TZ) + timedelta(days=delta)
            r = self.client.post(f"/api/patients/{self.patient.id}/mounjaro", {"weight": 90, "dose_mg": 2.5, "notes": "", "date": day.isoformat()}, format="json")
            self.assertEqual(r.status_code, 201, r.content)
            self.assertEqual(MounjaroDose.objects.latest("id").date.astimezone(CLINIC_TZ).date(), day)

    def test_edit_without_date_keeps_date(self):
        before = self.entry.date
        r = self.client.put(self.url, {"weight": 91, "dose_mg": 2.5, "notes": ""}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.date, before)

    def test_secretary_can_edit(self):
        self.client.force_authenticate(self.secretary)
        r = self.client.put(self.url, {"weight": 80, "dose_mg": 2.5, "notes": ""}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.entry.refresh_from_db()
        self.assertEqual(self.entry.weight, 80)

    def test_secretary_cannot_delete(self):
        self.client.force_authenticate(self.secretary)
        r = self.client.delete(self.url, {"reason": "x"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.assertTrue(MounjaroDose.objects.filter(id=self.entry.id).exists())

    def test_doctor_can_delete(self):
        r = self.client.delete(self.url)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(MounjaroDose.objects.filter(id=self.entry.id).exists())
