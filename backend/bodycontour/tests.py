from datetime import date

from rest_framework.test import APIClient
from django.test import TestCase

from clinic.models import Patient, User

from .models import ContourSession, Device, DeviceSettingField, SessionAuditLog


class ContourApiTests(TestCase):
    def setUp(self):
        self.doctor = User.objects.create_user("doc@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@test.local", "x", full_name="Sec", role="secretary")
        pu = User.objects.create_user("p@test.local", "x", full_name="Pat", role="patient")
        self.patient = Patient.objects.create(user=pu, file_number="T-1")
        pu2 = User.objects.create_user("p2@test.local", "x", full_name="Pat2", role="patient")
        self.patient2 = Patient.objects.create(user=pu2, file_number="T-2")
        self.device = Device.objects.create(name="Power Shape", default_energy_unit="J/cm²")
        self.f_num = DeviceSettingField.objects.create(device=self.device, label="التردد", field_type="number", unit="Hz", is_required=True)
        self.f_choice = DeviceSettingField.objects.create(device=self.device, label="الرأس", field_type="choice", choices_text="كبير\nصغير")
        self.client = APIClient()
        self.client.force_authenticate(self.doctor)
        self.base = f"/api/patients/{self.patient.id}/contour"

    def payload(self, **kw):
        d = {
            "session_date": "2026-12-05", "session_time": "16:30", "status": "completed",
            "device_id": self.device.id, "procedure_type": "combined", "areas": ["abdomen", "waist", "back"],
            "duration_minutes": 45, "energy_value": 12.5, "energy_unit": "J/cm²",
            "device_settings": {str(self.f_num.id): "٥٠", str(self.f_choice.id): "كبير"},
            "measures_before": {"weight": "90,5", "waist": 98, "abdomen_navel": 105},
            "measures_after": {"weight": 89, "waist": 95},
        }
        d.update(kw)
        return d

    def test_patient_and_anonymous_blocked(self):
        c = APIClient(); c.force_authenticate(self.patient.user)
        self.assertEqual(c.get(self.base).status_code, 403)
        self.assertEqual(c.post(self.base + "/sessions", self.payload(), format="json").status_code, 403)
        self.assertEqual(c.put(self.base + "/plan", {"planned_sessions": 3}, format="json").status_code, 403)
        self.assertEqual(APIClient().get(self.base).status_code, 401)

    def test_secretary_enters_data_but_cannot_edit_or_delete(self):
        sec = APIClient(); sec.force_authenticate(self.secretary)
        self.assertEqual(sec.get(self.base).status_code, 200)
        r = sec.post(self.base + "/sessions", self.payload(), format="json")
        self.assertEqual(r.status_code, 201, r.content)
        sid = r.json()["id"]
        self.assertEqual(sec.put(self.base + "/plan", {"planned_sessions": 4}, format="json").status_code, 200)
        self.assertEqual(sec.put(f"{self.base}/sessions/{sid}", self.payload(notes="x"), format="json").status_code, 403)
        self.assertEqual(sec.delete(f"{self.base}/sessions/{sid}").status_code, 403)
        self.assertTrue(ContourSession.objects.filter(id=sid).exists())
        # الطبيبة تعدّل وتحذف
        self.assertEqual(self.client.put(f"{self.base}/sessions/{sid}", self.payload(notes="y"), format="json").status_code, 200)
        self.assertEqual(self.client.delete(f"{self.base}/sessions/{sid}").status_code, 204)

    def test_audit_records_who_entered(self):
        sec = APIClient(); sec.force_authenticate(self.secretary)
        sec.post(self.base + "/sessions", self.payload(), format="json")
        self.assertEqual(SessionAuditLog.objects.get(action="create").actor, self.secretary)

    def test_create_numbers_diffs_and_snapshot(self):
        r = self.client.post(self.base + "/sessions", self.payload(), format="json")
        self.assertEqual(r.status_code, 201, r.content)
        d = r.json()
        self.assertEqual(d["session_number"], 1)
        self.assertEqual(d["measures_before"]["weight"], 90.5)
        self.assertEqual(d["diffs"]["waist"], -3.0)
        self.assertEqual(d["diffs"]["weight"], -1.5)
        self.assertIsNone(d["diffs"]["abdomen_navel"])  # بعد الجلسة غير مدخل → «—» وليس صفراً
        self.assertEqual(d["device_name"], "Power Shape")
        self.assertEqual([x["value"] for x in d["device_settings"]], [50, "كبير"])
        r2 = self.client.post(self.base + "/sessions", self.payload(), format="json").json()
        self.assertEqual(r2["session_number"], 2)

    def test_numbering_is_per_patient(self):
        self.client.post(self.base + "/sessions", self.payload(), format="json")
        r = self.client.post(f"/api/patients/{self.patient2.id}/contour/sessions", self.payload(), format="json")
        self.assertEqual(r.json()["session_number"], 1)

    def test_measures_only_for_selected_areas(self):
        r = self.client.post(self.base + "/sessions", self.payload(
            measures_before={"weight": 90, "waist": 98, "arm_right": 30, "hips": 100}), format="json").json()
        self.assertEqual(set(r["measures_before"]), {"weight", "waist"})  # الذراع/الأرداف خارج المناطق المختارة

    def test_negative_and_garbage_rejected(self):
        r = self.client.post(self.base + "/sessions", self.payload(measures_before={"weight": -1, "waist": "abc"}), format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("measures_before", r.json())

    def test_empty_value_not_zero(self):
        d = self.client.post(self.base + "/sessions", self.payload(
            measures_before={"weight": "", "waist": 98}, measures_after={"weight": 80, "waist": ""}), format="json").json()
        self.assertNotIn("weight", d["measures_before"])
        self.assertIsNone(d["diffs"]["weight"])
        self.assertIsNone(d["diffs"]["waist"])

    def test_required_device_field_and_choice(self):
        r = self.client.post(self.base + "/sessions", self.payload(device_settings={}), format="json")
        self.assertEqual(r.status_code, 400)
        r = self.client.post(self.base + "/sessions", self.payload(
            device_settings={str(self.f_num.id): "5", str(self.f_choice.id): "وهمي"}), format="json")
        self.assertEqual(r.status_code, 400)

    def test_inactive_device_rejected_for_new_but_kept_for_old_sessions(self):
        sid = self.client.post(self.base + "/sessions", self.payload(), format="json").json()["id"]
        self.device.is_active = False
        self.device.save()
        r = self.client.post(self.base + "/sessions", self.payload(), format="json")
        self.assertEqual(r.status_code, 400)
        r = self.client.put(f"{self.base}/sessions/{sid}", self.payload(notes="تعديل"), format="json")
        self.assertEqual(r.status_code, 200, r.content)  # الجلسة القديمة تبقى قابلة للتعديل بنفس الجهاز

    def test_plan_counts_only_completed(self):
        self.client.put(self.base + "/plan", {"planned_sessions": 6, "next_session_at": "2026-12-12T16:00"}, format="json")
        self.client.post(self.base + "/sessions", self.payload(), format="json")
        self.client.post(self.base + "/sessions", self.payload(status="cancelled"), format="json")
        self.client.post(self.base + "/sessions", self.payload(status="no_show"), format="json")
        self.client.post(self.base + "/sessions", self.payload(status="scheduled"), format="json")
        plan = self.client.get(self.base).json()["plan"]
        self.assertEqual((plan["planned_sessions"], plan["completed_sessions"], plan["remaining_sessions"]), (6, 1, 5))
        self.assertTrue(plan["next_session_at"])

    def test_remaining_never_negative(self):
        self.client.put(self.base + "/plan", {"planned_sessions": 1}, format="json")
        for _ in range(3):
            self.client.post(self.base + "/sessions", self.payload(), format="json")
        self.assertEqual(self.client.get(self.base).json()["plan"]["remaining_sessions"], 0)

    def test_update_delete_and_audit_log(self):
        sid = self.client.post(self.base + "/sessions", self.payload(), format="json").json()["id"]
        r = self.client.put(f"{self.base}/sessions/{sid}", self.payload(duration_minutes=60), format="json")
        self.assertEqual(r.json()["duration_minutes"], 60)
        self.assertEqual(self.client.delete(f"{self.base}/sessions/{sid}").status_code, 204)
        self.assertEqual(list(SessionAuditLog.objects.order_by("id").values_list("action", flat=True)), ["create", "update", "delete"])
        self.assertFalse(ContourSession.objects.exists())

    def test_cannot_touch_other_patients_session(self):
        sid = self.client.post(self.base + "/sessions", self.payload(), format="json").json()["id"]
        r = self.client.delete(f"/api/patients/{self.patient2.id}/contour/sessions/{sid}")
        self.assertEqual(r.status_code, 404)

    def test_overview_meta_and_latest(self):
        d = self.client.get(self.base).json()
        self.assertEqual(d["next_session_number"], 1)
        self.assertEqual(d["meta"]["devices"][0]["fields"][0]["label"], "التردد")
        self.client.post(self.base + "/sessions", self.payload(), format="json")
        d = self.client.get(self.base).json()
        self.assertEqual(d["latest"]["weight"], 89)
        self.assertEqual(d["latest"]["weight_date"], "2026-12-05")
