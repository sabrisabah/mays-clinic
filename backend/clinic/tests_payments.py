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
