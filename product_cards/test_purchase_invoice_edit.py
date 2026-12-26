from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from core.business_history_models import BusinessChange
from core.party_balances import supplier_balances
from product_cards.models import Material
from suppliers.models import PurchaseInvoice, PurchaseInvoiceCariEvent, Supplier, SupplierPurchase


class PurchaseInvoiceEditTests(TestCase):
    def setUp(self):
        self.manager = get_user_model().objects.create_user("qa-purchase-edit")
        self.manager.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.manager)
        self.supplier = Supplier.objects.create(ad="QA supplier edit", currency="EUR")
        self.other = Supplier.objects.create(ad="QA supplier alternate", currency="USD")
        self.material = Material.objects.create(kod="QA-EDIT", ad="Test material", birim="PAKET",
            birim_maliyet=Decimal("12"), birim_maliyet_para_birimi="USD",
            stok_miktari=Decimal("5"))
        self.day = timezone.localdate()

    def _get(self, route, *args, **data):
        return self.client.get(reverse(route, args=args), data, secure=True)

    def _post(self, route, *args, **data):
        if route == "purchase_invoice_cari_action" and data.get("action") == "post" and "revision" not in data:
            data["revision"] = self._get("purchase_invoice_detail", *args).context["purchase_revision"]
        return self.client.post(reverse(route, args=args), data, secure=True)

    def create(self, number="QA-FT-EDIT", **updates):
        data = {"supplier": self.supplier.pk, "currency_shown": "EUR",
                "number": number, "invoice_date": self.day.isoformat(),
                "lines-TOTAL_FORMS": 2, "lines-INITIAL_FORMS": 0,
                "lines-0-material": self.material.pk, "lines-0-description": "Bordo",
                "lines-0-quantity": "2", "lines-0-unit_price": "120", "lines-0-vat_rate": "10",
                "lines-1-material": "", "lines-1-description": "Hizmet",
                "lines-1-quantity": "1", "lines-1-unit_price": "12.50", "lines-1-vat_rate": "0"}
        data.update(updates)
        response = self._post("purchase_invoice_create", **data)
        self.assertEqual(response.status_code, 302)
        return PurchaseInvoice.objects.get(number=number)

    def edit_payload(self, invoice, **updates):
        response = self._get("purchase_invoice_edit", invoice.pk)
        self.assertEqual(response.status_code, 200)
        form = response.context["form"]
        lines = response.context["lines"]
        data = dict(form.initial)
        data["lines-TOTAL_FORMS"] = len(lines.initial)
        data["lines-INITIAL_FORMS"] = len(lines.initial)
        data["invoice_date"] = invoice.invoice_date.isoformat()
        data["due_date"] = "" if invoice.due_date is None else invoice.due_date.isoformat()
        for idx, row in enumerate(lines.initial):
            for k, v in row.items():
                data[f"lines-{idx}-{k}"] = "" if v is None else str(v)
        data.update(updates)
        return data

    def test_edit_from_list_and_detail_retains_invoice_and_line_ids(self):
        invoice = self.create()
        line, removed = list(invoice.lines.all())
        original_created = invoice.created_at
        url = reverse("purchase_invoice_edit", args=[invoice.pk])
        self.assertContains(self._get("purchase_invoice_list"), f'href="{url}"')
        self.assertContains(self._get("purchase_invoice_detail", invoice.pk), f'href="{url}"')
        page = self._get("purchase_invoice_edit", invoice.pk)
        self.assertContains(page, "Alış Faturasını Düzenle")
        self.assertContains(page, "Değişiklikleri Kaydet")
        self.assertEqual(page.context["lines"].initial[0]["description"], "Bordo")
        self.assertEqual(page.context["lines"].initial[0]["vat_rate"], "10")
        payload = self.edit_payload(invoice, number="QA-FT-EDITED", notes="private edit note", **{
            "lines-0-description": "Yeşil",
            "lines-0-quantity": "1", "lines-0-unit_price": "1.0050", "lines-0-vat_rate": "10",
            # Simulate removing one existing row and adding a new one by client controls.
            "lines-1-line_id": "", "lines-1-description": "Yeni hizmet",
            "lines-1-quantity": "3", "lines-1-unit_price": "0.29", "lines-1-vat_rate": "20",
        })
        response = self._post("purchase_invoice_edit", invoice.pk, **payload)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse("purchase_invoice_detail", args=[invoice.pk]))
        invoice.refresh_from_db()
        line.refresh_from_db()
        self.assertEqual(invoice.created_at, original_created)
        self.assertEqual(invoice.created_by_id, self.manager.pk)
        self.assertEqual(invoice.number, "QA-FT-EDITED")
        self.assertEqual(invoice.notes, "private edit note")
        self.assertEqual(invoice.currency, "EUR")
        self.assertFalse(invoice.cari_posted)
        self.assertEqual(PurchaseInvoice.objects.count(), 1)
        self.assertEqual(invoice.lines.count(), 2)
        self.assertFalse(invoice.lines.filter(pk=removed.pk).exists())
        self.assertEqual(line.description, "QA-EDIT - Test material – Yeşil")
        self.assertEqual(line.material_unit, "Paket")
        self.assertEqual(line.net, Decimal("1.01"))
        self.assertEqual(line.vat, Decimal("0.10"))
        # Separate rounded net + VAT, identical to create: 0.87 + 0.17 = 1.04.
        self.assertEqual(invoice.total, Decimal("2.15"))
        self.assertFalse(PurchaseInvoiceCariEvent.objects.filter(invoice=invoice).exists())
        self.assertFalse(SupplierPurchase.objects.exists())
        self.assertFalse(supplier_balances([self.supplier.pk]).get(self.supplier.pk))
        self.material.refresh_from_db()
        self.assertEqual(self.material.stok_miktari, Decimal("5"))
        self.assertEqual(self.material.birim_maliyet, Decimal("12"))
        page=self._get("purchase_invoice_detail", invoice.pk)
        self.assertContains(page, "Yeşil")
        self.assertContains(page, "Yeni hizmet")
        # A replay of the old revision does not apply a second edit or add a duplicate row.
        stale=self._post("purchase_invoice_edit", invoice.pk, **payload)
        self.assertEqual(stale.status_code, 200)
        self.assertContains(stale, "Fatura başka bir işlem sırasında değişti")
        self.assertEqual(invoice.lines.count(), 2)
        # Current history records financial diff, removed line and new line and masks text.
        changes = BusinessChange.objects.filter(category__in=["Alış faturası", "Alış faturası kalemi"])
        self.assertTrue(changes.filter(action="edited", category="Alış faturası").exists())
        self.assertTrue(changes.filter(action="edited", category="Alış faturası kalemi").exists())
        self.assertTrue(changes.filter(action="deleted", category="Alış faturası kalemi").exists())
        logged = list(changes.values_list("fields", flat=True))
        self.assertTrue(any(any(f.get("label") == "Miktar" and "before" in f and "after" in f for f in fields)
                            for fields in logged))
        self.assertNotIn("private edit note", str(logged))
        self.assertNotIn("Yeşil", str(logged))

    def test_posted_and_previously_posted_invoice_cannot_edit(self):
        invoice=self.create()
        payload=self.edit_payload(invoice, number="NO-CHANGE")
        self.assertEqual(self._post("purchase_invoice_cari_action", invoice.pk, action="post", confirm="1").status_code,302)
        self.assertEqual(self._post("purchase_invoice_edit", invoice.pk, **payload).status_code,302)
        self.assertEqual(self._get("purchase_invoice_edit",invoice.pk).status_code,302)
        edit_url=reverse("purchase_invoice_edit",args=[invoice.pk])
        self.assertNotContains(self._get("purchase_invoice_detail",invoice.pk),f'href="{edit_url}"')
        self.assertNotContains(self._get("purchase_invoice_list"),f'href="{edit_url}"')
        invoice.refresh_from_db()
        self.assertEqual(invoice.number,"QA-FT-EDIT")
        self.assertEqual(invoice.total,Decimal("276.50"))
        self._post("purchase_invoice_cari_action", invoice.pk, action="unpost", confirm="1")
        invoice.refresh_from_db()
        self.assertFalse(invoice.cari_posted)
        self.assertEqual(self._get("purchase_invoice_edit",invoice.pk).status_code,302)
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**payload).status_code,302)
        self.assertNotContains(self._get("purchase_invoice_detail",invoice.pk),f'href="{edit_url}"')
        self.assertNotContains(self._get("purchase_invoice_list"),f'href="{edit_url}"')
        self.assertEqual(invoice.cari_events.count(),2)
        invoice.refresh_from_db()
        self.assertEqual(invoice.number,"QA-FT-EDIT")
        # Re-post is still possible; the existing historical amount is untouched.
        self._post("purchase_invoice_cari_action", invoice.pk, action="post", confirm="1")
        invoice.refresh_from_db()
        self.assertTrue(invoice.cari_posted)

    def test_duplicate_and_cross_invoice_line_id_and_stale_currency_rejected(self):
        invoice=self.create()
        other=self.create("QA-OTHER")
        bad=self.edit_payload(invoice, number="qa-other")
        response=self._post("purchase_invoice_edit",invoice.pk,**bad)
        self.assertContains(response,"aynı numaralı fatura")
        invoice.refresh_from_db()
        self.assertEqual(invoice.number,"QA-FT-EDIT")
        bad=self.edit_payload(invoice, **{"lines-0-line_id": other.lines.first().pk})
        response=self._post("purchase_invoice_edit",invoice.pk,**bad)
        self.assertContains(response, "bu faturaya ait değil")
        bad=self.edit_payload(invoice, currency_shown="TRY")
        response=self._post("purchase_invoice_edit",invoice.pk,**bad)
        self.assertContains(response,"para birimi değişmiş")
        invoice.refresh_from_db()
        self.assertEqual(invoice.currency,"EUR")
        self.assertEqual(invoice.lines.count(),2)
        # Changing supplier uses the selected active supplier's currency; no supplier card edit.
        valid=self.edit_payload(invoice,supplier=self.other.pk,currency_shown="USD")
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**valid).status_code,302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.supplier_id,self.other.pk)
        self.assertEqual(invoice.currency,"USD")
        self.assertEqual(PurchaseInvoice.objects.count(),2)

    def test_retains_old_material_label_and_unit_and_inactive_material(self):
        invoice=self.create()
        row=invoice.lines.first()
        stored=row.description
        self.material.ad="Yeni isim"
        self.material.birim="ADET"
        self.material.aktif=False
        self.material.save(update_fields=["ad","birim","aktif"])
        data=self.edit_payload(invoice,notes="Yalnız başlık")
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**data).status_code,302)
        row.refresh_from_db()
        self.assertEqual(row.description,stored)
        self.assertEqual(row.material_unit,"Paket")
        self.assertEqual(row.net,Decimal("240"))
        # Cannot create a new line using the old inactive material.
        bad=self.edit_payload(invoice,**{"lines-1-material":self.material.pk})
        response=self._post("purchase_invoice_edit",invoice.pk,**bad)
        self.assertEqual(response.status_code,200)
        self.assertEqual(invoice.lines.count(),2)
        row.refresh_from_db()
        self.assertEqual(row.description,stored)

    def test_deleted_forbidden_and_notes_only_audit(self):
        invoice=self.create()
        data=self.edit_payload(invoice,notes="özel not")
        before=BusinessChange.objects.filter(action="edited",category="Alış faturası").count()
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**data).status_code,302)
        rows=BusinessChange.objects.filter(action="edited",category="Alış faturası")
        self.assertEqual(rows.count(),before+1)
        self.assertTrue(any(any(f.get("label") == "Not" and f.get("private") for f in fields)
                            for fields in rows.values_list("fields",flat=True)))
        self.assertNotIn("özel not",str(list(rows.values_list("fields",flat=True))))
        self._post("purchase_invoice_delete",invoice.pk,confirm="1")
        self.assertEqual(self._get("purchase_invoice_edit",invoice.pk).status_code,404)
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**data).status_code,404)
        # Another, active invoice for permission checks.
        active=self.create("QA-ACTIVE")
        active_payload=self.edit_payload(active,number="NO")
        self.client.force_login(get_user_model().objects.create_user("qa-no-access"))
        self.assertNotEqual(self._get("purchase_invoice_edit",active.pk).status_code,200)
        denied = self._post("purchase_invoice_edit",active.pk,**active_payload)
        self.assertIn(denied.status_code, (302, 403))
        if denied.status_code == 302:
            self.assertNotEqual(denied.url, reverse("purchase_invoice_detail", args=[active.pk]))
        active.refresh_from_db()
        self.assertEqual(active.number,"QA-ACTIVE")

    def test_stale_material_label_and_duplicate_line_id_rejected(self):
        invoice=self.create()
        stale=self.edit_payload(invoice)
        line=invoice.lines.first()
        self.material.ad="Değişen malzeme adı"
        self.material.save(update_fields=["ad"])
        response=self._post("purchase_invoice_edit",invoice.pk,**stale)
        self.assertContains(response,"Fatura başka bir işlem sırasında değişti")
        line.refresh_from_db()
        self.assertEqual(line.description,"QA-EDIT - Test material – Bordo")
        current=self.edit_payload(invoice,**{"lines-1-line_id":line.pk})
        response=self._post("purchase_invoice_edit",invoice.pk,**current)
        self.assertContains(response,"Fatura kalemleri değişti")
        self.assertEqual(invoice.lines.count(),2)

    def test_first_post_rejects_stale_detail_and_missing_revision(self):
        invoice = self.create()
        old_page = self._get("purchase_invoice_detail",invoice.pk)
        old_revision = old_page.context["purchase_revision"]
        self.assertContains(old_page, f'name="revision" value="{old_revision}"')
        updated = self.edit_payload(invoice, **{"lines-0-unit_price":"100"})
        self.assertEqual(self._post("purchase_invoice_edit",invoice.pk,**updated).status_code,302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.total,Decimal("232.50"))
        # This old detail's totals have not been reviewed after the correction.
        stale = self._post("purchase_invoice_cari_action",invoice.pk,action="post",confirm="1",
                           revision=old_revision)
        self.assertEqual(stale.status_code,302)
        invoice.refresh_from_db()
        self.assertFalse(invoice.cari_posted)
        self.assertFalse(invoice.cari_events.exists())
        resp = self.client.post(reverse("purchase_invoice_cari_action",args=[invoice.pk]),
                                {"action":"post","confirm":"1"},secure=True)
        self.assertEqual(resp.status_code,302)
        invoice.refresh_from_db()
        self.assertFalse(invoice.cari_posted)
        current = self._get("purchase_invoice_detail",invoice.pk).context["purchase_revision"]
        self.assertNotEqual(current,old_revision)
        self.assertEqual(self._post("purchase_invoice_cari_action",invoice.pk,action="post",confirm="1",
                                   revision=current).status_code,302)
        invoice.refresh_from_db()
        self.assertTrue(invoice.cari_posted)
        self.assertEqual(invoice.cari_events.filter(action="POST").count(),1)
        # Undo and legacy historical re-post still work (there is no edit path).
        self._post("purchase_invoice_cari_action",invoice.pk,action="unpost",confirm="1")
        self.client.post(reverse("purchase_invoice_cari_action",args=[invoice.pk]),
                         {"action":"post","confirm":"1"},secure=True)
        invoice.refresh_from_db()
        self.assertTrue(invoice.cari_posted)
