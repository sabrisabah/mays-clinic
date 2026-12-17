import io
import shutil
import tempfile
import time
import uuid
from datetime import timedelta

from django.core import signing
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image
from rest_framework.test import APIClient
from rest_framework_simplejwt.tokens import RefreshToken

from clinic.models import Assessment, Patient, User
from .models import BookingRequest, BookingSettings, StaffNotification
from .services import baghdad_today, normalize_iraqi_phone
from .views import FORM_TOKEN_SALT

TMP = tempfile.mkdtemp()


def img_bytes(fmt="PNG", size=(40, 30), exif=False):
    buf = io.BytesIO()
    im = Image.new("RGB", size, (200, 30, 30))
    kw = {}
    if exif and fmt == "JPEG":
        e = Image.Exif()
        e[0x010F] = "SecretCameraMaker"  # Make
        kw["exif"] = e.tobytes()
    im.save(buf, format=fmt, **kw)
    return buf.getvalue()


@override_settings(PRIVATE_MEDIA_ROOT=TMP, MEDIA_ROOT=TMP + "/public")
class BookingTests(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(TMP, ignore_errors=True)

    def setUp(self):
        cache.clear()
        self.sec = User.objects.create_user(email="sec@x.test", password="pw123456", full_name="سكرتيرة اختبار", role="secretary")
        self.doc = User.objects.create_user(email="doc@x.test", password="pw123456", full_name="طبيبة اختبار", role="doctor")
        self.pat_user = User.objects.create_user(email="p@x.test", password="1234", full_name="مريض قديم", phone="07701112222", role="patient")
        self.patient = Patient.objects.create(user=self.pat_user, file_number="MAYS-0001", age=30)
        Assessment.objects.create(patient=self.patient)
        self.anon = APIClient(enforce_csrf_checks=True)

    # ---- helpers ----
    def staff(self, user=None):
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION="Bearer " + str(RefreshToken.for_user(user or self.sec).access_token))
        return c

    def form(self, **over):
        cfg = self.anon.get("/api/booking/public/config")
        self.assertEqual(cfg.status_code, 200)
        token = signing.dumps(int(time.time()) - 10, salt=FORM_TOKEN_SALT)
        data = {
            "idempotency_key": str(uuid.uuid4()), "form_token": token,
            "full_name": "سارة أحمد علي", "age": "٢٨", "phone": "0770 123 4567",
            "governorate": "بغداد", "area": "الكرادة",
            "requested_date": (baghdad_today() + timedelta(days=2)).isoformat(),
            "visit_type": "clinic", "notes": "", "consent": "true",
        }
        data.update(over)
        return data

    def submit(self, data, fmt="multipart"):
        csrf = self.anon.cookies["csrftoken"].value
        return self.anon.post("/api/booking/public/requests", data, format=fmt, HTTP_X_CSRFTOKEN=csrf)

    # 1 + 6 + 8
    def test_clinic_request_saved_notified_no_patient_created(self):
        patients_before, assess_before = Patient.objects.count(), Assessment.objects.count()
        with self.captureOnCommitCallbacks(execute=True):
            r = self.submit(self.form())
        self.assertEqual(r.status_code, 201, r.content)
        req = BookingRequest.objects.get(tracking_code=r.json()["tracking_code"])
        self.assertEqual(req.phone, "+9647701234567")
        self.assertEqual(req.age, 28)
        self.assertEqual(req.payment_status, "not_required")
        self.assertEqual(req.status, "pending")
        self.assertTrue(req.consent_given and req.consent_at)
        self.assertEqual((Patient.objects.count(), Assessment.objects.count()), (patients_before, assess_before))
        n = StaffNotification.objects.filter(recipient=self.sec, booking_request=req)
        self.assertEqual(n.count(), 1)
        self.assertIn("زيارة العيادة", n.first().message)
        lst = self.staff().get("/api/booking/staff/requests").json()
        self.assertEqual(lst["results"][0]["tracking_code"], req.tracking_code)
        notif = self.staff().get("/api/booking/staff/notifications").json()
        self.assertEqual(notif["unread"], 1)

    # 2 + 4
    def test_online_request_with_valid_proof_strips_exif(self):
        cfg = self.anon.get("/api/booking/public/config").json()
        self.assertEqual(cfg["card_number"], "7113596071")
        self.assertEqual(cfg["online_fee_iqd"], 50000)
        f = SimpleUploadedFile("receipt.jpg", img_bytes("JPEG", exif=True), content_type="image/jpeg")
        with self.captureOnCommitCallbacks(execute=True):
            r = self.submit(self.form(visit_type="online", payment_proof=f))
        self.assertEqual(r.status_code, 201, r.content)
        req = BookingRequest.objects.get(tracking_code=r.json()["tracking_code"])
        self.assertEqual(req.payment_status, "proof_uploaded")
        self.assertEqual(req.fee_iqd, 50000)
        self.assertTrue(req.payment_proof.name.startswith("payment_proofs/"))
        self.assertNotIn("receipt", req.payment_proof.name)
        with req.payment_proof.open("rb") as fh:
            raw = fh.read()
        self.assertNotIn(b"SecretCameraMaker", raw)
        self.assertNotIn(b"Exif", raw[:200])
        self.assertIn("بانتظار التحقق من الدفع", StaffNotification.objects.get(recipient=self.sec).message)

    def test_online_without_proof_is_awaiting_payment(self):
        r = self.submit(self.form(visit_type="online"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(r.json()["payment_status"], "awaiting_payment")

    def test_clinic_visit_ignores_proof(self):
        f = SimpleUploadedFile("a.png", img_bytes(), content_type="image/png")
        r = self.submit(self.form(payment_proof=f))
        req = BookingRequest.objects.get(tracking_code=r.json()["tracking_code"])
        self.assertFalse(req.payment_proof)
        self.assertEqual(req.fee_iqd, 0)

    # 4 — rejections
    def test_rejects_fake_and_large_and_gif(self):
        fake = SimpleUploadedFile("x.png", b"<?php echo 1; ?>", content_type="image/png")
        r = self.submit(self.form(visit_type="online", payment_proof=fake))
        self.assertEqual(r.status_code, 400)
        self.assertIn("payment_proof", r.json())
        gif = SimpleUploadedFile("x.png", img_bytes("GIF"), content_type="image/png")
        r = self.submit(self.form(visit_type="online", payment_proof=gif))
        self.assertEqual(r.status_code, 400)
        big = SimpleUploadedFile("x.png", b"\x89PNG" + b"0" * (5 * 1024 * 1024 + 10), content_type="image/png")
        r = self.submit(self.form(visit_type="online", payment_proof=big))
        self.assertEqual(r.status_code, 400)
        self.assertIn("5", r.json()["payment_proof"][0])
        self.assertEqual(BookingRequest.objects.count(), 0)

    # 5 + 13
    def test_proof_and_staff_api_not_public(self):
        f = SimpleUploadedFile("a.webp", img_bytes("WEBP"), content_type="image/webp")
        r = self.submit(self.form(visit_type="online", payment_proof=f))
        req = BookingRequest.objects.get(tracking_code=r.json()["tracking_code"])
        anon = APIClient()
        for url in (f"/api/booking/staff/requests/{req.id}/proof", "/api/booking/staff/requests",
                    f"/api/booking/staff/requests/{req.id}", "/api/booking/staff/notifications"):
            self.assertEqual(anon.get(url).status_code, 401, url)
        self.assertEqual(self.staff(self.pat_user).get(f"/api/booking/staff/requests/{req.id}/proof").status_code, 403)
        self.assertEqual(self.staff(self.pat_user).get("/api/booking/staff/requests").status_code, 403)
        # Not under the public /media/ route either.
        self.assertEqual(anon.get("/media/" + req.payment_proof.name).status_code, 404)
        ok = self.staff().get(f"/api/booking/staff/requests/{req.id}/proof")
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok["Content-Type"], "image/webp")
        self.assertIn("no-store", ok["Cache-Control"])

    def test_csrf_required(self):
        self.anon.get("/api/booking/public/config")
        r = self.anon.post("/api/booking/public/requests", self.form(), format="multipart")
        self.assertEqual(r.status_code, 403)

    # idempotency
    def test_double_submit_creates_one(self):
        data = self.form()
        with self.captureOnCommitCallbacks(execute=True):
            a = self.submit(dict(data))
            b = self.submit(dict(data))
        self.assertEqual(a.status_code, 201)
        self.assertEqual(b.status_code, 200)
        self.assertEqual(a.json()["tracking_code"], b.json()["tracking_code"])
        self.assertEqual(BookingRequest.objects.count(), 1)
        self.assertEqual(StaffNotification.objects.filter(recipient=self.sec).count(), 1)

    def test_shared_family_phone_allowed(self):
        self.submit(self.form(full_name="أم أحمد كريم"))
        r = self.submit(self.form(full_name="أحمد كريم حسن"))
        self.assertEqual(r.status_code, 201)
        self.assertEqual(BookingRequest.objects.filter(phone="+9647701234567").count(), 2)

    def test_validation(self):
        r = self.submit(self.form(requested_date=(baghdad_today() - timedelta(days=1)).isoformat()))
        self.assertIn("requested_date", r.json())
        r = self.submit(self.form(phone="12345"))
        self.assertIn("phone", r.json())
        r = self.submit(self.form(age="200"))
        self.assertIn("age", r.json())
        r = self.submit(self.form(consent="false"))
        self.assertIn("consent", r.json())
        r = self.submit(self.form(full_name="سارة"))
        self.assertIn("full_name", r.json())
        r = self.submit(self.form(website="http://spam"))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(BookingRequest.objects.count(), 0)

    def test_phone_formats(self):
        for raw in ["07701234567", "7701234567", "9647701234567", "+964 770 123 4567", "009647701234567", "٠٧٧٠١٢٣٤٥٦٧"]:
            self.assertEqual(normalize_iraqi_phone(raw), "+9647701234567", raw)
        for raw in ["0770123456", "06701234567", "+15551234567", "abc"]:
            self.assertIsNone(normalize_iraqi_phone(raw), raw)

    def test_rate_limit(self):
        codes = [self.submit(self.form(full_name=f"زائر رقم{'ا' * i} اختبار")).status_code for i in range(8)]
        self.assertIn(400, codes[6:])

    # 7
    def test_search_by_name_phone_code(self):
        r = self.submit(self.form())
        code = r.json()["tracking_code"]
        c = self.staff()
        for q in ["سارة", "07701234567", "1234567", code]:
            self.assertEqual(c.get("/api/booking/staff/requests", {"q": q}).json()["count"], 1, q)
        self.assertEqual(c.get("/api/booking/staff/requests", {"q": "غير موجود"}).json()["count"], 0)
        self.assertEqual(c.get("/api/booking/staff/requests", {"visit_type": "online"}).json()["count"], 0)

    def _req(self, **over):
        r = self.submit(self.form(**over))
        return BookingRequest.objects.get(tracking_code=r.json()["tracking_code"])

    def act(self, req, user=None, **body):
        return self.staff(user).post(f"/api/booking/staff/requests/{req.id}/action", body, format="json")

    # 9 — link existing, candidates
    def test_candidates_and_link_existing(self):
        req = self._req(phone="07701112222", full_name="مريض قديم جداً")
        cands = self.staff().get(f"/api/booking/staff/requests/{req.id}/candidates").json()
        self.assertEqual(cands[0]["patient_id"], self.patient.id)
        self.assertIn("رقم الهاتف", cands[0]["match"])
        req.refresh_from_db()
        self.assertIsNone(req.patient)  # nothing merged automatically
        r = self.act(req, action="link_patient", patient_id=self.patient.id)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["patient"]["file_number"], "MAYS-0001")

    def test_create_patient_after_review(self):
        req = self._req()
        r = self.act(req, action="create_patient", patient={
            "name_first": "سارة", "name_father": "أحمد", "name_grandfather": "علي", "national_id": "199012345678",
            "gender": "أنثى", "age": 28, "phone": "07701234567"})
        self.assertEqual(r.status_code, 200, r.content)
        p = Patient.objects.get(national_id="199012345678")
        self.assertEqual(p.user.phone, "07701234567")
        self.assertEqual(p.address, "بغداد — الكرادة")
        self.assertTrue(hasattr(p, "assessment"))
        self.assertFalse(p.assessment.appointment_booked)
        # PIN is generated server-side; with no WhatsApp bridge configured in
        # tests the send fails and the PIN comes back as the fallback.
        self.assertFalse(r.json()["whatsapp_sent"])
        self.assertTrue(p.user.check_password(r.json()["temp_password"]))

    # 10 + 11
    def test_online_needs_verified_payment_then_confirm_and_conflicts(self):
        req = self._req(visit_type="online")
        self.act(req, action="link_patient", patient_id=self.patient.id)
        d = (baghdad_today() + timedelta(days=3)).isoformat()
        r = self.act(req, action="confirm", date=d, time="10:00")
        self.assertEqual(r.status_code, 400)
        self.assertIn("الكشفية", r.json()["detail"][0] if isinstance(r.json()["detail"], list) else r.json()["detail"])
        self.assertEqual(self.act(req, action="verify_payment").json()["payment_status"], "verified")

        # another patient already booked at 10:15 → conflict within 30 min
        u2 = User.objects.create_user(email="p2@x.test", password="1234", full_name="مريض آخر", phone="07709998888", role="patient")
        p2 = Patient.objects.create(user=u2, file_number="MAYS-0002", age=40)
        from .services import clinic_datetime
        from datetime import date, time as t
        Assessment.objects.create(patient=p2, appointment_booked=True,
                                  visit_date=clinic_datetime(date.fromisoformat(d), t(10, 15)))
        r = self.act(req, action="confirm", date=d, time="10:00")
        self.assertEqual(r.status_code, 400)
        self.assertIn("تعارض", str(r.json()))
        r = self.act(req, action="confirm", date=d, time="11:00")
        self.assertEqual(r.status_code, 200, r.content)
        body = r.json()
        self.assertEqual((body["status"], body["appointment_date"], body["appointment_time"]), ("confirmed", d, "11:00"))
        self.assertEqual(body["requested_date"], req.requested_date.isoformat())  # original kept
        a = Assessment.objects.get(patient=self.patient)
        self.assertTrue(a.appointment_booked)
        self.assertEqual(a.visit_date.strftime("%H:%M"), "11:00")  # same convention as AppointmentView
        # duplicate confirm blocked
        r = self.act(req, action="confirm", date=d, time="12:00")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(BookingRequest.objects.get(id=req.id).appointment_at.strftime("%H:%M"), "11:00")

    def test_confirm_requires_patient(self):
        req = self._req()
        r = self.act(req, action="confirm", date=(baghdad_today() + timedelta(days=1)).isoformat(), time="09:00")
        self.assertEqual(r.status_code, 400)

    # 12
    def test_reschedule_and_cancel_update_appointment(self):
        req = self._req()
        self.act(req, action="link_patient", patient_id=self.patient.id)
        d = (baghdad_today() + timedelta(days=4)).isoformat()
        self.act(req, action="confirm", date=d, time="09:00")
        r = self.act(req, action="reschedule", date=d, time="13:30")
        self.assertEqual(r.json()["appointment_time"], "13:30")
        a = Assessment.objects.get(patient=self.patient)
        self.assertEqual(a.visit_date.strftime("%H:%M"), "13:30")
        r = self.act(req, action="cancel", reason="اعتذار المريض")
        self.assertEqual(r.json()["status"], "cancelled")
        a.refresh_from_db()
        self.assertFalse(a.appointment_booked)
        actions = [e["action"] for e in r.json()["events"]]
        for x in ("created", "patient_linked", "confirmed", "rescheduled", "cancelled"):
            self.assertIn(x, actions)

    def test_notification_mark_read_and_opening_request(self):
        with self.captureOnCommitCallbacks(execute=True):
            req = self._req()
        c = self.staff()
        self.assertEqual(c.get("/api/booking/staff/notifications").json()["unread"], 1)
        c.get(f"/api/booking/staff/requests/{req.id}")
        self.assertEqual(c.get("/api/booking/staff/notifications").json()["unread"], 0)
        # doctor's copy is independent
        d = self.staff(self.doc)
        self.assertEqual(d.get("/api/booking/staff/notifications").json()["unread"], 1)
        d.post("/api/booking/staff/notifications", {"all": True}, format="json")
        self.assertEqual(d.get("/api/booking/staff/notifications").json()["unread"], 0)

    def test_settings_doctor_only_and_logged(self):
        r = self.staff().put("/api/booking/staff/settings", {"online_fee_iqd": 60000, "card_number": "1111", "appointment_minutes": 30}, format="json")
        self.assertEqual(r.status_code, 403)
        r = self.staff(self.doc).put("/api/booking/staff/settings", {"online_fee_iqd": 60000, "card_number": "7113596071", "appointment_minutes": 30}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(BookingSettings.load().online_fee_iqd, 60000)
        self.assertEqual(r.json()["log"][0]["field"], "online_fee_iqd")
        self.assertEqual(self.anon.get("/api/booking/public/config").json()["online_fee_iqd"], 60000)

    def test_late_proof_upload_by_patient(self):
        req = self._req(visit_type="online")
        csrf = self.anon.cookies["csrftoken"].value
        f = SimpleUploadedFile("p.png", img_bytes(), content_type="image/png")
        r = self.anon.post("/api/booking/public/proof", {"tracking_code": req.tracking_code, "phone": "07701234567", "payment_proof": f},
                           format="multipart", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(r.status_code, 200, r.content)
        req.refresh_from_db()
        self.assertEqual(req.payment_status, "proof_uploaded")
        f = SimpleUploadedFile("p.png", img_bytes(), content_type="image/png")
        r = self.anon.post("/api/booking/public/proof", {"tracking_code": req.tracking_code, "phone": "07700000000", "payment_proof": f},
                           format="multipart", HTTP_X_CSRFTOKEN=csrf)
        self.assertEqual(r.status_code, 400)

    # 15 — existing endpoints still work
    def test_existing_endpoints_unaffected(self):
        c = self.staff()
        self.assertEqual(c.get("/api/patients").status_code, 200)
        r = c.put(f"/api/patients/{self.patient.id}/appointment", {"visit_date": baghdad_today().isoformat(), "visit_time": "10:00"}, format="json")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(APIClient().get("/api/health").status_code, 200)
