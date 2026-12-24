from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.models import CashEntry, CashOpeningBalance, Musteri
from core.cash_views import cash_day
from core.party_balances import customer_balances, supplier_balances
from product_cards.models import ShowroomDraft
from product_cards.payment_models import FolioReceipt, ShowroomPayment
from suppliers.models import Supplier, PurchaseInvoice


@override_settings(SECURE_SSL_REDIRECT=False)
class BankStatementTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("bank-qa", password="test-bank")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.customer = Musteri.objects.create(ad="QA müşteri", currency="EUR")
        self.supplier = Supplier.objects.create(ad="QA tedarikçi", currency="EUR")
        self.day = timezone.localdate()
        self.url = reverse("bank_statement")
        self.client.force_login(self.user)

    def unlock(self):
        gate = reverse("salary_password_gate")
        self.assertRedirects(self.client.get(self.url), gate, fetch_redirect_response=False)
        self.assertContains(self.client.get(gate), "Kasa Şifre Doğrulama")
        self.assertRedirects(self.client.post(gate, {"password":"test-bank"}), self.url, fetch_redirect_response=False)
        self.client.defaults["HTTP_REFERER"] = "http://testserver" + self.url

    def get_statement(self, **params):
        return self.client.get(self.url, params or {"baslangic":"", "bitis":self.day.isoformat()})

    def add(self, amount, direction="IN", currency="EUR", date=None, book="BANK", **kwargs):
        return CashEntry.objects.create(cashbook=book, currency=currency, direction=direction,
            date=date or self.day, amount=amount, description=kwargs.pop("description","QA"),
            recorded_by=self.user, submission_key=uuid4(), **kwargs)

    def test_actual_cari_and_folio_receipts_once_and_undo(self):
        PurchaseInvoice.objects.create(supplier=self.supplier, number="QA-bank", invoice_date=self.day, currency="EUR", subtotal=100, vat=0, created_by=self.user, cari_posted=True)
        data = dict(action="party_payment", cashbook="BANK", date=self.day.isoformat(),
                    amount="150.00", currency="EUR", description="Cari tahsilat", submission_key=str(uuid4()))
        customer_url = reverse("customer_account", args=[self.customer.pk])
        supplier_url = reverse("supplier_account", args=[self.supplier.pk])
        self.assertEqual(self.client.post(customer_url, data).status_code, 302)
        data.update(amount="20", description="Cari ödeme", submission_key=str(uuid4()))
        self.assertEqual(self.client.post(supplier_url, data).status_code, 302)
        draft = ShowroomDraft.objects.create(created_by=self.user, customer=self.customer, currency="EUR", status="APPROVED")
        folio_url = reverse("folio_cash_receipt", args=[draft.pk])
        receipt = dict(method="TRANSFER", cashbook="BANK", date=self.day.isoformat(), amount="60", currency="EUR",
                       description="Föy havalesi", submission_key=str(uuid4()))
        for _ in range(2):
            self.assertEqual(self.client.post(folio_url, receipt).status_code, 302)
        ShowroomPayment.objects.create(draft=draft, entry_type="COLLECTION", method="TRANSFER", amount=999, payment_date=self.day)
        self.assertEqual(FolioReceipt.objects.count(),1)
        self.assertEqual(CashEntry.objects.count(),3)
        self.unlock()
        result=self.get_statement()
        self.assertContains(result, "Banka Hareketleri")
        self.assertContains(result, "Föy havalesi")
        self.assertContains(result, f"Föy #{draft.pk}")
        self.assertEqual(result.context["page"].paginator.count,3)
        eur=next(t for t in result.context["totals"] if t["code"]=="EUR")
        self.assertEqual((eur["range_in"],eur["range_out"],eur["closing"]), (Decimal(210),Decimal(20),Decimal(190)))
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],Decimal(-210))
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"], Decimal(80))
        payment=CashEntry.objects.get(supplier=self.supplier)
        self.client.post(reverse("party_cash_undo",args=[payment.pk]),{"reason":"QA düzeltme"})
        result=self.get_statement()
        self.assertContains(result,"Geri alındı")
        self.assertContains(result,"QA düzeltme")
        eur=next(t for t in result.context["totals"] if t["code"]=="EUR")
        self.assertEqual((eur["range_out"],eur["closing"]),(Decimal(0),Decimal(210)))
        self.assertEqual(result.context["page"].paginator.count,3)
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal(100))

    def test_date_currency_and_daily_balance(self):
        old=self.day-timedelta(days=5)
        self.add(100,date=old)
        self.add(30,direction="OUT")
        self.add(200,currency="USD")
        self.add(999,book="WHOLESALE")
        self.add(10,date=self.day+timedelta(days=1))
        self.add(12,voided_at=timezone.now(),void_reason="İptal")
        self.unlock()
        r=self.get_statement(baslangic=self.day.isoformat(),bitis=self.day.isoformat(),kasa="EUR")
        self.assertEqual(r.context["page"].paginator.count,2)
        self.assertEqual(len(r.context["totals"]),1)
        total=r.context["totals"][0]
        self.assertEqual((total["range_in"],total["range_out"],total["range_net"],total["closing"]),(Decimal(0),Decimal(30),Decimal(-30),Decimal(70)))
        self.assertEqual(total["closing"],next(t["closing"] for t in cash_day(self.day,cashbook="BANK")[1] if t["code"]=="EUR"))
        self.assertContains(r,"EUR")
        self.assertEqual(self.get_statement(baslangic=self.day.isoformat(),bitis=old.isoformat()).status_code,400)
        self.assertEqual(self.get_statement(bitis=(self.day+timedelta(days=1)).isoformat()).status_code,400)
        self.assertEqual(self.get_statement(kasa="BAD").status_code,400)

    def test_existing_opening_and_navigation(self):
        anchor=self.day-timedelta(days=4)
        CashOpeningBalance.objects.create(cashbook="BANK",currency="EUR",date=anchor,amount=400,recorded_by=self.user)
        self.add(20,date=anchor)
        self.add(5,direction="OUT")
        self.unlock()
        self.assertContains(self.client.get(reverse("cash_page")), f'href="{self.url}"')
        day=self.client.get(reverse("cash_page"),{"defter":"BANK","kasa":"EUR"})
        self.assertContains(day,"Banka hareketleri listesi")
        r=self.get_statement()
        self.assertEqual(next(t["closing"] for t in r.context["totals"] if t["code"]=="EUR"),Decimal(415))
        self.assertContains(r,"Günlük Kasa / Hareket Ekle")
        self.assertIn("no-store",r["Cache-Control"])

    def test_permissions_and_read_only(self):
        self.unlock()
        before=CashEntry.objects.count()
        self.assertEqual(self.client.post(self.url,{"amount":"99"}).status_code,405)
        self.assertEqual(CashEntry.objects.count(),before)
        worker=get_user_model().objects.create_user("bank-worker")
        self.client.force_login(worker)
        self.assertEqual(self.client.get(self.url).status_code,403)

    def test_pagination_preserves_filters(self):
        for i in range(45):
            self.add(1,description=f"QA {i}")
        self.unlock()
        result=self.get_statement(baslangic="",bitis=self.day.isoformat(),kasa="EUR")
        self.assertEqual(len(result.context["page"].object_list),40)
        self.assertContains(result,"kasa=EUR&amp;sayfa=2")
        second=self.get_statement(baslangic="",bitis=self.day.isoformat(),kasa="EUR",sayfa=2)
        self.assertEqual(len(second.context["page"].object_list),5)
        self.assertEqual(second.context["totals"][0]["range_in"],45)
