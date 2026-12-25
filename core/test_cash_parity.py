from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.cash_views import cash_day
from core.models import CashEntry, Musteri
from core.party_balances import customer_balances, supplier_balances
from suppliers.models import Supplier, PurchaseInvoice


class CashParityTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("cash-parity", password="synthetic-password")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.day = timezone.localdate()
        self.base = reverse("cash_page")
        self.url = self.drawer("RETAIL", "EUR")
        self.client.get(self.url, secure=True)
        self.client.post(reverse("salary_password_gate"), {"password": "synthetic-password"}, secure=True)
        self.client.defaults["HTTP_REFERER"] = "https://testserver" + self.url
        self.supplier = Supplier.objects.create(ad="QA EUR supplier", currency="EUR")
        self.wrong = Supplier.objects.create(ad="QA USD supplier", currency="USD")
        self.inactive = Supplier.objects.create(ad="QA disabled supplier", currency="EUR", aktif=False)
        PurchaseInvoice.objects.create(supplier=self.supplier, number="QA-CASH-PARITY", invoice_date=self.day,
            currency="EUR", subtotal=100, vat=0, created_by=self.user, cari_posted=True)

    def drawer(self, book, code, day=None):
        return f"{self.base}?defter={book}&kasa={code}&gun={(day or self.day).isoformat()}"

    def form(self, **extra):
        return dict(cashbook="RETAIL", currency="EUR", date=self.day.isoformat(), direction="OUT",
                    amount="25.50", description="QA supplier payment", submission_key=str(uuid4()), **extra)

    def post(self, url, data):
        return self.client.post(url, data, secure=True)

    def get(self, url):
        return self.client.get(url, secure=True)

    def balance(self, book, code="EUR", day=None):
        return next(t["closing"] for t in cash_day(day or self.day, cashbook=book)[1] if t["code"] == code)

    def supplier_balance(self):
        return supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"]

    def undo_data(self, entry, **overrides):
        return {**dict(action="undo", cashbook=entry.cashbook, currency=entry.currency,
                       entry_id=entry.pk, reason="QA correction"), **overrides}

    def test_supplier_payment_from_selected_drawer_and_duplicate_guard(self):
        page = self.get(self.url)
        self.assertContains(page, "Tedarikçi (isteğe bağlı)")
        self.assertContains(page, "QA EUR supplier")
        self.assertNotContains(page, "QA USD supplier")
        self.assertNotContains(page, "QA disabled supplier")
        data = self.form(supplier=self.supplier.pk)
        for _ in range(2):
            self.assertEqual(self.post(self.url, data).status_code, 302)
        self.assertEqual(CashEntry.objects.count(), 1)
        entry = CashEntry.objects.get()
        self.assertEqual((entry.supplier_id, entry.cashbook, entry.currency, entry.direction), (self.supplier.pk, "RETAIL", "EUR", "OUT"))
        self.assertEqual(self.balance("RETAIL"), Decimal("-25.50"))
        self.assertEqual(self.balance("WHOLESALE"), 0)
        self.assertEqual(self.supplier_balance(), Decimal("74.50"))
        self.assertContains(self.get(self.url), "Tedarikçi: QA EUR supplier")
        for _ in range(2):
            self.assertEqual(self.post(self.url, self.undo_data(entry)).status_code, 302)
        entry.refresh_from_db()
        self.assertEqual(entry.voided_by, self.user)
        self.assertEqual(entry.void_reason, "QA correction")
        self.assertEqual(self.balance("RETAIL"), 0)
        self.assertEqual(self.supplier_balance(), 100)
        self.assertEqual(CashEntry.objects.count(), 1)
        response = self.get(self.url)
        self.assertContains(response, "Geri alındı")
        self.assertContains(response, "QA correction")
        self.assertNotContains(response, "İşlemi Geri Al")
        self.assertEqual(self.post(self.url, data).status_code, 400)

    def test_reject_invalid_supplier_and_wrong_direction(self):
        for data in (self.form(supplier=self.wrong.pk), self.form(supplier=self.inactive.pk),
                     {**self.form(supplier=self.supplier.pk), "direction":"IN"}):
            self.assertEqual(self.post(self.url, data).status_code, 400)
        self.assertFalse(CashEntry.objects.exists())

    def test_manual_undo_scoped_and_preserves_history_and_audit(self):
        data = self.form()
        self.assertEqual(self.post(self.url, data).status_code, 302)
        entry = CashEntry.objects.get()
        self.assertContains(self.get(self.url), "İşlemi Geri Al")
        for url, values in [(self.url, self.undo_data(entry, reason=" ")),
                            (self.drawer("WHOLESALE", "EUR"), self.undo_data(entry, cashbook="WHOLESALE")),
                            (self.drawer("RETAIL", "USD"), self.undo_data(entry, currency="USD")),
                            (self.drawer("RETAIL", "EUR", self.day-timedelta(days=1)), self.undo_data(entry))]:
            self.post(url, values)
            entry.refresh_from_db()
            self.assertIsNone(entry.voided_at)
        self.post(self.url, self.undo_data(entry))
        self.assertEqual(self.balance("RETAIL"), 0)
        self.assertEqual(self.balance("RETAIL", day=self.day+timedelta(days=1)), 0)
        self.assertEqual(CashEntry.objects.count(), 1)
        from core.business_history_models import BusinessChange
        self.assertTrue(BusinessChange.objects.filter(category="Kasa hareketi", action="edited").exists())

    def test_customer_receipt_and_bank_payment_reverse_from_cash(self):
        customer = Musteri.objects.create(ad="QA cash customer", currency="EUR")
        entry = CashEntry.objects.create(cashbook="RETAIL", currency="EUR", direction="IN", amount=20,
            date=self.day, description="QA receipt", recorded_by=self.user, customer=customer, submission_key=uuid4())
        self.assertEqual(customer_balances([customer.pk])[customer.pk][0]["amount"], -20)
        self.post(self.url, self.undo_data(entry))
        self.assertEqual(customer_balances([customer.pk])[customer.pk][0]["amount"], 0)
        bank = self.drawer("BANK","EUR")
        self.assertEqual(self.post(bank, {**self.form(supplier=self.supplier.pk), "cashbook":"BANK"}).status_code, 302)
        self.assertEqual(self.balance("BANK"), Decimal("-25.50"))
        stmt = self.get(reverse("bank_statement"))
        self.assertContains(stmt, "Günlük hareketi aç")
        payment = CashEntry.objects.get(supplier=self.supplier)
        self.post(bank, self.undo_data(payment))
        self.assertEqual(self.balance("BANK"), 0)
        self.assertEqual(self.supplier_balance(), 100)
        self.assertContains(self.get(reverse("bank_statement")), "QA correction")
