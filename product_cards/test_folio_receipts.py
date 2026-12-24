from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from core.models import Musteri, CashEntry, UrunKod
from core.cash_views import cash_day
from core.party_balances import customer_balances
from core.instrument_models import NegotiableInstrument
from .models import ShowroomDraft, ShowroomDraftItem, ProductCard
from .payment_models import ShowroomPayment, FolioReceipt
from .showroom_views import _draft_summary, _payment_data, _build_payment_rows, _validate_historical_payments

class FolioReceiptsTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user("qa-folio",password="qa-folio")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.customer=Musteri.objects.create(ad="QA Customer",currency="EUR")
        self.draft=ShowroomDraft.objects.create(created_by=self.user,customer=self.customer,status="APPROVED",currency="EUR")
        self.day=timezone.localdate()
        self.url=reverse("folio_cash_receipt",args=[self.draft.pk])
        self.detail=reverse("showroom_detail_page",args=[self.draft.pk])
        self.cash=dict(method="CASH",cashbook="WHOLESALE",date=self.day.isoformat(),amount="120.50",description="Kapora",currency="EUR",submission_key=str(uuid4()))
    def post(self,url,data,**kwargs):
        return self.client.post(url,data,secure=True,**kwargs)
    def get(self,url,**kwargs):
        return self.client.get(url,secure=True,**kwargs)
    def balance(self):
        return customer_balances([self.customer.pk])[self.customer.pk][0]["amount"]
    def closing(self,book):
        return next(x["closing"] for x in cash_day(self.day,cashbook=book)[1] if x["code"]=="EUR")
    def test_cash_end_to_end_and_undo(self):
        old=ShowroomPayment.objects.create(draft=self.draft,entry_type="COLLECTION",method="CASH",amount=77,payment_date=self.day)
        self.assertContains(self.get(self.detail),"Tahsilat Ekle")
        self.assertContains(self.get(self.url),"Kasa / Banka")
        for i in range(2):
            self.assertEqual(self.post(self.url,self.cash).status_code,302)
        self.assertEqual(FolioReceipt.objects.count(),1)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(self.balance(),Decimal("-120.50"))
        self.assertEqual(self.closing("WHOLESALE"),Decimal("120.50"))
        self.assertEqual(_draft_summary(self.draft)["collected"],"197.50")
        self.assertContains(self.get(self.detail),"Cari")
        self.assertContains(self.get(reverse("showroom_print_page",args=[self.draft.pk])),"Kapora")
        self.assertEqual(ShowroomPayment.objects.get().pk,old.pk)
        self.post(reverse("party_cash_undo",args=[CashEntry.objects.get().pk]),{"reason":"QA"})
        self.assertEqual(self.balance(),0)
        self.assertEqual(self.closing("WHOLESALE"),0)
        self.assertEqual(_draft_summary(self.draft)["collected"],"77.00")
    def test_card_bank_and_currency(self):
        self.assertEqual(self.post(self.url,{**self.cash,"method":"CARD"}).status_code,400)
        self.assertEqual(self.post(self.url,{**self.cash,"currency":"TRY"}).status_code,400)
        self.assertEqual(self.post(self.url,{**self.cash,"method":"TRANSFER","cashbook":"BANK"}).status_code,302)
        self.assertEqual(self.closing("BANK"),Decimal("120.50"))
        self.assertEqual(self.closing("WHOLESALE"),0)
    def test_cheque_note_through_password_gate(self):
        url=reverse("folio_instrument_receipt",args=[self.draft.pk])
        result=self.get(url)
        self.assertEqual(result.status_code,302)
        self.assertIn("sifre",result.url)
        self.post(reverse("instrument_password_gate"),{"password":"qa-folio"})
        self.assertContains(self.get(url),"Evrak numarası")
        for method,num in [("CHECK","QA-CK"),("NOTE","QA-NT")]:
            data=dict(method=method,date=self.day.isoformat(),due_date=self.day.isoformat(),amount="20",document_number=num,currency="EUR",submission_key=str(uuid4()))
            for _ in range(2):
                self.assertEqual(self.post(url,data,HTTP_REFERER="https://testserver"+url).status_code,302)
            self.assertEqual(self.post(url,{**data,"submission_key":str(uuid4())},HTTP_REFERER="https://testserver"+url).status_code,400)
        self.assertEqual(NegotiableInstrument.objects.filter(credited_to_customer=True).count(),2)
        self.assertEqual(self.balance(),Decimal("-40"))
        self.assertEqual(CashEntry.objects.count(),0)
        self.assertEqual(_draft_summary(self.draft)["collected"],"40.00")
    def test_old_rows_not_reposted_or_replaced(self):
        old=ShowroomPayment.objects.create(draft=self.draft,entry_type="COLLECTION",method="CASH",amount=40,note="old",payment_date=self.day)
        raw=_payment_data(self.draft)
        self.assertIsNone(_validate_historical_payments(self.draft,_build_payment_rows(self.draft,raw)))
        self.assertIsNotNone(_validate_historical_payments(self.draft,_build_payment_rows(self.draft,raw+raw)))
        self.assertEqual(self.balance(),0)
        self.assertFalse(FolioReceipt.objects.exists())
    def test_saved_draft_payment_and_permissions(self):
        self.draft.status="PENDING";self.draft.save()
        self.assertEqual(self.post(self.url,self.cash).status_code,302)
        self.assertEqual(self.balance(),Decimal("-120.50"))
        user=get_user_model().objects.create_user("qa-staff")
        self.client.force_login(user)
        self.assertIn(self.post(self.url,{**self.cash,"submission_key":str(uuid4())}).status_code,(302,403))
        self.assertEqual(FolioReceipt.objects.count(),1)
        self.assertEqual(CashEntry.objects.count(),1)

    def test_folio_edit_keeps_original_and_new_receipts(self):
        import json
        card,_=ProductCard.objects.get_or_create(urun=UrunKod.objects.create(kod="QA-RCPT",urun_tipi="DIGER"))
        ShowroomDraftItem.objects.create(draft=self.draft,product_card=card,color="Siyah",size="M",quantity=1,unit_price=200)
        old=ShowroomPayment.objects.create(draft=self.draft,entry_type="COLLECTION",method="CASH",amount=10,payment_date=self.day)
        self.assertEqual(self.post(self.url,self.cash).status_code,302)
        payload={"customer_id":self.customer.pk,"items":[{"urun_kodu":"QA-RCPT","anlasilan_fiyat":"225","satirlar":[{"renk":"Siyah","bedenler":["M"],"adet":1}]}],"payments":_payment_data(self.draft)}
        url=reverse("showroom_edit_save",args=[self.draft.pk])
        result=self.client.post(url,json.dumps(payload),content_type="application/json",secure=True)
        self.assertEqual(result.status_code,200,result.content[:200])
        self.assertTrue(ShowroomPayment.objects.filter(pk=old.pk).exists())
        self.assertEqual(FolioReceipt.objects.count(),1)
        self.assertEqual(self.balance(),Decimal("-120.50"))
        self.assertEqual(_draft_summary(self.draft)["collected"],"130.50")
        payload["payments"] += payload["payments"]
        result=self.client.post(url,json.dumps(payload),content_type="application/json",secure=True)
        self.assertEqual(result.status_code,400)
        self.assertEqual(ShowroomPayment.objects.count(),1)
        self.assertEqual(FolioReceipt.objects.count(),1)
