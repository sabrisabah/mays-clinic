from datetime import date, timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import Invoice, MounjaroDose, Patient, Service, ServiceVariant, User
from .serializers import CLINIC_TZ, InvoiceSerializer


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



class InvoicePermissionTests(TestCase):
    """Secretary owns day-to-day invoice editing (items at their catalog
    price, payment, notes); the doctor can only view, except: correcting a
    locked (fully-paid) invoice, cancel/refund, and — since price/discount
    control is the doctor's — adding a priced item herself (catalog or
    custom) even on a non-locked invoice."""

    def setUp(self):
        self.doctor = User.objects.create_user("doc2@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec2@test.local", "x", full_name="Sec", role="secretary")
        pu = User.objects.create_user("p2@test.local", "x", full_name="Pat", role="patient")
        self.patient = Patient.objects.create(user=pu, file_number="T-2")
        self.service = Service.objects.create(name="كشفية", category="كشفية ومتابعة", price=10000)
        self.client = APIClient()

    def _create_invoice_as_secretary(self):
        self.client.force_authenticate(self.secretary)
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        return Invoice.objects.get(id=r.data["id"])

    def test_secretary_creates_invoice(self):
        invoice = self._create_invoice_as_secretary()
        self.assertEqual(invoice.patient_id, self.patient.id)

    def test_doctor_cannot_create_invoice(self):
        self.client.force_authenticate(self.doctor)
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_creating_invoice_again_reuses_open_unpaid_invoice(self):
        # One visit shouldn't fragment into two open invoices -- asking for
        # a new one while the last is still unpaid just hands back the
        # existing one so the secretary keeps adding to it.
        invoice = self._create_invoice_as_secretary()
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["id"], invoice.id)
        self.assertEqual(Invoice.objects.filter(patient=self.patient).count(), 1)

    def test_creating_invoice_again_reuses_open_partial_invoice(self):
        invoice = self._create_invoice_as_secretary()
        self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_payment", "payment_method": "نقدا", "amount_paid": 4000},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_status, "مدفوعة جزئيا")

        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["id"], invoice.id)

    def test_creating_invoice_after_previous_one_paid_makes_a_new_one(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertNotEqual(r.data["id"], invoice.id)
        self.assertEqual(Invoice.objects.filter(patient=self.patient).count(), 2)

    def test_both_roles_can_view_invoice(self):
        invoice = self._create_invoice_as_secretary()
        for user in (self.secretary, self.doctor):
            self.client.force_authenticate(user)
            r = self.client.get(f"/api/invoices/{invoice.id}")
            self.assertEqual(r.status_code, 200, r.content)

    def test_secretary_adds_catalog_item_to_unlocked_invoice(self):
        invoice = self._create_invoice_as_secretary()
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)

    def test_doctor_can_add_catalog_item_to_unlocked_invoice(self):
        invoice = self._create_invoice_as_secretary()
        self.client.force_authenticate(self.doctor)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)

    def test_secretary_cannot_add_custom_item(self):
        """A custom (non-catalog) item has no pinned price — that's a price
        decision, so it's doctor-only now, even on a non-locked invoice."""
        invoice = self._create_invoice_as_secretary()
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"item_name": "استشارة خاصة", "unit_price": 30000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 403)

    def test_doctor_can_add_custom_item_at_her_own_price(self):
        invoice = self._create_invoice_as_secretary()
        self.client.force_authenticate(self.doctor)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"item_name": "استشارة خاصة", "unit_price": 30000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["unit_price"], 30000)

    def test_secretary_cannot_override_catalog_price(self):
        """unit_price is always pinned to the service's own price server-side
        — a secretary typing a different number is silently ignored, not
        just rejected, so there's no way to under/over-bill via this field."""
        invoice = self._create_invoice_as_secretary()
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 1, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["unit_price"], 10000)

    def test_secretary_can_edit_catalog_item_quantity(self):
        invoice = self._create_invoice_as_secretary()
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        item_id = r.data["id"]
        r = self.client.put(
            f"/api/invoices/{invoice.id}/items/{item_id}",
            {"service": self.service.id, "item_name": "كشفية", "quantity": 2},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["quantity"], 2)
        # unit_price is still pinned server-side to the catalog price, not
        # whatever the client sent (or omitted).
        self.assertEqual(r.data["unit_price"], 10000)

    def test_secretary_cannot_edit_custom_item(self):
        invoice = self._create_invoice_as_secretary()
        self.client.force_authenticate(self.doctor)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"item_name": "استشارة خاصة", "unit_price": 30000, "quantity": 1},
            format="json",
        )
        item_id = r.data["id"]
        self.client.force_authenticate(self.secretary)
        r = self.client.put(
            f"/api/invoices/{invoice.id}/items/{item_id}",
            {"item_name": "استشارة خاصة", "unit_price": 30000, "quantity": 2},
            format="json",
        )
        self.assertEqual(r.status_code, 403)

    def test_item_is_paid_reflects_how_much_has_been_received_so_far(self):
        # Two 10,000 items, only the first is covered by what's been paid.
        invoice = self._create_invoice_as_secretary()
        r1 = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        r2 = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        self.assertFalse(r1.data["is_paid"])
        self.assertFalse(r2.data["is_paid"])

        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_payment", "payment_method": "نقدا", "amount_paid": 10000},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        items_by_order = sorted(r.data["items"], key=lambda it: it["order"])
        self.assertTrue(items_by_order[0]["is_paid"])
        self.assertFalse(items_by_order[1]["is_paid"])

    def _lock_invoice(self, invoice):
        self.client.force_authenticate(self.secretary)
        self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_payment", "payment_method": "نقدا", "amount_paid": 10000},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertTrue(invoice.is_locked)
        return invoice

    def test_secretary_cannot_edit_locked_invoice(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        r = self.client.put(f"/api/invoices/{invoice.id}", {"notes": "x"}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_doctor_corrects_locked_invoice_without_reason_upfront(self):
        # The doctor's correction goes through immediately -- no reason is
        # required from her in the moment. The invoice just ends up
        # "pending a reason" for the secretary to document afterward.
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        r = self.client.put(f"/api/invoices/{invoice.id}", {"notes": "تصحيح"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.last_correction_reason, "")
        self.assertEqual(invoice.last_correction_by, self.doctor)
        self.assertTrue(InvoiceSerializer(invoice).data["correction_reason_pending"])

    def test_secretary_records_correction_reason_after_doctor_corrects(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        self.client.put(f"/api/invoices/{invoice.id}", {"notes": "تصحيح"}, format="json")

        self.client.force_authenticate(self.secretary)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_correction_reason", "reason": "خطأ مطبعي بسعر الخدمة"},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.last_correction_reason, "خطأ مطبعي بسعر الخدمة")
        self.assertEqual(invoice.correction_reason_recorded_by, self.secretary)
        self.assertFalse(InvoiceSerializer(invoice).data["correction_reason_pending"])

    def test_doctor_cannot_record_correction_reason(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        self.client.put(f"/api/invoices/{invoice.id}", {"notes": "تصحيح"}, format="json")
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_correction_reason", "reason": "خطأ"},
            format="json",
        )
        self.assertEqual(r.status_code, 403)

    def test_record_correction_reason_requires_pending_correction(self):
        # No correction has ever happened on this invoice -- nothing to document.
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.secretary)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_correction_reason", "reason": "خطأ"},
            format="json",
        )
        self.assertEqual(r.status_code, 400)

    def test_record_correction_reason_requires_nonempty_reason(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        self.client.put(f"/api/invoices/{invoice.id}", {"notes": "تصحيح"}, format="json")
        self.client.force_authenticate(self.secretary)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_correction_reason", "reason": "  "},
            format="json",
        )
        self.assertEqual(r.status_code, 400)

    def test_doctor_correction_that_adds_item_unlocks_invoice_as_partial(self):
        # The invoice was fully paid and locked at 10,000. A doctor
        # correction adds another 10,000 service on top -- now only half
        # of what's owed has been collected, so the badge/lock has to
        # reflect that instead of still reading "مدفوعة".
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_status, "مدفوعة جزئيا")
        self.assertFalse(invoice.is_locked)
        self.assertEqual(invoice.total_due(), 20000)

    def test_removing_item_relocks_invoice_once_remaining_is_covered_again(self):
        invoice = self._lock_invoice(self._create_invoice_as_secretary())
        self.client.force_authenticate(self.doctor)
        r = self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        added_item_id = r.data["id"]
        invoice.refresh_from_db()
        self.assertFalse(invoice.is_locked)

        r = self.client.delete(f"/api/invoices/{invoice.id}/items/{added_item_id}")
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.payment_status, "مدفوعة")
        self.assertTrue(invoice.is_locked)

    def test_record_payment_accumulates_instead_of_overwriting(self):
        # Collecting money is two installments on the same invoice --
        # the second "تسجيل الدفع" has to add to what's already been
        # received, not wipe it out.
        invoice = self._create_invoice_as_secretary()
        self.client.post(
            f"/api/invoices/{invoice.id}/items",
            {"service": self.service.id, "item_name": "كشفية", "unit_price": 10000, "quantity": 1},
            format="json",
        )
        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_payment", "payment_method": "نقدا", "amount_paid": 4000},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.amount_paid, 4000)
        self.assertEqual(invoice.payment_status, "مدفوعة جزئيا")

        r = self.client.post(
            f"/api/invoices/{invoice.id}/action",
            {"action": "record_payment", "payment_method": "نقدا", "amount_paid": 6000},
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        invoice.refresh_from_db()
        self.assertEqual(invoice.amount_paid, 10000)
        self.assertEqual(invoice.payment_status, "مدفوعة")
        self.assertTrue(invoice.is_locked)

    def test_cancel_still_doctor_only(self):
        invoice = self._create_invoice_as_secretary()
        self.client.force_authenticate(self.secretary)
        r = self.client.post(f"/api/invoices/{invoice.id}/action", {"action": "cancel", "reason": "x"}, format="json")
        self.assertEqual(r.status_code, 403)
        self.client.force_authenticate(self.doctor)
        r = self.client.post(f"/api/invoices/{invoice.id}/action", {"action": "cancel", "reason": "x"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)

    def test_export_is_secretary_only(self):
        invoice = self._create_invoice_as_secretary()
        r = self.client.get(f"/api/invoices/{invoice.id}/export")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r["Content-Type"], "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.client.force_authenticate(self.doctor)
        r = self.client.get(f"/api/invoices/{invoice.id}/export")
        self.assertEqual(r.status_code, 403)


class InvoiceDiscountTests(TestCase):
    """Percentage vs. fixed-amount discount, and that switching type clears
    the other value instead of silently combining them. Discount-granting
    is doctor-only (see InvoiceDetailView.put / DISCOUNT_FIELDS), so these
    tests set up the invoice as the secretary and then apply the discount
    as the doctor, same as the real flow."""

    def setUp(self):
        self.doctor = User.objects.create_user("doc3@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec3@test.local", "x", full_name="Sec", role="secretary")
        pu = User.objects.create_user("p3@test.local", "x", full_name="Pat", role="patient")
        self.patient = Patient.objects.create(user=pu, file_number="T-3")
        service = Service.objects.create(name="كشفية", category="كشفية ومتابعة", price=100000)
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.invoice = Invoice.objects.get(id=r.data["id"])
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": service.id, "item_name": "كشفية", "unit_price": 100000, "quantity": 1},
            format="json",
        )
        self.client.force_authenticate(self.doctor)

    def test_fixed_amount_discount(self):
        r = self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {
                "discount_type": "fixed", "discount_fixed_amount": 15000,
                "discount_reason_key": "الأصدقاء", "discount_approved_by": self.doctor.id,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["discount_amount"], 15000)
        self.assertEqual(r.data["total_due"], 85000)

    def test_fixed_amount_capped_at_subtotal(self):
        r = self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {
                "discount_type": "fixed", "discount_fixed_amount": 999999,
                "discount_reason_key": "الأصدقاء", "discount_approved_by": self.doctor.id,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["discount_amount"], 100000)
        self.assertEqual(r.data["total_due"], 0)

    def test_switching_to_fixed_clears_percentage(self):
        self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {
                "discount_type": "percentage", "discount_pct": 20,
                "discount_reason_key": "الأصدقاء", "discount_approved_by": self.doctor.id,
            },
            format="json",
        )
        r = self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {
                "discount_type": "fixed", "discount_fixed_amount": 5000,
                "discount_reason_key": "الأصدقاء", "discount_approved_by": self.doctor.id,
            },
            format="json",
        )
        self.assertEqual(r.status_code, 200, r.content)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.discount_pct, 0)
        self.assertEqual(self.invoice.discount_fixed_amount, 5000)

    def test_fixed_discount_still_requires_reason(self):
        r = self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {"discount_type": "fixed", "discount_fixed_amount": 5000},
            format="json",
        )
        self.assertEqual(r.status_code, 400)

    def test_secretary_cannot_apply_discount(self):
        self.client.force_authenticate(self.secretary)
        r = self.client.put(
            f"/api/invoices/{self.invoice.id}",
            {"discount_type": "fixed", "discount_fixed_amount": 5000, "discount_reason_key": "الأصدقاء"},
            format="json",
        )
        self.assertEqual(r.status_code, 403)

    def test_secretary_can_still_edit_notes(self):
        """Discount fields are doctor-gated; notes (not a price/discount
        field) stay secretary territory on the same endpoint."""
        self.client.force_authenticate(self.secretary)
        r = self.client.put(f"/api/invoices/{self.invoice.id}", {"notes": "ملاحظة"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)


class InvoiceDietPlanBundleTests(TestCase):
    """Adding the consultation ("كشفية الطبيب") to an invoice must
    automatically and mandatorily bill the diet plan alongside it."""

    def setUp(self):
        self.secretary = User.objects.create_user("sec4@test.local", "x", full_name="Sec", role="secretary")
        pu = User.objects.create_user("p4@test.local", "x", full_name="Pat", role="patient")
        self.patient = Patient.objects.create(user=pu, file_number="T-4")
        self.consultation_service, _ = Service.objects.get_or_create(name="كشفية الطبيب", defaults={"category": "كشفية ومتابعة", "price": 25000})
        self.inbody_service, _ = Service.objects.get_or_create(name="فحص جهاز InBody", defaults={"category": "فحوصات", "price": 15000})
        Service.objects.get_or_create(name="إعداد النظام الغذائي", defaults={"category": "أنظمة غذائية", "price": 25000})
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.invoice = Invoice.objects.get(id=r.data["id"])

    def test_consultation_auto_bundles_diet_plan(self):
        r = self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.consultation_service.id, "item_name": "كشفية الطبيب", "unit_price": 25000, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        items = list(self.invoice.items.all())
        self.assertEqual(len(items), 2)
        bundled = [i for i in items if i.is_bundled]
        self.assertEqual(len(bundled), 1)
        self.assertEqual(bundled[0].item_name, "إعداد النظام الغذائي")
        self.assertEqual(bundled[0].unit_price, 25000)

    def test_bundle_not_duplicated_on_second_consultation_item(self):
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.consultation_service.id, "item_name": "كشفية الطبيب", "unit_price": 25000, "quantity": 1},
            format="json",
        )
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.consultation_service.id, "item_name": "كشفية الطبيب", "unit_price": 25000, "quantity": 1},
            format="json",
        )
        bundled = self.invoice.items.filter(is_bundled=True)
        self.assertEqual(bundled.count(), 1)

    def test_bundled_item_cannot_be_deleted_directly(self):
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.consultation_service.id, "item_name": "كشفية الطبيب", "unit_price": 25000, "quantity": 1},
            format="json",
        )
        bundled_item = self.invoice.items.get(is_bundled=True)
        r = self.client.delete(f"/api/invoices/{self.invoice.id}/items/{bundled_item.id}")
        self.assertEqual(r.status_code, 403)

    def test_deleting_consultation_removes_its_bundle(self):
        r = self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.consultation_service.id, "item_name": "كشفية الطبيب", "unit_price": 25000, "quantity": 1},
            format="json",
        )
        consultation_item_id = r.data["id"]
        r = self.client.delete(f"/api/invoices/{self.invoice.id}/items/{consultation_item_id}")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.invoice.items.count(), 0)

    def test_unrelated_item_does_not_trigger_bundle(self):
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": self.inbody_service.id, "item_name": "فحص جهاز InBody", "unit_price": 15000, "quantity": 1},
            format="json",
        )
        self.assertEqual(self.invoice.items.count(), 1)


class ServiceOfferTests(TestCase):
    """Seasonal offer: a temporary discounted price on an existing service,
    doctor-only to manage, manual activation/deactivation only."""

    def setUp(self):
        self.doctor = User.objects.create_user("doc5@test.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec5@test.local", "x", full_name="Sec", role="secretary")
        self.service = Service.objects.create(name="جلسة تذويب الدهون", category="جلسات", price=150000)
        self.client = APIClient()

    def test_doctor_can_activate_offer(self):
        self.client.force_authenticate(self.doctor)
        r = self.client.put(f"/api/services/{self.service.id}", {"offer_price": 100000, "offer_active": True}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["effective_price"], 100000)
        self.service.refresh_from_db()
        self.assertEqual(self.service.price, 150000)  # normal price untouched

    def test_secretary_cannot_manage_offer(self):
        self.client.force_authenticate(self.secretary)
        r = self.client.put(f"/api/services/{self.service.id}", {"offer_price": 100000, "offer_active": True}, format="json")
        self.assertEqual(r.status_code, 403)

    def test_cannot_activate_offer_without_price(self):
        self.client.force_authenticate(self.doctor)
        r = self.client.put(f"/api/services/{self.service.id}", {"offer_active": True}, format="json")
        self.assertEqual(r.status_code, 400)

    def test_deactivating_offer_restores_normal_price(self):
        self.client.force_authenticate(self.doctor)
        self.client.put(f"/api/services/{self.service.id}", {"offer_price": 100000, "offer_active": True}, format="json")
        r = self.client.put(f"/api/services/{self.service.id}", {"offer_active": False}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.data["effective_price"], 150000)

    def test_invoice_item_can_be_billed_at_offer_price(self):
        """The secretary still sends whatever unit_price the picker prefilled
        (effective_price) — this just confirms the invoice accepts it."""
        self.client.force_authenticate(self.doctor)
        self.client.put(f"/api/services/{self.service.id}", {"offer_price": 100000, "offer_active": True}, format="json")
        self.service.refresh_from_db()
        pu = User.objects.create_user("p5@test.local", "x", full_name="Pat", role="patient")
        patient = Patient.objects.create(user=pu, file_number="T-5")
        self.client.force_authenticate(self.secretary)
        r = self.client.post("/api/invoices", {"patient": patient.id}, format="json")
        invoice_id = r.data["id"]
        r = self.client.post(
            f"/api/invoices/{invoice_id}/items",
            {"service": self.service.id, "item_name": self.service.name, "unit_price": self.service.effective_price, "quantity": 1},
            format="json",
        )
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.data["unit_price"], 100000)


class InvoiceWhatsAppSendTests(TestCase):
    """Sending an invoice summary to the patient over WhatsApp (secretary-
    only), reusing reminders.services.whatsapp's existing bridge — no new
    sending infrastructure of its own."""

    def setUp(self):
        self.secretary = User.objects.create_user("sec6@test.local", "x", full_name="Sec", role="secretary")
        self.doctor = User.objects.create_user("doc6@test.local", "x", full_name="Doc", role="doctor")
        pu = User.objects.create_user("p6@test.local", "x", full_name="Pat", role="patient", phone="07701234567")
        self.patient = Patient.objects.create(user=pu, file_number="T-6")
        service = Service.objects.create(name="كشفية", category="كشفية ومتابعة", price=25000)
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.invoice = Invoice.objects.get(id=r.data["id"])
        self.client.post(
            f"/api/invoices/{self.invoice.id}/items",
            {"service": service.id, "item_name": "كشفية", "unit_price": 25000, "quantity": 1},
            format="json",
        )

    @patch("reminders.services.whatsapp.send_via_bridge")
    def test_secretary_can_send_invoice(self, mock_send):
        mock_send.return_value = {"success": True, "message_id": "abc123"}
        r = self.client.post(f"/api/invoices/{self.invoice.id}/action", {"action": "send_whatsapp"}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNotNone(r.data["whatsapp_sent_at"])
        mock_send.assert_called_once()
        sent_text = mock_send.call_args[0][1]
        self.assertIn("كشفية", sent_text)
        self.assertIn("25,000 د.ع", sent_text)

    def test_doctor_cannot_send_invoice(self):
        self.client.force_authenticate(self.doctor)
        r = self.client.post(f"/api/invoices/{self.invoice.id}/action", {"action": "send_whatsapp"}, format="json")
        self.assertEqual(r.status_code, 403)

    @patch("reminders.services.whatsapp.send_via_bridge")
    def test_bridge_failure_surfaces_as_validation_error(self, mock_send):
        from reminders.services.whatsapp import WhatsAppServiceError
        mock_send.side_effect = WhatsAppServiceError("جلسة WhatsApp غير متصلة حالياً")
        r = self.client.post(f"/api/invoices/{self.invoice.id}/action", {"action": "send_whatsapp"}, format="json")
        self.assertEqual(r.status_code, 400)
        self.invoice.refresh_from_db()
        self.assertIsNone(self.invoice.whatsapp_sent_at)

    def test_missing_phone_is_rejected(self):
        self.invoice.patient.user.phone = None
        self.invoice.patient.user.save(update_fields=["phone"])
        r = self.client.post(f"/api/invoices/{self.invoice.id}/action", {"action": "send_whatsapp"}, format="json")
        self.assertEqual(r.status_code, 400)


class RegisterNationalIdOptionalTests(TestCase):
    """Secretary/doctor staff registration (POST /api/auth/register): the
    unified ID card number (national_id) must stay digits-only when given,
    but must not be required — the secretary can leave it blank and
    registration still completes."""

    def setUp(self):
        self.secretary = User.objects.create_user("sec2@test.local", "x", full_name="Sec", role="secretary")
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)

    def _payload(self, **overrides):
        payload = {
            "name_first": "سارة", "name_father": "أحمد", "age": 30, "gender": "أنثى",
            "phone": "07709990001", "visit_date": date.today().isoformat(), "password": "1234",
        }
        payload.update(overrides)
        return payload

    def test_registration_succeeds_with_blank_national_id(self):
        r = self.client.post("/api/auth/register", self._payload(national_id=""), format="json")
        self.assertEqual(r.status_code, 201, r.content)
        patient = Patient.objects.get(user__phone="07709990001")
        self.assertEqual(patient.national_id, "")

    def test_registration_succeeds_with_national_id_omitted(self):
        payload = self._payload(phone="07709990002")
        r = self.client.post("/api/auth/register", payload, format="json")
        self.assertEqual(r.status_code, 201, r.content)

    def test_two_patients_can_both_have_blank_national_id(self):
        r1 = self.client.post("/api/auth/register", self._payload(phone="07709990003", national_id=""), format="json")
        r2 = self.client.post("/api/auth/register", self._payload(phone="07709990004", national_id=""), format="json")
        self.assertEqual(r1.status_code, 201, r1.content)
        self.assertEqual(r2.status_code, 201, r2.content)

    def test_non_digit_national_id_still_rejected(self):
        r = self.client.post("/api/auth/register", self._payload(phone="07709990005", national_id="abc"), format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("national_id", r.data)

    def test_duplicate_non_blank_national_id_still_rejected(self):
        self.client.post("/api/auth/register", self._payload(phone="07709990006", national_id="555666"), format="json")
        r = self.client.post("/api/auth/register", self._payload(phone="07709990007", national_id="555666"), format="json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("national_id", r.data)
