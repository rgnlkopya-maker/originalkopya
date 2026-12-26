"""Actual retail/cari/cash entry points; all records synthetic."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.cash_views import cash_day
from core.models import CashEntry, CashOpeningBalance, Musteri
from core.party_balances import customer_balances
from core.retail_models import RetailCollection, RetailRecord


@override_settings(SECURE_SSL_REDIRECT=False)
class RetailCollectionTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user("retail-qa-manager",password="retail-qa-pass")
        self.user.groups.add(Group.objects.get_or_create(name="mudur")[0])
        self.worker=get_user_model().objects.create_user("retail-qa-worker")
        self.client.force_login(self.user)
        self.day=timezone.localdate()
        self.customer=Musteri.objects.create(ad="QA müşteri",currency="TRY")
        self.other=Musteri.objects.create(ad="QA diğer müşteri",currency="TRY")
        self.eur=Musteri.objects.create(ad="QA Euro müşteri",currency="EUR")
        self.inactive=Musteri.objects.create(ad="QA pasif müşteri",currency="TRY",aktif=False)
        self.legacy=Musteri.objects.create(ad="QA belirsiz döviz")
        self.record=RetailRecord.objects.create(
            customer="Eski görünen müşteri", kind="sale", custom_model="QA model",
            start=self.day, total=1000, paid=100, created_by=self.user,
        )
        self.url=reverse("retail_collection_detail",args=[self.record.pk])
        self.payload={"action":"add", "customer":self.customer.pk, "method":"CASH","cashbook":"RETAIL",
                      "date":self.day.isoformat(), "amount":"250.25","description":"QA makbuz",
                      "submission_key":str(uuid4())}

    def get(self,url=None):
        return self.client.get(url or self.url,secure=True)

    def post(self,**changes):
        return self.client.post(self.url,{**self.payload,**changes},secure=True)

    def balance(self,customer=None):
        customer=customer or self.customer
        return customer_balances([customer.pk])[customer.pk][0]["amount"]

    def closing(self,book):
        return next(x["closing"] for x in cash_day(self.day,cashbook=book)[1] if x["code"]=="TRY")

    def retail_paid(self):
        response=self.get(reverse("retail_preview")+"?data=1")
        return next(row["paid"] for row in response.json()["rows"] if row["pk"]==self.record.pk)

    def test_detail_and_single_receipt_affect_real_cari_cash_once(self):
        page=self.get()
        self.assertContains(page,"Tahsilatı Kaydet")
        self.assertContains(page,self.customer.ad)
        self.assertNotContains(page,self.eur.ad)
        self.assertNotContains(page,self.inactive.ad)
        self.assertContains(page,"yeniden cariye veya kasaya aktarılmadı")
        self.assertEqual(self.retail_paid(),100)
        self.assertEqual(self.balance(),0)
        self.assertEqual(self.post().status_code,302)
        self.assertEqual(self.post().status_code,302)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(RetailCollection.objects.count(),1)
        entry=CashEntry.objects.get()
        self.assertEqual((entry.customer_id, entry.amount, entry.direction, entry.cashbook),
                         (self.customer.pk, Decimal("250.25"),"IN","RETAIL"))
        self.assertEqual(self.closing("RETAIL"),Decimal("250.25"))
        self.assertEqual(self.closing("WHOLESALE"),0)
        self.assertEqual(self.balance(),Decimal("-250.25"))
        self.assertEqual(self.retail_paid(),350.25)
        self.record.refresh_from_db()
        self.assertEqual(self.record.paid,100)
        self.assertContains(self.get(),self.customer.ad)
        self.assertContains(self.get(),"QA makbuz")
        self.assertContains(self.get(reverse("customer_account",args=[self.customer.pk])),"Perakende M-")
        self.assertEqual(self.get(reverse("retail_preview")+"?data=1").json()["rows"][0]["collectionUrl"],self.url)

    def test_wrong_currency_invalid_methods_and_amounts_rejected(self):
        for change in (
            {"customer":self.eur.pk},
            {"customer":self.inactive.pk},
            {"customer":self.legacy.pk},
            {"customer":""},
            {"amount":"0"},
            {"amount":"900.01"},
            {"method":"TRANSFER","cashbook":"RETAIL"},
            {"method":"CASH","cashbook":"BANK"},
            {"cashbook":"TOTAL"},
            {"date":(self.day+timedelta(days=1)).isoformat()},
        ):
            self.assertEqual(self.post(**change).status_code,200)
        self.assertFalse(CashEntry.objects.exists())
        self.assertEqual(self.retail_paid(),100)
        # Entry date may not precede a selected cash opening.
        CashOpeningBalance.objects.create(cashbook="RETAIL",currency="TRY",date=self.day,amount=0,recorded_by=self.user)
        self.assertEqual(self.post(date=(self.day-timedelta(days=1)).isoformat()).status_code,200)
        self.assertFalse(CashEntry.objects.exists())

    def test_bank_and_card_share_one_ledger_and_customer_cannot_change(self):
        self.assertEqual(self.post(method="CARD",cashbook="BANK").status_code,302)
        self.assertEqual(self.post(customer=self.other.pk,submission_key=str(uuid4())).status_code,200)
        self.assertEqual(self.post(method="TRANSFER",cashbook="BANK",submission_key=str(uuid4()),amount="49.75").status_code,302)
        self.assertEqual(self.balance(),Decimal("-300"))
        self.assertEqual(self.closing("BANK"),Decimal("300"))
        self.assertEqual(self.closing("RETAIL"),0)
        self.assertEqual(self.balance(self.other),0)
        self.assertEqual(CashEntry.objects.count(),2)
        self.assertEqual(self.retail_paid(),400)
        self.assertContains(self.get(),"Kredi Kartı")
        self.assertContains(self.get(),"Havale / EFT")

    def test_undo_updates_retail_and_cari_without_deleting_or_replaying(self):
        self.post()
        receipt=RetailCollection.objects.get()
        undo={"action":"undo","receipt_id":receipt.pk,"reason":"QA düzeltme"}
        for _ in range(2):
            self.assertEqual(self.client.post(self.url,undo,secure=True).status_code,302)
        receipt.cash_entry.refresh_from_db()
        self.assertIsNotNone(receipt.cash_entry.voided_at)
        self.assertEqual(self.retail_paid(),100)
        self.assertEqual(self.balance(),0)
        self.assertEqual(self.closing("RETAIL"),0)
        self.assertEqual(self.post().status_code,302)  # replay must not revive the void
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(RetailCollection.objects.count(),1)
        self.assertContains(self.get(),"Geri alındı")
        self.assertContains(self.get(),"QA düzeltme")
        self.assertEqual(self.post(submission_key=str(uuid4())).status_code,302)
        other=RetailCollection.objects.exclude(pk=receipt.pk).get()
        # Existing cari undo route must also reopen the retail balance.
        self.client.post(reverse("party_cash_undo",args=[other.cash_entry_id]),{"reason":"Cari test"},secure=True)
        self.assertEqual(self.retail_paid(),100)
        self.assertEqual(self.balance(),0)
        self.assertEqual(self.closing("RETAIL"),0)

    def test_exact_replay_conflicts_and_permissions(self):
        unauth=Client()
        self.assertEqual(unauth.get(self.url).status_code,302)
        worker=Client()
        worker.force_login(self.worker)
        self.assertIn(worker.get(self.url,secure=True).status_code,(302,403))
        self.assertIn(worker.post(self.url,self.payload,secure=True).status_code,(302,403))
        self.assertFalse(CashEntry.objects.exists())
        csrf=Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertEqual(csrf.post(self.url,self.payload,secure=True).status_code,403)
        self.assertEqual(self.post().status_code,302)
        self.assertEqual(self.post(amount="10").status_code,200)
        self.assertContains(self.post(amount="10"),"daha önce başka işlemde kullanıldı")
        self.assertEqual(CashEntry.objects.count(),1)
        # Existing amount-only JSON endpoint cannot add unlinked money.
        self.assertEqual(self.client.post(reverse("retail_preview"),
                         {"action":"payment","pk":self.record.pk,"amount":"12"},
                         content_type="application/json",secure=True).status_code,409)

    def test_full_payment_has_history_and_replay_is_safe(self):
        self.assertEqual(self.post(amount="900.00").status_code,302)
        self.assertEqual(self.retail_paid(),1000)
        self.assertContains(self.get(),"Kalan tahsilat bulunmuyor")
        self.assertEqual(self.post(amount="900.00").status_code,302)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(self.post(amount="1",submission_key=str(uuid4())).status_code,200)
        self.assertEqual(CashEntry.objects.count(),1)
        self.assertEqual(self.balance(),Decimal("-900"))
