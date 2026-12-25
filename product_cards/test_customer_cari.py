from datetime import date
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from core.models import Musteri
from core.party_balances import customer_balances
from core.customer_currency import card_currency
from .invoice_models import InvoiceDraft, InvoiceManualLine, StandaloneInvoice, StandaloneInvoiceLine, CustomerInvoiceDebit, CustomerInvoiceCariEvent, InvoiceNumberSequence, BizimHesapInvoiceTransfer

class CustomerCariTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("phase2-patron")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.customer = Musteri.objects.create(ad="QA customer", currency="EUR")
        self.old = Musteri.objects.create(ad="QA legacy")
        self.day = timezone.localdate()
        InvoiceNumberSequence.objects.get_or_create(pk=1)

    def go(self, name, **kwargs):
        return self.client.get(reverse(name, kwargs=kwargs), secure=True)

    def post(self, name, params=None, **kwargs):
        return self.client.post(reverse(name, kwargs=kwargs), params or {}, secure=True)

    def draft(self, customer=None, currency="EUR"):
        invoice = InvoiceDraft.objects.create(customer=customer or self.customer, currency=currency, invoice_date=self.day, created_by=self.user)
        InvoiceManualLine.objects.create(invoice=invoice, description="QA", quantity=2, unit_price=Decimal("100"), vat_rate=Decimal("20"))
        return invoice

    def test_one_time_currency_and_zero(self):
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],0)
        self.assertNotIn(self.old.pk, customer_balances([self.old.pk]))
        self.post("customer_edit", {"ad": self.old.ad, "aktif":"on", "currency":"USD"}, customer_id=self.old.pk)
        self.old.refresh_from_db();self.assertEqual(self.old.currency,"USD")
        self.post("customer_edit", {"ad": self.old.ad, "aktif":"on", "currency":"EUR"}, customer_id=self.old.pk)
        self.old.refresh_from_db();self.assertEqual(self.old.currency,"USD")
        self.post("customer_list", {"ad":"QA new without currency"})
        self.assertFalse(Musteri.objects.filter(ad="QA new without currency").exists())
        self.post("customer_list", {"ad":"QA new","currency":"GBP"})
        self.assertEqual(Musteri.objects.get(ad="QA new").currency,"GBP")

    def test_all_customer_creation_routes_require_explicit_currency(self):
        for route in ("customer_list", "musteri_create", "ajax_musteri_ekle"):
            for value in ("", "INVALID"):
                name = f"QA reject {route} {value}"
                self.post(route, {"ad": name, "currency": value})
                self.assertFalse(Musteri.objects.filter(ad=name).exists())
            for currency in ("TRY", "USD", "EUR", "GBP"):
                name = f"QA valid {route} {currency}"
                self.post(route, {"ad": name, "currency": currency})
                self.assertEqual(Musteri.objects.get(ad=name).currency, currency)
        self.old.refresh_from_db()
        self.assertEqual(self.old.currency, "")

    def test_manual_cari_independent_of_external_and_draft_status(self):
        f=self.draft()
        external=BizimHesapInvoiceTransfer.objects.create(invoice=f,status="SENT",external_invoice_id="qa-existing")
        self.assertFalse(CustomerInvoiceDebit.objects.exists())
        self.assertEqual(self.go("invoice_detail",invoice_id=f.pk).status_code,200)
        self.assertContains(self.go("invoice_detail",invoice_id=f.pk),"Cariye Kaydet")
        for _ in range(2): self.post("invoice_cari_action",{"action":"post","confirm":"1"},invoice_id=f.pk)
        debit=CustomerInvoiceDebit.objects.get();self.assertEqual(debit.amount,Decimal("240"))
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],Decimal("240"))
        self.assertEqual(CustomerInvoiceCariEvent.objects.count(),1)
        f.refresh_from_db();self.assertEqual(f.status,"DRAFT");self.assertTrue(f.cari_separated)
        external.refresh_from_db();self.assertEqual(external.external_invoice_id,"qa-existing")
        self.assertContains(self.go("customer_account",customer_id=self.customer.pk),"240,00")
        self.assertEqual(self.client.get(reverse("customer_account",kwargs={"customer_id":self.customer.pk}),{"format":"excel"},secure=True).status_code,200)
        # A second day/currency group can accept new orders, never the posted document.
        another=InvoiceDraft.objects.create(customer=self.customer,currency="EUR",invoice_date=self.day,created_by=self.user)
        self.assertEqual(self.post("invoice_manual_line_add",{"description":"later","quantity":"1","unit_price":"1","vat_rate":"0"},invoice_id=f.pk).status_code,403)
        self.post("invoice_cari_action",{"action":"unpost","confirm":"1"},invoice_id=f.pk)
        debit.refresh_from_db();self.assertFalse(debit.active)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],0)
        self.assertEqual(CustomerInvoiceCariEvent.objects.count(),2)
        self.assertTrue(InvoiceDraft.objects.filter(pk=another.pk).exists())

    def test_unset_or_wrong_currency_rejected_and_old_invoice_preserved(self):
        f=self.draft(customer=self.old,currency="USD")
        self.post("invoice_cari_action",{"action":"post","confirm":"1"},invoice_id=f.pk)
        self.assertFalse(CustomerInvoiceDebit.objects.exists())
        self.post("customer_edit",{"ad":self.old.ad,"aktif":"on","currency":"EUR"},customer_id=self.old.pk)
        self.post("invoice_cari_action",{"action":"post","confirm":"1"},invoice_id=f.pk)
        self.assertFalse(CustomerInvoiceDebit.objects.exists())
        f.refresh_from_db();self.assertEqual(f.currency,"USD");self.assertEqual(f.manual_lines.get().unit_price,100)

    def test_standalone_cari_and_proforma_excluded(self):
        f=StandaloneInvoice.objects.create(customer=self.customer,currency="EUR",invoice_date=self.day,created_by=self.user)
        StandaloneInvoiceLine.objects.create(invoice=f,description="QA",quantity=1,unit="Adet",unit_price=50,vat_rate=10)
        self.post("standalone_cari_action",{"action":"post","confirm":"1"},invoice_id=f.pk)
        self.assertEqual(CustomerInvoiceDebit.objects.get().amount,Decimal("55"))
        p=StandaloneInvoice.objects.create(customer=self.customer,currency="EUR",invoice_date=self.day,created_by=self.user,is_proforma=True)
        self.assertEqual(self.post("standalone_cari_action",{"action":"post","confirm":"1"},invoice_id=p.pk).status_code,404)
        worker=get_user_model().objects.create_user("QA-worker")
        self.client.force_login(worker)
        self.assertIn(self.post("standalone_cari_action",{"action":"unpost","confirm":"1"},invoice_id=f.pk).status_code,(302,403))
        self.assertTrue(CustomerInvoiceDebit.objects.get().active)

    def test_new_multi_order_respects_card_currency(self):
        from core.models import Order
        from product_cards.showroom_transfer_views import suspend_order_qr
        fields = {"musteri":self.customer.pk,"urun_kodu":"QA-CARI","urun_tipi":"DIGER","siparis_tipi":"SERI",
                  "para_birimi":"USD","satis_fiyati":"100","vat_rate":"10","renk_row_0":"Taş","beden_row_0[]":"38","adet_row_0":"1"}
        with suspend_order_qr():
            self.post("order_multi_create",fields)
            self.assertFalse(Order.objects.exists())
            self.post("order_multi_create",{**fields,"musteri":self.old.pk,"para_birimi":"EUR"})
            self.assertFalse(Order.objects.exists())
            self.post("order_multi_create",{**fields,"para_birimi":"EUR"})
        self.assertEqual(Order.objects.get().para_birimi,"EUR")

    def test_customer_list_and_modal_and_existing_invoice_list(self):
        response=self.go("customer_list")
        self.assertContains(response,"QA customer")
        self.assertContains(response,"0,00 EUR")
        self.assertContains(response,"Para birimi seçilmedi")
        self.draft()
        self.assertContains(self.go("invoice_list"),"Cariye Kaydet")
        self.assertContains(self.go("customer_edit",customer_id=self.customer.pk),"Kilitli")
        self.assertContains(self.go("order_multi_create"),'data-currency="EUR"')

    def test_order_linked_invoice_snapshot_and_signal(self):
        from core.models import Order
        from .invoice_models import InvoiceLine
        from .showroom_transfer_views import suspend_order_qr
        with suspend_order_qr():
            order=Order.objects.create(musteri=self.customer,siparis_tipi="SERI",urun_kodu="QA",urun_tipi="DIGER",renk="Taş",beden="38",adet=1,satis_fiyati=Decimal("100"),vat_rate=10,para_birimi="EUR")
        f=InvoiceDraft.objects.create(customer=self.customer,currency="EUR",invoice_date=self.day,created_by=self.user)
        line=InvoiceLine.objects.create(invoice=f,order=order,price=Decimal("100"),vat_rate=10)
        self.post("invoice_cari_action",{"action":"post","confirm":"1"},invoice_id=f.pk)
        self.assertEqual(CustomerInvoiceDebit.objects.get().amount,Decimal("110"))
        self.assertEqual(self.post("invoice_price",{"price":"200"},invoice_id=f.pk,line_id=line.pk).status_code,403)
        order.satis_fiyati=Decimal("300")
        order.save(update_fields=["satis_fiyati"])
        line.refresh_from_db();self.assertEqual(line.price,Decimal("100"))
        self.assertEqual(CustomerInvoiceDebit.objects.get().amount,Decimal("110"))

    def test_invoice_currency_column_on_sales_and_proforma(self):
        for name in ("standalone_invoice_create", "proforma_invoice_create"):
            with self.subTest(name=name):
                page=self.go(name)
                self.assertEqual(page.status_code,200)
                self.assertContains(page,'<th>Birim Fiyat</th><th>Para Birimi</th><th>KDV</th>')
                self.assertContains(page,'data-currency="EUR"')
                self.assertContains(page,'<td class="row-currency">—</td>',html=True)
                self.assertNotContains(page,'currencyAtPrice')
        draft=self.draft()
        self.assertContains(self.go("invoice_detail",invoice_id=draft.pk), '<td class="invoice-currency">EUR</td>',html=True)

    def test_sales_row_total_column_on_new_and_existing_invoice(self):
        for name in ("standalone_invoice_create","proforma_invoice_create"):
            page=self.go(name)
            self.assertContains(page,"Satır Toplamı")
            self.assertContains(page,'class="vatIncluded"')
        invoice=StandaloneInvoice.objects.create(customer=self.customer,currency="EUR",invoice_date=self.day,created_by=self.user)
        StandaloneInvoiceLine.objects.create(invoice=invoice,description="QA line",quantity=2,unit_price=Decimal("100"),vat_rate=20)
        page=self.go("standalone_invoice_edit",invoice_id=invoice.pk)
        self.assertContains(page,"Satır Toplamı")
        self.assertContains(page,'class="vatIncluded"')
        draft=self.draft()
        self.assertContains(self.go("invoice_detail",invoice_id=draft.pk),"Satır Toplamı")
