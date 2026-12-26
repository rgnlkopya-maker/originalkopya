from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.cash_views import cash_day
from core.models import CashEntry, Musteri
from core.party_balances import customer_balances
from product_cards.invoice_models import CustomerInvoiceDebit, InvoiceDraft
from suppliers.models import Supplier


class CashCustomerTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("cash-customer", password="synthetic-password")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.day = timezone.localdate()
        self.url = self.drawer("RETAIL")
        self.customer = Musteri.objects.create(ad="QA EUR customer", currency="EUR")
        self.wrong = Musteri.objects.create(ad="QA USD customer", currency="USD")
        self.inactive = Musteri.objects.create(ad="QA inactive customer", currency="EUR", aktif=False)
        self.blank = Musteri.objects.create(ad="QA blank currency customer")
        self.supplier = Supplier.objects.create(ad="QA EUR supplier", currency="EUR")
        invoice = InvoiceDraft.objects.create(customer=self.customer, currency="EUR", invoice_date=self.day,
                                              created_by=self.user, status="FINAL")
        CustomerInvoiceDebit.objects.create(draft=invoice, customer=self.customer, invoice_date=self.day, ft_number=123,
                                            currency="EUR", amount=100, posted_by=self.user, posted_at=timezone.now())
        self.client.get(self.url, secure=True)
        self.client.post(reverse("salary_password_gate"), {"password": "synthetic-password"}, secure=True)
        self.client.defaults["HTTP_REFERER"] = "https://testserver" + self.url

    def drawer(self, book, code="EUR"):
        return reverse("cash_page") + f"?defter={book}&kasa={code}&gun={self.day.isoformat()}"

    def post(self, url, data):
        return self.client.post(url, data, secure=True)

    def get(self, url):
        return self.client.get(url, secure=True)

    def data(self, **overrides):
        return {**dict(cashbook="RETAIL", currency="EUR", date=self.day.isoformat(), direction="IN",
                       amount="25.50", description="QA collection", submission_key=str(uuid4()),
                       customer=self.customer.pk), **overrides}

    def balance(self, book):
        return next(t["closing"] for t in cash_day(self.day, cashbook=book)[1] if t["code"] == "EUR")

    def cari(self):
        return customer_balances([self.customer.pk])[self.customer.pk][0]["amount"]

    def test_customer_ui_and_receipt_exactly_once(self):
        page = self.get(self.url)
        self.assertContains(page, "Müşteri (isteğe bağlı)")
        self.assertContains(page, 'data-cash-party="customer"')
        self.assertContains(page, "QA EUR customer")
        for name in ("QA USD customer", "QA inactive customer", "QA blank currency customer"):
            self.assertNotContains(page, name)
        data = self.data()
        for _ in range(2):
            self.assertEqual(self.post(self.url, data).status_code, 302)
        self.assertEqual(CashEntry.objects.count(), 1)
        entry = CashEntry.objects.get()
        self.assertEqual((entry.customer_id, entry.supplier_id, entry.direction, entry.cashbook, entry.amount),
                         (self.customer.pk, None, "IN", "RETAIL", Decimal("25.50")))
        self.assertEqual(self.cari(), Decimal("74.50"))
        self.assertEqual(self.balance("RETAIL"), Decimal("25.50"))
        self.assertEqual(self.balance("WHOLESALE"), 0)
        self.assertEqual(self.balance("BANK"), 0)
        self.assertContains(self.get(self.url), "Müşteri: QA EUR customer")
        undo = dict(action="undo", cashbook="RETAIL", currency="EUR", entry_id=entry.pk, reason="QA undo")
        for _ in range(2):
            self.assertEqual(self.post(self.url, undo).status_code, 302)
        self.assertEqual(self.cari(), 100)
        self.assertEqual(self.balance("RETAIL"), 0)
        self.assertEqual(CashEntry.objects.count(), 1)
        self.assertEqual(self.post(self.url, data).status_code, 400)

    def test_invalid_direction_currency_scope_and_optional_customer(self):
        for overrides in (
            {"customer": self.wrong.pk}, {"customer": self.inactive.pk}, {"customer": self.blank.pk},
            {"direction": "OUT"}, {"supplier": self.supplier.pk}, {"currency":"USD"},
        ):
            self.assertEqual(self.post(self.url, self.data(**overrides)).status_code, 400)
        self.assertFalse(CashEntry.objects.exists())
        self.assertEqual(self.post(self.url, self.data(customer="")).status_code, 302)
        self.assertIsNone(CashEntry.objects.get().customer_id)
        self.assertEqual(self.cari(), 100)
        self.assertEqual(self.balance("RETAIL"), Decimal("25.50"))

    def test_bank_link_initiates_bank_receipt_and_uses_bank_method(self):
        statement = self.get(reverse("bank_statement") + "?kasa=EUR")
        self.assertContains(statement, "Banka Tahsilatı Ekle")
        self.assertContains(statement, "kasa=EUR&amp;hareket=1&amp;yon=IN")
        bank = self.drawer("BANK")
        page = self.get(bank + "&hareket=1&yon=IN")
        self.assertEqual(page.context["entry_form"]["direction"].value(), "IN")
        self.assertTrue(page.context["open_entry"])
        self.assertEqual(self.post(bank, self.data(cashbook="BANK")).status_code, 302)
        self.assertEqual(self.balance("BANK"), Decimal("25.50"))
        self.assertEqual(self.cari(), Decimal("74.50"))
        self.assertContains(self.get(reverse("bank_statement")), "QA collection")
        self.assertContains(self.get(reverse("customer_account", kwargs={"customer_id": self.customer.pk})), "Banka tahsilatı")
