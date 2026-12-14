"""Invoice ↔ visit link and the payment ledger (phase 4 of the attendance design)."""
from datetime import date, datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.db import IntegrityError, transaction
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from .models import ClinicVisit, Invoice, Patient, Service, User

BAGHDAD = ZoneInfo("Asia/Baghdad")


def make_patient(n):
    u = User.objects.create_user(f"pp{n}@t.local", "x", full_name=f"Pat {n}", role="patient", phone=f"0781000000{n}")
    return Patient.objects.create(user=u, file_number=f"PP-{n}")


class LedgerModelTests(TestCase):
    def setUp(self):
        self.patient = make_patient(1)
        self.invoice = Invoice.objects.create(invoice_number=1, patient=self.patient)

    def test_idempotency_key_unique(self):
        from .models import PaymentTransaction
        PaymentTransaction.objects.create(invoice=self.invoice, amount=10, transaction_type="payment",
                                          payment_method="نقدا", idempotency_key="k1")
        with self.assertRaises(IntegrityError), transaction.atomic():
            PaymentTransaction.objects.create(invoice=self.invoice, amount=10, transaction_type="payment",
                                              payment_method="نقدا", idempotency_key="k1")

    def test_invoice_visit_nullable(self):
        self.assertIsNone(self.invoice.visit)
        v = ClinicVisit.objects.create(patient=self.patient, status="completed", checked_in_at=timezone.now())
        self.invoice.visit = v
        self.invoice.save()
        self.assertEqual(list(v.invoices.all()), [self.invoice])


class StaffClientMixin:
    def setUp(self):
        self.doctor = User.objects.create_user("doc@t.local", "x", full_name="Doc", role="doctor")
        self.secretary = User.objects.create_user("sec@t.local", "x", full_name="Sec", role="secretary")
        self.patient = make_patient(1)
        self.client = APIClient()
        self.client.force_authenticate(self.secretary)

    def invoice(self, total=300000, patient=None, **kw):
        from .models import InvoiceItem
        inv = Invoice.objects.create(invoice_number=Invoice.objects.count() + 100, patient=patient or self.patient, **kw)
        InvoiceItem.objects.create(invoice=inv, item_name="جلسة", unit_price=total, quantity=1)
        return inv

    def act(self, inv, user=None, **body):
        if user:
            self.client.force_authenticate(user)
        return self.client.post(f"/api/invoices/{inv.id}/action", body, format="json")


class LedgerWriteTests(StaffClientMixin, TestCase):
    def test_payment_creates_transaction(self):
        from .models import PaymentTransaction
        inv = self.invoice()
        r = self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=100000, idempotency_key="a1")
        self.assertEqual(r.status_code, 200, r.content)
        t = PaymentTransaction.objects.get(invoice=inv)
        self.assertEqual((t.amount, t.transaction_type, t.payment_method, t.recorded_by), (100000, "payment", "نقدا", self.secretary))
        inv.refresh_from_db()
        self.assertEqual((inv.amount_paid, inv.payment_status), (100000, Invoice.PARTIAL))

    def test_same_idempotency_key_counts_once(self):
        from .models import PaymentTransaction
        inv = self.invoice()
        for _ in range(2):
            r = self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=100000, idempotency_key="dbl")
            self.assertEqual(r.status_code, 200, r.content)
        inv.refresh_from_db()
        self.assertEqual(inv.amount_paid, 100000)
        self.assertEqual(PaymentTransaction.objects.filter(invoice=inv).count(), 1)

    def test_payments_without_key_each_recorded(self):
        from .models import PaymentTransaction
        inv = self.invoice()
        self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=100000)
        self.act(inv, action="record_payment", payment_method="Qi Card", amount_paid=200000)
        inv.refresh_from_db()
        self.assertEqual((inv.amount_paid, inv.payment_status), (300000, Invoice.PAID))
        self.assertEqual(PaymentTransaction.objects.filter(invoice=inv).count(), 2)

    def test_refund_records_refund_transaction(self):
        from .models import PaymentTransaction
        inv = self.invoice()
        self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=300000, idempotency_key="p")
        r = self.act(inv, self.doctor, action="refund", reason="خطأ بالخدمة")
        self.assertEqual(r.status_code, 200, r.content)
        refund = PaymentTransaction.objects.get(invoice=inv, transaction_type="refund")
        self.assertEqual((refund.amount, refund.recorded_by), (300000, self.doctor))
        inv.refresh_from_db()
        self.assertEqual((inv.payment_status, inv.amount_paid), (Invoice.REFUNDED, 300000))  # compat value unchanged

    def test_refund_still_doctor_only(self):
        inv = self.invoice()
        self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=300000)
        self.assertEqual(self.act(inv, action="refund", reason="x").status_code, 403)

    def test_cancel_creates_no_transaction(self):
        from .models import PaymentTransaction
        inv = self.invoice()
        self.act(inv, self.doctor, action="cancel", reason="مكررة")
        self.assertFalse(PaymentTransaction.objects.exists())
