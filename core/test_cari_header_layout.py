from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from core.models import CashEntry, Musteri
from suppliers.models import Supplier, PurchaseInvoice


@override_settings(SECURE_SSL_REDIRECT=False)
class CariHeaderLayoutTests(TestCase):
    def setUp(self):
        self.user=get_user_model().objects.create_user("layout-qa")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.customer=Musteri.objects.create(ad="ACCORT QA",currency="EUR")
        self.supplier=Supplier.objects.create(ad="TEDARİKÇİ QA",currency="EUR")
        self.day=timezone.localdate()
        self.supplier_url=reverse("supplier_account",args=[self.supplier.pk])

    def assert_header(self,response,name):
        self.assertEqual(response.status_code,200)
        html=response.content.decode()
        card=html.split('<section class="cari-top-card"',1)[1].split("</section>",1)[0]
        for item in ("cari-main-name",name,"Güncel bakiye","cari-main-amount","Başlangıç","Bitiş","Filtrele","Yazdır","Excel İndir","format=print","format=excel"):
            self.assertIn(item,card)
        self.assertEqual(html.count('<section class="cari-top-card"'),1)
        self.assertEqual(html.count('class="cari-toolbar cari-compact-toolbar"'),1)
        self.assertIn('<details class="cari-filter-dropdown"',card)
        self.assertIn('class="cari-tool-group"',card)
        self.assertNotIn("Yalnızca açıkça cariye",html)
        self.assertNotIn("Yeni cari alış ve ödemeler gösterilir",html)
        self.assertContains(response,"cari-list-title")

    def test_supplier_header_reflects_unfiltered_balance_and_actions(self):
        PurchaseInvoice.objects.create(supplier=self.supplier,number="QA-315",invoice_date=self.day,
            currency="EUR",subtotal=100,vat=10,created_by=self.user,cari_posted=True)
        CashEntry.objects.create(supplier=self.supplier,date=self.day,currency="EUR",cashbook="BANK",
            direction="OUT",amount=20,description="QA ödeme",recorded_by=self.user,submission_key=uuid4())
        prior=self.day-timedelta(days=1)
        r=self.client.get(self.supplier_url,{"end":prior.isoformat()},secure=True)
        self.assert_header(r,"TEDARİKÇİ QA")
        self.assertContains(r,"90,00 EUR")
        self.assertEqual(r.context["page"].paginator.count,0)
        self.assertContains(r,"Mal Alışı Yap")
        self.assertContains(r,"Ödeme Yap")
        self.assertEqual(self.client.get(self.supplier_url,{"format":"excel"},secure=True).status_code,200)
        self.assertContains(self.client.get(self.supplier_url,{"format":"print"},secure=True),"QA-315")

    def test_customer_header_and_filtered_actions(self):
        url=reverse("customer_account",args=[self.customer.pk])
        CashEntry.objects.create(customer=self.customer,date=self.day,currency="EUR",cashbook="BANK",
            direction="IN",amount=20,description="QA tahsilat",recorded_by=self.user,submission_key=uuid4())
        r=self.client.get(url,{"end":(self.day-timedelta(days=1)).isoformat()},secure=True)
        self.assert_header(r,"ACCORT QA")
        self.assertEqual(r.context["current_balance"],Decimal(-20))
        self.assertContains(r,"-20,00 EUR")
        self.assertContains(r,"Tahsilat Ekle")
        self.assertContains(r,"Çek / Senet Ekle")
        self.assertEqual(self.client.get(url,{"format":"excel"},secure=True).status_code,200)
