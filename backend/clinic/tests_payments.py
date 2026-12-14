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


class InvoiceVisitLinkTests(StaffClientMixin, TestCase):
    def visit(self, patient=None, **kw):
        kw.setdefault("status", "completed")
        kw.setdefault("checked_in_at", timezone.now())
        return ClinicVisit.objects.create(patient=patient or self.patient, **kw)

    def test_create_invoice_for_visit(self):
        v = self.visit()
        r = self.client.post("/api/invoices", {"patient": self.patient.id, "visit": v.id}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertEqual(r.json()["visit"], v.id)
        self.assertEqual(r.json()["visit_summary"]["id"], v.id)
        self.assertEqual(Invoice.objects.get(id=r.json()["id"]).visit_id, v.id)

    def test_link_visit_patient_mismatch(self):
        other = make_patient(2)
        v = self.visit(patient=other)
        r = self.client.post("/api/invoices", {"patient": self.patient.id, "visit": v.id}, format="json")
        self.assertEqual(r.status_code, 400)
        inv = self.invoice()
        self.assertEqual(self.act(inv, action="link_visit", visit=v.id).status_code, 400)

    def test_standalone_invoice_still_works(self):
        r = self.client.post("/api/invoices", {"patient": self.patient.id}, format="json")
        self.assertEqual(r.status_code, 201, r.content)
        self.assertIsNone(r.json()["visit"])
        self.assertIsNone(r.json()["visit_summary"])

    def test_open_invoice_reuse_does_not_relink(self):
        open_inv = self.invoice()  # unpaid, no visit
        v = self.visit()
        r = self.client.post("/api/invoices", {"patient": self.patient.id, "visit": v.id}, format="json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["id"], open_inv.id)
        self.assertTrue(r.json()["visit_not_linked"])
        open_inv.refresh_from_db()
        self.assertIsNone(open_inv.visit_id)

    def test_link_visit_action(self):
        inv = self.invoice()
        v = self.visit()
        r = self.act(inv, action="link_visit", visit=v.id)
        self.assertEqual((r.status_code, r.json()["visit"]), (200, v.id))
        r = self.act(inv, self.doctor, action="link_visit", visit=None)
        self.assertIsNone(r.json()["visit"])
        from .models import AuditLogEntry
        self.assertEqual(AuditLogEntry.objects.filter(action="invoice_visit_linked").count(), 2)

    def test_link_visit_refused_on_cancelled_invoice(self):
        inv = self.invoice(payment_status=Invoice.CANCELLED)
        self.assertEqual(self.act(inv, action="link_visit", visit=self.visit().id).status_code, 400)

    def test_online_fee_shown_for_paid_booking_visit(self):
        from booking.models import BookingRequest
        req = BookingRequest.objects.create(
            idempotency_key="b1", full_name="x", age=30, phone="+9647700000001", governorate="بغداد", area="x",
            requested_date=date.today(), visit_type="online", payment_status="verified", fee_iqd=50000, patient=self.patient)
        v = self.visit(booking_request=req, visit_type="online")
        r = self.client.post("/api/invoices", {"patient": self.patient.id, "visit": v.id}, format="json")
        self.assertEqual(r.json()["online_fee_paid_iqd"], 50000)
        plain = self.client.post("/api/invoices", {"patient": make_patient(3).id}, format="json")
        self.assertEqual(plain.json()["online_fee_paid_iqd"], 0)


class VisitPaymentStateTests(StaffClientMixin, TestCase):
    def attended(self, patient, day=10):
        t = datetime(2026, 3, day, 11, 0, tzinfo=BAGHDAD)
        return ClinicVisit.objects.create(patient=patient, status="completed", visit_at=t, checked_in_at=t,
                                          scheduled_at=t.replace(tzinfo=dt_timezone.utc))

    def setUp(self):
        super().setUp()
        self.ps = [make_patient(i) for i in range(2, 7)]
        self.v_paid = self.attended(self.ps[0])
        self.v_partial = self.attended(self.ps[1])
        self.v_unpaid = self.attended(self.ps[2])
        self.v_none = self.attended(self.ps[3])
        self.v_mixed = self.attended(self.ps[4])
        self.invoice(patient=self.ps[0], visit=self.v_paid, payment_status=Invoice.PAID)
        self.invoice(patient=self.ps[1], visit=self.v_partial, payment_status=Invoice.PARTIAL)
        self.invoice(patient=self.ps[2], visit=self.v_unpaid, payment_status=Invoice.UNPAID)
        self.invoice(patient=self.ps[2], visit=self.v_unpaid, payment_status=Invoice.CANCELLED)  # ignored
        self.invoice(patient=self.ps[4], visit=self.v_mixed, payment_status=Invoice.PAID)
        self.invoice(patient=self.ps[4], visit=self.v_mixed, payment_status=Invoice.UNPAID)

    def test_visit_payment_states(self):
        from .visit_stats import payment_state_q
        def ids(kind):
            return set(ClinicVisit.objects.filter(payment_state_q(kind)).values_list("id", flat=True))
        self.assertEqual(ids("paid"), {self.v_paid.id})
        self.assertEqual(ids("partial"), {self.v_partial.id, self.v_mixed.id})
        self.assertEqual(ids("unpaid"), {self.v_unpaid.id})
        self.assertEqual(ids("none"), {self.v_none.id})

    def test_stats_paid_partial_unpaid(self):
        from .visit_stats import attendance_stats, window_for
        s = attendance_stats(window_for({"date_from": "2026-03-01", "date_to": "2026-03-31"}))
        self.assertEqual((s["paid_visits"], s["partially_paid_visits"], s["unpaid_visits"], s["visits_without_invoice"]),
                         (1, 2, 1, 1))

    def test_unpaid_visit_still_attended(self):
        from .visit_stats import attendance_stats, window_for
        s = attendance_stats(window_for({"date_from": "2026-03-01", "date_to": "2026-03-31"}))
        self.assertEqual(s["actual_visits"], 5)
        self.assertEqual(s["no_show_appointments"], 0)

    def test_visits_payment_filter_and_row_fields(self):
        r = self.client.get("/api/visits", {"date_from": "2026-03-01", "date_to": "2026-03-31", "payment": "partial"})
        self.assertEqual(r.status_code, 200, r.content)
        rows = r.json()["results"]
        self.assertEqual({x["id"] for x in rows}, {self.v_partial.id, self.v_mixed.id})
        self.assertTrue(all(x["payment_state"] == "partial" for x in rows))
        all_rows = {x["id"]: x for x in self.client.get("/api/visits", {"date_from": "2026-03-01", "date_to": "2026-03-31"}).json()["results"]}
        self.assertEqual(all_rows[self.v_none.id]["payment_state"], "none")
        self.assertIsNone(all_rows[self.v_none.id]["invoice_id"])
        self.assertEqual(all_rows[self.v_paid.id]["invoice_id"], self.v_paid.invoices.get().id)
        self.assertEqual(self.client.get("/api/visits", {"payment": "bogus"}).status_code, 400)


class RevenueCollectedTests(StaffClientMixin, TestCase):
    def report(self, **params):
        self.client.force_authenticate(self.doctor)
        r = self.client.get("/api/reports/revenue", params)
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def pay(self, inv, amount, key):
        self.client.force_authenticate(self.secretary)
        r = self.act(inv, action="record_payment", payment_method="نقدا", amount_paid=amount, idempotency_key=key)
        self.assertEqual(r.status_code, 200, r.content)

    def test_collected_vs_invoiced_periods(self):
        from .visit_time import baghdad_today
        last_month_day = baghdad_today().replace(day=1) - timedelta(days=5)
        inv = self.invoice(total=200000)
        Invoice.objects.filter(id=inv.id).update(created_at=datetime.combine(last_month_day, datetime.min.time(), tzinfo=BAGHDAD).replace(hour=12))
        self.pay(inv, 200000, "late")
        body = self.report()
        self.assertEqual(body["collected"]["today"], 200000)
        self.assertEqual(body["collected"]["this_month"], 200000)
        self.assertEqual(body["invoiced"]["this_month"], 0)  # billed last month, collected this month
        old = self.report(date_from=last_month_day.isoformat(), date_to=last_month_day.isoformat())
        self.assertEqual((old["invoiced_in_range"], old["collected_in_range"]), (200000, 0))
        self.assertIsNotNone(body["ledger_since"])

    def test_refund_nets_collected_revenue(self):
        inv = self.invoice(total=300000)
        self.pay(inv, 300000, "p1")
        self.client.force_authenticate(self.doctor)
        self.act(inv, action="refund", reason="خطأ")
        self.assertEqual(self.report()["collected"]["today"], 0)

    def test_partial_payments_sum(self):
        inv = self.invoice(total=300000)
        self.pay(inv, 100000, "a")
        self.pay(inv, 100000, "a")  # retried submit — counted once
        self.pay(inv, 50000, "b")
        self.assertEqual(self.report()["collected"]["today"], 150000)

    def test_legacy_totals_unchanged(self):
        inv = self.invoice(total=100000)
        self.pay(inv, 100000, "x")
        body = self.report()
        self.assertEqual(set(body["totals"]), {"today", "this_week", "this_month", "this_year"})
        self.assertEqual(body["totals"]["today"], 100000)

    def test_ledger_since_null_without_transactions(self):
        self.assertIsNone(self.report()["ledger_since"])


class VisitListPatientFilterTests(StaffClientMixin, TestCase):
    def test_patient_filter_spans_all_dates(self):
        other = make_patient(2)
        old = ClinicVisit.objects.create(patient=self.patient, status="completed", checked_in_at=timezone.now() - timedelta(days=200),
                                         scheduled_at=timezone.now() - timedelta(days=200))
        new = ClinicVisit.objects.create(patient=self.patient, status="checked_in", checked_in_at=timezone.now())
        ClinicVisit.objects.create(patient=other, status="checked_in", checked_in_at=timezone.now())
        rows = self.client.get("/api/visits", {"patient": self.patient.id}).json()["results"]
        self.assertEqual({r["id"] for r in rows}, {old.id, new.id})
