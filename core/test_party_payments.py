from decimal import Decimal
from uuid import uuid4
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from core.models import CashEntry, Musteri, CashOpeningBalance
from core.cash_views import cash_day
from core.party_balances import customer_balances, supplier_balances
from suppliers.models import Supplier, PurchaseInvoice
from product_cards.invoice_models import InvoiceDraft, CustomerInvoiceDebit
from product_cards.payment_models import ShowroomPayment
from product_cards.models import ShowroomDraft

class PartyPaymentTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user("qa-patron",password="qa-payment-test")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.client.post(reverse("instrument_password_gate"),{"password":"qa-payment-test"},secure=True)
        self.client.defaults["HTTP_REFERER"]="https://testserver"+reverse("instrument_list")
        self.customer=Musteri.objects.create(ad="QA customer", currency="EUR")
        self.supplier=Supplier.objects.create(ad="QA supplier",currency="EUR")
        self.old=Musteri.objects.create(ad="QA legacy")
        self.day=timezone.localdate()
        self.url=reverse("customer_account",kwargs={"customer_id":self.customer.pk})
        self.surl=reverse("supplier_account",kwargs={"pk":self.supplier.pk})
        self.data=dict(action="party_payment",cashbook="WHOLESALE",date=self.day.isoformat(),amount="30.25",
                       description="QA payment",currency="EUR",submission_key=str(uuid4()))
    def post(self,url,data):
        return self.client.post(url,data,secure=True)
    def get(self,url,params=None):
        return self.client.get(url,params or {},secure=True)
    def close(self,book,code):
        return next(x["closing"] for x in cash_day(self.day,cashbook=book)[1] if x["code"]==code)
    def test_receipt_one_record_and_undo(self):
        self.assertContains(self.get(self.url),"Tahsilat Ekle")
        self.assertContains(self.get(self.url),"Banka Kasası")
        old_draft=ShowroomDraft.objects.create(created_by=self.user,customer=self.customer,status="APPROVED",currency="EUR")
        ShowroomPayment.objects.create(draft=old_draft,entry_type="COLLECTION",method="CASH",amount=500,payment_date=self.day)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],0)
        for _ in range(2): self.assertEqual(self.post(self.url,self.data).status_code,302)
        entry=CashEntry.objects.get()
        self.assertEqual((entry.customer_id,entry.amount,entry.direction),(self.customer.pk,Decimal("30.25"),"IN"))
        self.assertEqual(self.close("WHOLESALE","EUR"),Decimal("30.25"))
        self.assertEqual(self.close("RETAIL","EUR"),0)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],Decimal("-30.25"))
        self.assertContains(self.get(self.url),"Kasa tahsilatı")
        self.assertContains(self.get(self.url),"QA payment")
        undo=reverse("party_cash_undo",kwargs={"pk":entry.pk})
        for _ in range(2): self.post(undo,{"reason":"QA mistake"})
        entry.refresh_from_db();self.assertTrue(entry.voided_at)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(self.close("WHOLESALE","EUR"),0)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],0)
        self.assertContains(self.get(self.url),"Geri alındı")
        self.assertEqual(ShowroomPayment.objects.count(),1)
    def test_supplier_bank_and_existing_cash(self):
        invoice=PurchaseInvoice.objects.create(supplier=self.supplier,number="QA-1",invoice_date=self.day,currency="EUR",subtotal=100,vat=10,created_by=self.user,cari_posted=True)
        CashEntry.objects.create(cashbook="WHOLESALE",date=self.day,direction="IN",currency="EUR",amount=100,description="old",recorded_by=self.user,submission_key=uuid4())
        self.assertEqual(self.post(self.surl,{**self.data,"cashbook":"BANK"}).status_code,302)
        self.assertEqual(self.close("BANK","EUR"),Decimal("-30.25"))
        self.assertEqual(self.close("WHOLESALE","EUR"),Decimal("100"))
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("79.75"))
        self.assertContains(self.get(self.surl),"Banka ödemesi")
        entry=CashEntry.objects.get(supplier=self.supplier)
        self.post(reverse("party_cash_undo",kwargs={"pk":entry.pk}),{"reason":"QA mistake"})
        self.assertEqual(self.close("BANK","EUR"),0)
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("110"))
        invoice.refresh_from_db();self.assertTrue(invoice.cari_posted)
    def test_bad_payment_rejected(self):
        for data in ({**self.data,"currency":"USD"},{**self.data,"cashbook":"TOTAL"},{**self.data,"amount":"0"},
                     {**self.data,"date":(self.day+timedelta(days=1)).isoformat()}):
            self.post(self.url,data)
        self.post(reverse("customer_account",kwargs={"customer_id":self.old.pk}),self.data)
        self.assertFalse(CashEntry.objects.exists())
        self.post(self.url,self.data)
        self.post(self.surl,self.data)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(CashEntry.objects.first().customer,self.customer)
    def test_unauthorized(self):
        worker=get_user_model().objects.create_user("qa-worker")
        self.client.force_login(worker)
        for url in (self.url,self.surl):
            self.assertIn(self.post(url,self.data).status_code,(302,403))
        self.assertFalse(CashEntry.objects.exists())

    def test_instrument_creates_customer_credit_then_endorsement_both_families(self):
        from core.instrument_models import NegotiableInstrument
        url=reverse("instrument_inline_add")
        for kind in ("CK_CUST","NT_CUST"):
            data=dict(kind=kind,customer=self.customer.pk,document_number=f"QA-{kind}",transaction_date=self.day.isoformat(),
                        due_date=self.day.isoformat(),amount="20",currency="EUR",status="PORTFOLIO")
            self.assertEqual(self.post(url,data).status_code,302)
            self.post(url,data)
            record=NegotiableInstrument.objects.get(document_number=data["document_number"])
            self.assertTrue(record.credited_to_customer)
            upd=reverse("instrument_inline_status_update",kwargs={"pk":record.pk})
            self.post(upd,{**data,"status":"ENDORSED","given_date":self.day.isoformat(),"supplier":self.supplier.pk})
            record.refresh_from_db();self.assertEqual(record.status,"ENDORSED");self.assertEqual(record.supplier_id,self.supplier.pk)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],Decimal("-40"))
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("-40"))
        self.assertEqual(CashEntry.objects.count(),0)
        self.assertContains(self.get(self.url),"Çek / Senet tahsilatı")
        self.assertContains(self.get(self.surl),"Ciro / Evrak ödemesi")

    def test_own_check_and_note_credit_supplier_on_endorsement(self):
        from core.instrument_models import NegotiableInstrument
        url=reverse("instrument_inline_add")
        for kind in ("CK_OWN","NT_OWN"):
            data=dict(kind=kind,document_number=f"QA-{kind}",transaction_date=self.day.isoformat(),
                        due_date=self.day.isoformat(),amount="35",currency="EUR",status="ISSUED")
            self.post(url,data)
            record=NegotiableInstrument.objects.get(document_number=data["document_number"])
            self.assertFalse(record.credited_to_customer)
            upd=reverse("instrument_inline_status_update",kwargs={"pk":record.pk})
            self.post(upd,{**data,"status":"ENDORSED","given_date":self.day.isoformat(),"supplier":self.supplier.pk})
            record.refresh_from_db(); self.assertEqual(record.status,"ENDORSED");self.assertEqual(record.supplier_id,self.supplier.pk)
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("-70"))
        self.assertEqual(CashEntry.objects.count(),0)

    def test_old_unlinked_and_wrong_currency_instruments(self):
        from core.instrument_models import NegotiableInstrument
        old=NegotiableInstrument.objects.create(kind="CK_CUST",direction="IN",customer=self.customer,issuer_name="QA",
             document_number="QA-OLD",transaction_date=self.day,due_date=self.day,amount=100,currency="EUR",status="PORTFOLIO",created_by=self.user)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],0)
        url=reverse("instrument_inline_add")
        self.post(url,dict(kind="CK_CUST",customer=self.customer.pk,document_number="QA-invalid",transaction_date=self.day.isoformat(),
                         due_date=self.day.isoformat(),amount="20",currency="USD",status="PORTFOLIO"))
        self.assertEqual(NegotiableInstrument.objects.count(),1)
        response=self.get(reverse("instrument_list"))
        self.assertContains(response,"Tedarikçi seçin")
        self.assertContains(self.get(reverse("instrument_new")),"Tedarikçi")

    def test_banks_visible_through_real_cash_screen_and_export(self):
        self.client.post(reverse("salary_password_gate"),{"password":"qa-payment-test"},secure=True)
        self.client.defaults["HTTP_REFERER"]="https://testserver"+reverse("cash_page")
        self.assertContains(self.get(reverse("cash_page")),"Banka Kasası")
        response=self.get(reverse("cash_page"),{"defter":"BANK","kasa":"EUR"})
        self.assertContains(response,"EUR banka hesabı")
        self.post(self.url,{**self.data,"cashbook":"BANK"})
        self.assertContains(self.get(reverse("cash_page"),{"defter":"BANK","kasa":"EUR"}),"QA payment")
        result=self.get(self.url,{"format":"excel"})
        self.assertEqual(result.status_code,200)
        from openpyxl import load_workbook
        from io import BytesIO
        sheet=load_workbook(BytesIO(result.content)).active
        self.assertEqual(sheet["G2"].value,-30.25)
        self.assertIn("QA payment",sheet["I2"].value)

    def test_own_ciro_paid_not_counted_twice(self):
        from core.instrument_models import NegotiableInstrument
        url=reverse("instrument_inline_add")
        data=dict(kind="CK_OWN",document_number="QA-own-single",transaction_date=self.day.isoformat(),
                  due_date=self.day.isoformat(),amount="35",currency="EUR",status="ENDORSED",
                  given_date=self.day.isoformat(),supplier=self.supplier.pk)
        self.post(url,data);self.post(url,data)
        entry=NegotiableInstrument.objects.get(document_number="QA-own-single")
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("-35"))
        self.post(reverse("instrument_inline_status_update",kwargs={"pk":entry.pk}),{**data,"status":"PAID"})
        entry.refresh_from_db();self.assertEqual(entry.status,"PAID")
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("-35"))
