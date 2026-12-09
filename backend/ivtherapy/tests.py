from django.test import TestCase
from rest_framework.test import APIClient

from clinic.models import Patient, User


class IVTests(TestCase):
    def setUp(self):
        self.doc = User.objects.create_user("d@t.local", "x", full_name="D", role="doctor")
        self.sec = User.objects.create_user("s@t.local", "x", full_name="S", role="secretary")
        pu = User.objects.create_user("p@t.local", "x", full_name="P", role="patient")
        self.p = Patient.objects.create(user=pu, file_number="IV-1")
        self.base = f"/api/patients/{self.p.id}/iv"
        self.c = APIClient()

    def body(self, **kw):
        d = {"session_date": "2026-12-09", "services": ["energy_boost"], "notes": ""}
        d.update(kw)
        return d

    def test_secretary_enters_but_cannot_view_edit_delete(self):
        self.c.force_authenticate(self.sec)
        r = self.c.post(self.base + "/sessions", self.body(), format="json")
        self.assertEqual(r.status_code, 201)
        self.assertEqual(list(r.data), ["id"])
        self.assertEqual(self.c.get(self.base).data["sessions"], [])
        sid = r.data["id"]
        self.assertEqual(self.c.put(f"{self.base}/sessions/{sid}", self.body(), format="json").status_code, 403)
        self.assertEqual(self.c.delete(f"{self.base}/sessions/{sid}").status_code, 403)

    def test_iron_type_is_doctor_only(self):
        self.c.force_authenticate(self.sec)
        r = self.c.post(self.base + "/sessions", self.body(services=["iron_infusion"], iron_type="Venofer"), format="json")
        self.assertEqual(r.status_code, 201)
        sid = r.data["id"]
        self.c.force_authenticate(self.doc)
        self.assertEqual(self.c.get(self.base).data["sessions"][0]["iron_type"], "")
        r = self.c.put(f"{self.base}/sessions/{sid}", self.body(services=["iron_infusion"], iron_type="Venofer"), format="json")
        self.assertEqual(r.data["iron_type"], "Venofer")

    def test_iron_type_dropped_without_iron_and_empty_services_rejected(self):
        self.c.force_authenticate(self.sec)
        self.assertEqual(self.c.post(self.base + "/sessions", self.body(services=[]), format="json").status_code, 400)
        self.c.force_authenticate(self.doc)
        self.c.post(self.base + "/sessions", self.body(iron_type="X"), format="json")
        self.assertEqual(self.c.get(self.base).data["sessions"][0]["iron_type"], "")

    def test_doctor_views_edits_deletes(self):
        self.c.force_authenticate(self.doc)
        sid = self.c.post(self.base + "/sessions", self.body(), format="json").data["id"]
        self.assertEqual(len(self.c.get(self.base).data["sessions"]), 1)
        r = self.c.put(f"{self.base}/sessions/{sid}", self.body(services=["nad_drip", "jet_fuel"]), format="json")
        self.assertEqual(r.data["services"], ["nad_drip", "jet_fuel"])
        self.assertEqual(self.c.delete(f"{self.base}/sessions/{sid}").status_code, 204)

    def test_patient_forbidden(self):
        self.c.force_authenticate(self.p.user)
        self.assertEqual(self.c.get(self.base).status_code, 403)

    def test_history_visible_to_secretary_newest_first_without_iron_type(self):
        self.c.force_authenticate(self.sec)
        sid = self.c.post(self.base + "/sessions", self.body(services=["iron_infusion"]), format="json").data["id"]
        self.c.force_authenticate(self.doc)
        self.c.put(f"{self.base}/sessions/{sid}", self.body(services=["iron_infusion", "jet_fuel"], iron_type="Venofer"), format="json")
        self.c.delete(f"{self.base}/sessions/{sid}")
        self.c.force_authenticate(self.sec)
        h = self.c.get(self.base).data["history"]
        self.assertEqual([e["action"] for e in h], ["delete", "update", "create"])
        self.assertEqual(h[1]["added"], ["jet_fuel"])
        self.assertTrue(all(e["iron_type"] == "" for e in h))
        self.c.force_authenticate(self.doc)
        self.assertEqual(self.c.get(self.base).data["history"][1]["iron_type"], "Venofer")
