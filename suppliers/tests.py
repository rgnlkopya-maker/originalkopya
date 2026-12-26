from datetime import date
from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from openpyxl import load_workbook
from io import BytesIO
from product_cards.models import Material
from core.business_history_models import BusinessChange
from core.party_balances import supplier_balances
from .models import Supplier, SupplierPurchase, PurchaseInvoice, PurchaseInvoiceCariEvent
from .account import _account_rows, _write_purchase


class SupplierPhaseOneTests(TestCase):
    def setUp(self):
        self.manager = get_user_model().objects.create_user("qa-cari-patron")
        self.manager.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.manager)
        self.supplier = Supplier.objects.create(ad="QA supplier", currency="EUR")
        self.other = Supplier.objects.create(ad="QA supplier other", currency="TRY")
        self.material = Material.objects.create(kod="QA-PACK", ad="Test material", birim="PAKET",
            birim_maliyet=Decimal("12"), birim_maliyet_para_birimi="USD", tedarikci="legacy supplier",
            stok_miktari=Decimal("5"))
        self.day = timezone.localdate()
    def get(self, name, *args, **kwargs):
        return self.client.get(reverse(name,args=args), kwargs, secure=True)
    def post(self, name, *args, **kwargs):
        if name == "purchase_invoice_cari_action" and kwargs.get("action") == "post" and "revision" not in kwargs:
            kwargs["revision"] = self.get("purchase_invoice_detail", *args).context["purchase_revision"]
        return self.client.post(reverse(name,args=args), kwargs, secure=True)
    def invoice(self, supplier=None, **extra):
        supplier = supplier or self.supplier
        response = self.post("purchase_invoice_create", supplier=supplier.pk, currency_shown=supplier.currency,
            number=extra.pop("number","QA-FT1"), invoice_date=self.day.isoformat(),
            **{"lines-TOTAL_FORMS":"1","lines-INITIAL_FORMS":"0","lines-0-material":self.material.pk,
               "lines-0-quantity":"2","lines-0-unit_price":"120","lines-0-vat_rate":"10", **extra})
        return response
    def quick(self, **extra):
        data = dict(material=self.material.pk,date=self.day.isoformat(),quantity="2",unit_price="120",
            currency_shown="EUR",submission_key=str(uuid4()),description="QA purchase",**extra)
        return self.post("supplier_account",self.supplier.pk,**data)
    def test_pages_permission_supplier_create_currency_and_currency_lock(self):
        for name,args in [("invoice_hub",()),("supplier_list",()),("supplier_detail",(self.supplier.pk,)),
                          ("supplier_edit",(self.supplier.pk,)),("supplier_account",(self.supplier.pk,)),
                          ("purchase_invoice_list",()),("purchase_invoice_create",()),("supplier_quick_add",())]:
            with self.subTest(page=name):
                self.assertEqual(self.get(name,*args).status_code,200)
        result=self.post("supplier_quick_add",ad="QA brand new",currency="GBP")
        self.assertEqual(result.status_code,201)
        self.assertEqual(Supplier.objects.get(ad="QA brand new").currency,"GBP")
        response=self.post("supplier_quick_add",ad="qa brand new",currency="USD")
        self.assertEqual(response.status_code,422)
        self.assertEqual(Supplier.objects.filter(name_key="qa brand new").count(),1)
        self.assertEqual(self.post("supplier_quick_add",ad="no currency").status_code,422)
        self.assertEqual(self.invoice().status_code,302)
        result=self.post("supplier_edit", self.supplier.pk, ad=self.supplier.ad,currency="USD",aktif="1")
        self.supplier.refresh_from_db()
        self.assertEqual(self.supplier.currency,"EUR")
        worker=get_user_model().objects.create_user("qa-worker")
        self.client.force_login(worker)
        for name,args in [("supplier_list",()),("supplier_detail",(self.supplier.pk,)),
                          ("supplier_account",(self.supplier.pk,)),("purchase_invoice_create",())]:
            self.assertNotEqual(self.get(name,*args).status_code,200)
    def test_invoice_post_undo_and_delete_no_existing_data_changed(self):
        self.assertContains(self.get("purchase_invoice_create"),'%0')
        self.assertEqual(self.invoice().status_code,302)
        ft=PurchaseInvoice.objects.get()
        self.assertEqual(ft.total,Decimal("264"))
        self.assertEqual(ft.currency,"EUR")
        self.assertEqual(ft.lines.get().material_unit,"Paket")
        self.assertFalse(_account_rows(self.supplier))
        self.assertEqual(self.invoice(number="qa-ft1").status_code,200)
        self.assertEqual(PurchaseInvoice.objects.count(),1)
        self.assertEqual(self.get("purchase_invoice_detail",ft.pk).status_code,200)
        for _ in range(2):
            self.assertEqual(self.post("purchase_invoice_cari_action",ft.pk,action="post",confirm="1").status_code,302)
        self.assertEqual(PurchaseInvoiceCariEvent.objects.filter(invoice=ft).count(),1)
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("264"))
        self.assertEqual(self.post("purchase_invoice_delete",ft.pk,confirm="1").status_code,302)
        ft.refresh_from_db();self.assertIsNone(ft.deleted_at)
        self.assertEqual(self.post("purchase_invoice_cari_action",ft.pk,action="unpost",confirm="1").status_code,302)
        self.assertFalse(_account_rows(self.supplier))
        self.assertEqual(self.post("purchase_invoice_delete",ft.pk,confirm="1").status_code,302)
        ft.refresh_from_db();self.assertIsNotNone(ft.deleted_at)
        self.assertEqual(ft.lines.count(),1)
        self.assertEqual(PurchaseInvoiceCariEvent.objects.filter(invoice=ft).count(),2)
        self.material.refresh_from_db()
        self.assertEqual(self.material.birim_maliyet,Decimal("12"))
        self.assertEqual(self.material.birim_maliyet_para_birimi,"USD")
        self.assertEqual(self.material.stok_miktari,Decimal("5"))
        self.assertEqual(self.material.tedarikci,"legacy supplier")
        self.assertTrue(BusinessChange.objects.filter(category="Alış faturası").exists())
        self.assertTrue(BusinessChange.objects.filter(category="Alış faturası kalemi").exists())
    def test_supplier_currency_and_vat_and_different_supplier(self):
        self.assertEqual(self.invoice(number="QA-BAD", **{"lines-0-vat_rate":"15"}).status_code,200)
        self.assertFalse(PurchaseInvoice.objects.exists())
        for rate,total in [("0","240"),("10","264"),("20","288")]:
            self.assertEqual(self.invoice(supplier=self.other,number="FT-"+rate, **{"lines-0-vat_rate":rate}).status_code,302)
            ft=PurchaseInvoice.objects.get(number="FT-"+rate)
            self.assertEqual(ft.currency,"TRY")
            self.assertEqual(ft.total,Decimal(total))
        self.assertEqual(self.invoice(number="FT-0").status_code,302)
        self.assertEqual(PurchaseInvoice.objects.count(),4)
    def test_idempotent_quick_purchase_and_double_ledger_protection(self):
        fields=dict(material=self.material,date=self.day,quantity=Decimal("2"),unit_price=Decimal("120"),currency="EUR",
            total=Decimal("240"),description="",submission_key=uuid4())
        self.assertEqual(_write_purchase(self.supplier,self.manager,fields),"created")
        self.assertEqual(_write_purchase(self.supplier,self.manager,fields),"duplicate")
        self.assertEqual(SupplierPurchase.objects.count(),1)
        self.assertEqual(self.invoice().status_code,302)
        ft=PurchaseInvoice.objects.get()
        self.post("purchase_invoice_cari_action",ft.pk,action="post",confirm="1")
        ft.refresh_from_db();self.assertFalse(ft.cari_posted)
        self.post("purchase_invoice_cari_action",ft.pk,action="post",confirm="1",separate_purchase="1")
        ft.refresh_from_db();self.assertTrue(ft.cari_posted)
        with self.assertRaises(ValueError):
            _write_purchase(self.supplier,self.manager,{**fields,"submission_key":uuid4()})
        self.assertEqual(_write_purchase(self.supplier,self.manager,{**fields,"submission_key":uuid4(),"separate_purchase":True}),"created")
        self.assertEqual(len(_account_rows(self.supplier)),3)
        self.assertContains(self.get("supplier_account",self.supplier.pk),"Alış faturası")
        self.assertContains(self.get("supplier_account",self.supplier.pk,format="print"),"Cari Hesap Hareketleri")
        resp=self.get("supplier_account",self.supplier.pk,format="excel")
        self.assertEqual(resp.status_code,200)
        self.assertEqual(load_workbook(BytesIO(resp.content)).active.max_row,4)
        self.assertEqual(self.get("supplier_account",self.supplier.pk,format="excel",start="2028-01-01",end="2027-01-01").status_code,400)
    def test_quick_purchase_checks_gross_description_only_invoice(self):
        response = self.invoice(**{"lines-0-material": "", "lines-0-description": "Material purchase",
                                  "lines-0-quantity": "1", "lines-0-unit_price": "100", "lines-0-vat_rate": "20"})
        self.assertEqual(response.status_code, 302)
        ft = PurchaseInvoice.objects.get()
        self.assertIsNone(ft.lines.get().material)
        self.assertEqual(ft.total, Decimal("120"))
        self.post("purchase_invoice_cari_action", ft.pk, action="post", confirm="1")
        ft.refresh_from_db()
        self.assertTrue(ft.cari_posted)
        fields = dict(material=self.material, date=self.day, quantity=Decimal("1"), unit_price=Decimal("120"),
                      currency="EUR", total=Decimal("120"), description="", submission_key=uuid4())
        with self.assertRaises(ValueError):
            _write_purchase(self.supplier, self.manager, fields)
        self.assertFalse(SupplierPurchase.objects.exists())
        self.assertEqual(_write_purchase(self.supplier, self.manager, {**fields, "separate_purchase": True}), "created")
        self.assertEqual(len(_account_rows(self.supplier)), 2)

    def test_inactive_material_supplier_and_stale_currency(self):
        self.material.aktif=False;self.material.save()
        self.assertEqual(self.invoice().status_code,200)
        self.assertFalse(PurchaseInvoice.objects.exists())
        self.material.aktif=True;self.material.save()
        self.supplier.aktif=False;self.supplier.save()
        self.assertEqual(self.invoice().status_code,200)
        self.assertFalse(PurchaseInvoice.objects.exists())
        self.assertEqual(self.quick().status_code,403)

    def test_purchase_line_color_persists_without_changing_material_or_totals(self):
        response = self.get("purchase_invoice_create")
        self.assertContains(response, "Açıklama")
        self.assertContains(response, 'name="lines-0-description"')
        self.assertNotContains(response, '.hidden=Boolean(material.value)')
        self.assertEqual(self.invoice(**{"lines-0-description": "Bordo / parlak"}).status_code, 302)
        ft = PurchaseInvoice.objects.get()
        line = ft.lines.get()
        self.assertEqual(line.material_id, self.material.pk)
        self.assertEqual(line.description, "QA-PACK - Test material – Bordo / parlak")
        self.assertEqual(line.material_unit, "Paket")
        self.assertEqual(ft.total, Decimal("264"))
        self.assertContains(self.get("purchase_invoice_detail", ft.pk), "Bordo / parlak")
        self.post("purchase_invoice_cari_action", ft.pk, action="post", confirm="1")
        self.assertContains(self.get("supplier_account", self.supplier.pk), "Bordo / parlak")
        self.assertContains(self.get("supplier_account", self.supplier.pk, format="print"), "Bordo / parlak")
        self.material.refresh_from_db()
        self.assertEqual(self.material.ad, "Test material")
        self.assertEqual(self.material.kod, "QA-PACK")
        self.assertEqual(self.material.stok_miktari, Decimal("5"))
        self.assertEqual(self.material.birim_maliyet, Decimal("12"))

    def test_purchase_line_description_optional_and_validated(self):
        self.assertEqual(self.invoice(**{"lines-0-description": "   "}).status_code, 302)
        self.assertEqual(PurchaseInvoice.objects.get().lines.get().description, str(self.material))
        self.assertEqual(self.invoice(number="QA-SERVICE", **{"lines-0-material": "", "lines-0-description": "Tamir hizmeti"}).status_code, 302)
        self.assertEqual(PurchaseInvoice.objects.get(number="QA-SERVICE").lines.get().description, "Tamir hizmeti")
        response = self.invoice(number="QA-LONG", **{"lines-0-description": "X" * 245})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "en fazla 245 karakter")
        self.assertContains(response, "X" * 245)
        self.assertFalse(PurchaseInvoice.objects.filter(number="QA-LONG").exists())

    def test_purchase_invoice_compact_add_and_currency_column(self):
        page = self.get("purchase_invoice_create")
        self.assertContains(page, '<div class="invoice-party-label">')
        self.assertContains(page, 'class="invoice-party-add"')
        self.assertContains(page, 'data-supplier-select-id="id_supplier"')
        self.assertContains(page, '<th>Birim Fiyat</th><th>Para Birimi</th><th>KDV %</th>')
        self.assertContains(page, 'data-currency="EUR"')
        self.assertContains(page, 'purchase-line-currency')
        self.assertEqual(self.invoice().status_code, 302)
        invoice = PurchaseInvoice.objects.get()
        detail = self.get("purchase_invoice_detail", invoice.pk)
        self.assertContains(detail, '<td class="purchase-line-currency">EUR</td>', html=True)

    def test_purchase_row_total_includes_stored_net_and_vat(self):
        page=self.get("purchase_invoice_create")
        self.assertContains(page,"Satır Toplamı")
        self.assertContains(page,'class="purchase-line-total"')
        self.assertEqual(self.invoice(**{"lines-0-quantity":"100","lines-0-unit_price":"0.29","lines-0-vat_rate":"20"}).status_code,302)
        invoice=PurchaseInvoice.objects.get()
        line=invoice.lines.get()
        self.assertEqual(line.total_with_vat,Decimal("34.80"))
        self.assertEqual(invoice.total,Decimal("34.80"))
        self.assertContains(self.get("purchase_invoice_detail",invoice.pk), "Satır Toplamı")
        with override("tr"):
            self.assertContains(self.get("purchase_invoice_detail",invoice.pk), "34,80")
