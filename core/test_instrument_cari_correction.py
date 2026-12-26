from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from core.instrument_models import InstrumentCariCorrection, InstrumentMovement, NegotiableInstrument
from core.models import Musteri
from suppliers.models import Supplier
from core.party_balances import customer_balances, supplier_balances


class InstrumentCariCorrectionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser("qa-correction", "qa@example.invalid", "test-pass")
        cls.staff = get_user_model().objects.create_user("qa-correction-staff")
        cls.customer = Musteri.objects.create(ad="QA müşteri", currency="EUR")
        cls.supplier = Supplier.objects.create(ad="QA tedarikçi", currency="EUR")
        cls.supplier2 = Supplier.objects.create(ad="QA ikinci tedarikçi", currency="EUR")
        cls.today = timezone.localdate()
        cls.received = cls.today - timedelta(days=7)
        cls.endorsed = cls.today - timedelta(days=5)
        cls.reversal = cls.today - timedelta(days=1)

    def setUp(self):
        self.client.force_login(self.manager)
        self.client.defaults["HTTP_REFERER"] = "https://testserver" + reverse("instrument_list")
        self.client.post(reverse("instrument_password_gate"), {"password":"test-pass"}, secure=True)

    def make_record(self, **overrides):
        defaults = dict(kind="CK_CUST", direction="IN", customer=self.customer, credited_to_customer=True,
                        issuer_name=self.customer.ad, document_number="QA-1234", amount=Decimal("50.00"),
                        currency="EUR", status="ENDORSED", transaction_date=self.received,
                        given_date=self.endorsed, supplier=self.supplier, given_to=self.supplier.ad,
                        due_date=self.today, created_by=self.manager)
        defaults.update(overrides)
        return NegotiableInstrument.objects.create(**defaults)

    def status_payload(self, record, **overrides):
        data = dict(kind=record.kind, direction=record.direction, customer=record.customer_id or "",
                    issuer_name=record.issuer_name, document_number=record.document_number,
                    amount=str(record.amount), currency=record.currency, status=record.status,
                    transaction_date=record.transaction_date.isoformat() if record.transaction_date else "",
                    due_date=record.due_date.isoformat(), given_date=record.given_date.isoformat() if record.given_date else "",
                    supplier=record.supplier_id or "", given_to=record.given_to)
        data.update(overrides)
        return data

    def correction_data(self, record, **overrides):
        data = dict(action="BOUNCED", correction_date=self.reversal.isoformat(), reason="QA correction",
                    expected_version=record.updated_at.isoformat(), confirm="on")
        data.update(overrides)
        return data

    def post_correction(self, record, **overrides):
        return self.client.post(reverse("instrument_cari_correction", args=[record.pk]),
                                self.correction_data(record, **overrides), secure=True)

    def customer_account(self, **filters):
        response = self.client.get(reverse("customer_account", args=[self.customer.pk]), filters, secure=True)
        self.assertEqual(response.status_code, 200)
        return response

    def supplier_account(self, supplier=None, **filters):
        response = self.client.get(reverse("supplier_account", args=[(supplier or self.supplier).pk]), filters, secure=True)
        self.assertEqual(response.status_code, 200)
        return response

    def balance(self, fn, party):
        return sum((r["amount"] for r in fn([party.pk]).get(party.pk, [])), Decimal(0))

    def check_pair(self, response, *, first, second, supplier=False):
        rows = list(response.context["rows"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["date"], first)
        self.assertEqual(rows[1]["date"], second)
        self.assertEqual(rows[0]["ledger_balance"], Decimal("50.00") if supplier else Decimal("-50.00"))
        self.assertEqual(rows[1]["ledger_balance"], 0)
        self.assertEqual(rows[0]["ledger_debit" if supplier else "ledger_credit"], Decimal("50"))
        self.assertEqual(rows[1]["ledger_credit" if supplier else "ledger_debit"], Decimal("50"))

    def test_bounce_keeps_original_and_dated_reversal_for_both_parties(self):
        record = self.make_record()
        self.assertEqual(self.balance(customer_balances, self.customer), -50)
        self.assertEqual(self.balance(supplier_balances, self.supplier), -50)
        url = reverse("instrument_cari_correction", args=[record.pk])
        page = self.client.get(url, secure=True)
        self.assertContains(page, "Cari Düzeltmesi")
        self.assertContains(page, self.customer.ad)
        self.assertContains(page, self.supplier.ad)
        self.assertContains(page, "Tedarikçiden iade")
        self.assertEqual(self.post_correction(record).status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.status, "BOUNCED")
        self.assertEqual(InstrumentCariCorrection.objects.count(), 2)
        self.assertEqual(InstrumentMovement.objects.filter(action="CARI_CORRECTION").count(), 1)
        self.assertEqual(self.balance(customer_balances, self.customer), 0)
        self.assertEqual(self.balance(supplier_balances, self.supplier), 0)
        self.check_pair(self.customer_account(), first=self.received, second=self.reversal)
        self.check_pair(self.supplier_account(), first=self.endorsed, second=self.reversal, supplier=True)
        old = self.customer_account(end=self.endorsed.isoformat())
        self.assertEqual(list(old.context["rows"])[-1]["ledger_balance"], -50)
        details = self.client.get(reverse("instrument_detail", args=[record.pk]), secure=True)
        self.assertContains(details, "Cari Düzeltmeleri")
        self.assertContains(details, "QA correction")
        self.post_correction(record)
        self.assertEqual(InstrumentCariCorrection.objects.count(), 2)

    def test_supplier_return_preserves_customer_credit_and_can_reendorse(self):
        record = self.make_record()
        self.assertEqual(self.post_correction(record, action="SUPPLIER_RETURN").status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.status, "PORTFOLIO")
        self.assertIsNone(record.supplier_id)
        self.assertEqual(self.balance(customer_balances, self.customer), -50)
        self.assertEqual(self.balance(supplier_balances, self.supplier), 0)
        self.assertEqual(InstrumentCariCorrection.objects.get().supplier_id, self.supplier.pk)
        self.check_pair(self.supplier_account(), first=self.endorsed, second=self.reversal, supplier=True)
        earlier = self.status_payload(record, status="ENDORSED", supplier=self.supplier2.pk,
                                      given_to=self.supplier2.ad, given_date=self.endorsed.isoformat())
        self.client.post(reverse("instrument_inline_status_update", args=[record.pk]), earlier, secure=True)
        record.refresh_from_db()
        self.assertEqual(record.status, "PORTFOLIO")
        self.assertIsNone(record.supplier_id)
        self.assertEqual(self.post_correction(record, action="RETURNED", correction_date=self.endorsed.isoformat()).status_code, 200)
        record.refresh_from_db()
        self.assertEqual(record.status, "PORTFOLIO")
        data = self.status_payload(record, status="ENDORSED", supplier=self.supplier2.pk,
                                   given_to=self.supplier2.ad, given_date=self.today.isoformat())
        self.client.post(reverse("instrument_inline_status_update", args=[record.pk]), data, secure=True)
        record.refresh_from_db()
        self.assertEqual(record.status, "ENDORSED")
        self.assertEqual(record.supplier_id, self.supplier2.pk)
        self.assertEqual(self.balance(customer_balances, self.customer), -50)
        self.assertEqual(self.balance(supplier_balances, self.supplier), 0)
        self.assertEqual(self.balance(supplier_balances, self.supplier2), -50)
        self.assertEqual(InstrumentCariCorrection.objects.count(), 1)
        self.assertTrue(record.movements.filter(action="CARI_SUPPLIER_CREDIT").exists())
        # Cancel now: only the new supplier leg and original customer leg are reversed.
        self.assertEqual(self.post_correction(record, action="CANCELLED", correction_date=self.today.isoformat()).status_code, 302)
        self.assertEqual(InstrumentCariCorrection.objects.count(), 3)
        self.assertEqual(self.balance(customer_balances, self.customer), 0)
        self.assertEqual(self.balance(supplier_balances, self.supplier2), 0)

    def test_ordinary_edit_redirects_without_changing_status_or_balance(self):
        record = self.make_record()
        for route in ("instrument_inline_status_update", "instrument_edit"):
            r = self.client.post(reverse(route, args=[record.pk]), self.status_payload(record, status="RETURNED"), secure=True)
            self.assertIn("cari-duzeltme", r.url)
            record.refresh_from_db()
            self.assertEqual(record.status, "ENDORSED")
            self.assertEqual(InstrumentCariCorrection.objects.count(), 0)
        self.assertEqual(self.balance(customer_balances, self.customer), -50)
        self.assertEqual(self.balance(supplier_balances, self.supplier), -50)

    def test_validation_staff_and_stale_post(self):
        record = self.make_record()
        for extra in (
            {"correction_date": (self.received-timedelta(days=1)).isoformat()},
            {"correction_date": (self.today+timedelta(days=1)).isoformat()},
            {"reason": " "}, {"confirm": ""}, {"expected_version":"stale"},
        ):
            self.assertEqual(self.post_correction(record, **extra).status_code, 200)
            record.refresh_from_db()
            self.assertEqual(record.status, "ENDORSED")
            self.assertFalse(InstrumentCariCorrection.objects.exists())
        staff = Client()
        staff.force_login(self.staff)
        response = staff.post(reverse("instrument_cari_correction", args=[record.pk]),
                              self.correction_data(record), secure=True)
        self.assertIn(response.status_code, (302, 403))
        self.assertFalse(InstrumentCariCorrection.objects.exists())

    def test_uncredited_legacy_is_never_imported(self):
        record = self.make_record(credited_to_customer=False, supplier=None, given_date=None,
                                  given_to="", status="PORTFOLIO")
        self.assertEqual(self.post_correction(record, action="RETURNED").status_code, 302)
        record.refresh_from_db()
        self.assertFalse(record.credited_to_customer)
        self.assertEqual(record.status, "RETURNED")
        self.assertEqual(InstrumentCariCorrection.objects.count(), 0)
        self.assertEqual(self.balance(customer_balances, self.customer), 0)

    def test_own_paid_reversal_uses_actual_prior_supplier_effect(self):
        record = self.make_record(kind="CK_OWN", direction="OUT", customer=None, credited_to_customer=False,
                                  status="PAID", transaction_date=self.received, given_date=None,
                                  paid_date=self.endorsed, issuer_name="QA own")
        self.assertEqual(self.balance(supplier_balances, self.supplier), -50)
        self.assertEqual(self.post_correction(record, action="CANCELLED").status_code, 302)
        record.refresh_from_db()
        self.assertEqual(record.paid_date, self.endorsed)
        self.assertEqual(record.status, "CANCELLED")
        self.check_pair(self.supplier_account(), first=self.endorsed, second=self.reversal, supplier=True)
        self.assertEqual(self.balance(supplier_balances, self.supplier), 0)
        response = self.client.post(reverse("instrument_edit", args=[record.pk]),
                                    self.status_payload(record, status="PAID"), secure=True)
        record.refresh_from_db()
        self.assertEqual(record.status, "CANCELLED")

    def test_audit_group_and_private_backup_snapshot(self):
        from core.business_history_models import BusinessChange
        from core.instrument_backup_views import _rows
        from core.audit_middleware import _safe_payload
        from django.test import RequestFactory
        record = self.make_record()
        self.post_correction(record)
        changes = list(BusinessChange.objects.filter(category="Çek / senet cari düzeltmesi"))
        self.assertEqual(len(changes), 2)
        self.assertEqual(len({row.operation_id for row in changes}), 1)
        self.assertIsNotNone(changes[0].operation_id)
        for row in changes:
            values = str(row.fields)
            self.assertIn("Cari düzeltme tutarı", values)
            self.assertNotIn("QA correction", values)
        request = RequestFactory().post(reverse("instrument_cari_correction", args=[record.pk]), self.correction_data(record))
        self.assertNotIn("reason", _safe_payload(request))
        self.assertIn("action", _safe_payload(request))
        record.refresh_from_db()
        [row] = list(_rows([record]))
        self.assertEqual(len(row["cari_duzeltmeleri"]), 2)
        self.assertTrue(all(item["tarih"] == self.reversal.isoformat() for item in row["cari_duzeltmeleri"]))
