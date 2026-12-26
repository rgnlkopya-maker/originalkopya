from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.instrument_models import NegotiableInstrument
from core.models import CashEntry, CashOpeningBalance, Musteri
from core.party_balances import customer_balances, supplier_balances
from product_cards.invoice_models import CustomerInvoiceDebit, InvoiceDraft
from suppliers.models import PurchaseInvoice, Supplier


@override_settings(SECURE_SSL_REDIRECT=False)
class FinancialPositionTests(TestCase):
    def setUp(self):
        self.day = timezone.localdate()
        self.user = get_user_model().objects.create_user("finance-position-qa", password="qa-password")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.url = reverse("financial_position")
        self.gate = reverse("salary_password_gate")
        self.client.force_login(self.user)

    def unlock(self):
        self.assertRedirects(self.client.get(self.url), self.gate, fetch_redirect_response=False)
        self.assertContains(self.client.get(self.gate), "Kasa Şifre Doğrulama")
        self.assertRedirects(self.client.post(self.gate, {"password":"qa-password"}), self.url, fetch_redirect_response=False)
        self.client.defaults["HTTP_REFERER"] = "http://testserver" + self.url

    def customer_debit(self, party, amount, *, active=True, day=None):
        invoice = InvoiceDraft.objects.create(customer=party, invoice_date=day or self.day,
                                             currency=party.currency, created_by=self.user, status="FINAL")
        return CustomerInvoiceDebit.objects.create(draft=invoice, customer=party, invoice_date=invoice.invoice_date,
            ft_number=invoice.pk, currency=party.currency, amount=amount, active=active,
            posted_by=self.user, posted_at=timezone.now())

    def supplier_bill(self, supplier, net, vat, *, posted=True, num):
        return PurchaseInvoice.objects.create(supplier=supplier, number=num, invoice_date=self.day,
            currency=supplier.currency, subtotal=net, vat=vat, created_by=self.user, cari_posted=posted)

    def cash(self, amount, *, book="RETAIL", direction="IN", currency="EUR", day=None, **kwargs):
        return CashEntry.objects.create(cashbook=book, direction=direction, currency=currency, amount=amount,
            description="QA", date=day or self.day, recorded_by=self.user, submission_key=uuid4(), **kwargs)

    def instrument(self, amount, *, kind="CK_CUST", direction="IN", status="PORTFOLIO", currency="EUR", **kwargs):
        return NegotiableInstrument.objects.create(kind=kind,direction=direction,status=status,currency=currency,
            issuer_name="QA", amount=amount, transaction_date=self.day, due_date=self.day,
            document_number=str(uuid4()), created_by=self.user, **kwargs)

    def test_posted_balances_and_portfolio_without_cross_currency_or_double_count(self):
        c_eur = Musteri.objects.create(ad="QA EUR customer", currency="EUR")
        c_usd = Musteri.objects.create(ad="QA USD customer", currency="USD", aktif=False)
        c_credit = Musteri.objects.create(ad="QA credit customer", currency="EUR")
        self.customer_debit(c_eur, Decimal("800"))
        self.customer_debit(c_usd, Decimal("700"))
        self.customer_debit(c_eur, Decimal("999"), active=False, day=self.day-timedelta(days=1))
        self.cash(100, customer=c_eur)
        self.cash(30, customer=c_credit)
        self.instrument(200, customer=c_eur, credited_to_customer=True)
        self.instrument(50, customer=c_eur, credited_to_customer=False)  # historical custody only
        self.instrument(75, status="BANK", currency="USD")
        vendor = Supplier.objects.create(ad="QA supplier", currency="EUR", aktif=False)
        vendor2 = Supplier.objects.create(ad="QA overpaid supplier", currency="EUR")
        self.supplier_bill(vendor, 400, 40, num="F1")
        self.supplier_bill(vendor, 999, 0, posted=False, num="DRAFT")
        self.cash(100, book="WHOLESALE", direction="OUT", supplier=vendor)
        self.cash(15, book="WHOLESALE", direction="OUT", supplier=vendor2)
        self.instrument(50, kind="CK_OWN", direction="OUT", status="ISSUED")
        self.instrument(60, kind="NT_OWN", direction="OUT", status="ENDORSED", supplier=vendor, given_date=self.day)
        self.instrument(20, kind="CK_OWN", direction="OUT", status="PAID", currency="EUR", paid_date=self.day)

        counts = (CashEntry.objects.count(), NegotiableInstrument.objects.count(),
                  CustomerInvoiceDebit.objects.count(), PurchaseInvoice.objects.count())
        self.unlock()
        r = self.client.get(self.url)
        self.assertContains(r, "Finans Durumu")
        self.assertContains(r, "Evrak durumları cari bakiyelerden ayrı gösterilir")
        self.assertContains(r, reverse("customer_list") + "?durum=tumu")
        self.assertContains(r, reverse("supplier_list") + "?durum=tumu")
        self.assertContains(r, "direction=OUT&amp;status=ISSUED&amp;status=ENDORSED")
        c = r.context
        self.assertEqual(c["receivables"], [{"label":"USD","amount":Decimal(700)},{"label":"EUR","amount":Decimal(500)}])
        self.assertEqual(c["customer_credit"], [{"label":"EUR","amount":Decimal(30)}])
        self.assertEqual(c["payables"], [{"label":"EUR","amount":Decimal(280)}])
        self.assertEqual(c["supplier_credit"], [{"label":"EUR","amount":Decimal(15)}])
        self.assertEqual(c["portfolio"], {"count":2,"amounts":[{"label":"EUR","amount":Decimal(250)}]})
        self.assertEqual(c["at_bank"], {"count":1,"amounts":[{"label":"USD","amount":Decimal(75)}]})
        self.assertEqual(c["outgoing"], {"count":2,"amounts":[{"label":"EUR","amount":Decimal(110)}]})
        self.assertEqual(customer_balances([c_eur.pk])[c_eur.pk][0]["amount"],Decimal(500))
        self.assertEqual(supplier_balances([vendor.pk])[vendor.pk][0]["amount"],Decimal(280))
        self.assertEqual(counts, (CashEntry.objects.count(), NegotiableInstrument.objects.count(),
                                  CustomerInvoiceDebit.objects.count(), PurchaseInvoice.objects.count()))

    def test_cash_and_bank_known_vs_unknown_opening(self):
        anchor = self.day - timedelta(days=2)
        CashOpeningBalance.objects.create(cashbook="RETAIL",currency="EUR",date=anchor,amount=100,recorded_by=self.user)
        self.cash(25, day=anchor)
        self.cash(10, direction="OUT")
        self.cash(7, voided_at=timezone.now(), void_reason="QA undo")
        self.cash(999, day=self.day+timedelta(days=1))
        self.cash(30, book="BANK", currency="USD")
        self.cash(40, book="WHOLESALE", currency="GBP")
        self.cash(500, book="TOTAL", currency="EUR")  # hidden aggregate drawer
        CashOpeningBalance.objects.create(cashbook="WHOLESALE", currency="USD",
                                          date=self.day+timedelta(days=1), amount=10, recorded_by=self.user)
        self.unlock()
        r=self.client.get(self.url)
        self.assertContains(r, "Hareket neti · açılış kaydı yok")
        self.assertContains(r, "Açılış bilinmiyor")
        self.assertContains(r, "gerçek banka hesabı bakiyesi değildir")
        books = {b["code"]:b for b in r.context["cash"]+r.context["bank_cards"]}
        self.assertEqual(set(books),{"RETAIL","WHOLESALE","BANK"})
        def row(book,code):
            return next(t for t in books[book]["balances"] if t["code"]==code)
        self.assertEqual(row("RETAIL","EUR")["amount"],Decimal(115))
        self.assertTrue(row("RETAIL","EUR")["is_balance"])
        self.assertEqual(row("BANK","USD")["amount"],Decimal(30))
        self.assertFalse(row("BANK","USD")["is_balance"])
        self.assertEqual(row("WHOLESALE","GBP")["amount"],Decimal(40))
        self.assertIsNone(row("WHOLESALE","USD")["amount"])
        self.assertFalse(row("WHOLESALE","TRY")["is_balance"])

    def test_password_management_and_read_only(self):
        self.assertRedirects(self.client.get(self.url), self.gate, fetch_redirect_response=False)
        self.assertNotContains(self.client.get(self.gate), 'class="fin-card"')
        self.assertContains(self.client.post(self.gate,{"password":"wrong"}),"Şifre yanlış")
        self.unlock()
        r = self.client.get(self.url)
        self.assertIn("no-store",r["Cache-Control"])
        before = CashEntry.objects.count()
        self.assertEqual(self.client.post(self.url,{"amount":"700"}).status_code,405)
        self.assertEqual(CashEntry.objects.count(),before)
        self.assertContains(self.client.get(reverse("cash_page")), f'href="{self.url}"')
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code,302)
        worker = get_user_model().objects.create_user("finance-position-worker")
        self.client.force_login(worker)
        self.assertEqual(self.client.get(self.url).status_code,403)
