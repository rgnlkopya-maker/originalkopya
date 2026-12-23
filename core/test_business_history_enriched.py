from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from product_cards.models import Material, ProductCard, ProductMaterial
from core.models import Order, OrderEvent, UrunKod
from core.business_history import BusinessHistoryMiddleware
from core.business_history_models import BusinessChange


class DetailedHistoryTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_user("gecmis_patron")
        self.boss.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.boss)

    def write(self, route, fn, status=200):
        req = RequestFactory().post("/ornek/")
        req.user = self.boss
        req.resolver_match = SimpleNamespace(url_name=route, kwargs={})
        return BusinessHistoryMiddleware(lambda _: (fn(), HttpResponse(status=status))[1])(req)

    def test_existing_catalog_route_creates_single_entry_and_searches_details(self):
        url = reverse("urun_kod_ekle_ajax")
        result = self.client.post(url, {"kod": "AUD-77", "urun_tipi": "BALIK"}, secure=True)
        self.assertLess(result.status_code, 400)
        entry = BusinessChange.objects.get(category="Ürün kodu")
        self.assertEqual(entry.record_ref, "AUD-77")
        self.assertEqual(entry.action, "added")
        self.assertEqual(BusinessChange.objects.filter(category="Ürün kartı / maliyet").count(), 0)
        # Use a fresh, synthetic record to exercise old/new search at the actual page.
        BusinessChange.objects.create(actor="gecmis_patron", category="Ürün kodu",
            record_ref="XYZ", record_label="XYZ model", action="edited",
            fields=[{"label": "Ürün tipi", "before": "Fiyat-042", "after": "Fiyat-125"}])
        response = self.client.get(reverse("business_history"), {"q": "Fiyat-125"}, secure=True)
        self.assertContains(response, "Önceki değer")
        self.assertContains(response, "Yeni değer")
        self.assertContains(response, "Fiyat-042")
        self.assertContains(response, "Fiyat-125")
        self.assertNotContains(response, "AUD-77")

    def test_material_capture_real_old_new_and_private_note(self):
        mat = Material.objects.create(kod="AUD-M", ad="Örnek Malzeme", birim_maliyet=100,
                                      aciklama="PRIVATE-A")
        def update():
            mat.birim_maliyet = Decimal("125")
            mat.aciklama = "PRIVATE-B"
            mat.save(update_fields=["birim_maliyet", "aciklama"])
        self.write("material_list", update)
        entry = BusinessChange.objects.get(category="Malzeme kartı")
        self.assertEqual(entry.record_ref, "AUD-M")
        self.assertIn({"label":"Birim maliyet", "before":"100,0000", "after":"125,0000"}, entry.fields)
        self.assertIn({"label":"Açıklama", "private":True}, entry.fields)
        self.assertNotIn("PRIVATE", str(entry.fields))
        self.write("material_list", update)
        self.assertEqual(BusinessChange.objects.count(), 1)
        self.client.get(reverse("business_history"), secure=True)
        self.assertEqual(BusinessChange.objects.count(), 1)

    def test_recipe_and_manual_list_price(self):
        code = UrunKod.objects.create(kod="AUD-P")
        card = ProductCard.objects.get(urun=code)
        material = Material.objects.create(kod="AUD-X", ad="Malzeme")
        self.write("product_card_detail", lambda: ProductMaterial.objects.create(
            product_card=card, material=material, miktar=2))
        entry = BusinessChange.objects.get(category="Ürün reçetesi")
        self.assertIn("AUD-X", entry.record_label)
        response = self.client.post(reverse("manual_price_list"),
            {"product_id": code.pk, "try_amount": "750"}, secure=True)
        self.assertEqual(response.status_code, 302)
        entry = BusinessChange.objects.get(category="Nakit fiyat listesi")
        self.assertEqual(entry.record_ref, "AUD-P")
        self.assertEqual(entry.fields[0]["after"], "750,00")

    def test_production_events_use_existing_button_label_not_free_text(self):
        order = Order.objects.create(siparis_numarasi="AUD-ORDER", siparis_tipi="OZEL",
            adet=1, teslim_tarihi=date(2026,12,24))
        self.write("order_update", lambda: OrderEvent.objects.create(order=order, user=self.boss.username,
            stage="cikma_etek_dikimi", value="bitti", aciklama="PRIVATE-NOTE"))
        entry = BusinessChange.objects.get(category="Üretim geçmişi kaydı")
        self.assertIn({"label":"İşlem", "after":"Çıkma Etek Dikimi Bitti"}, entry.fields)
        self.assertNotIn("PRIVATE-NOTE", str(entry.fields))
        response = self.client.get(reverse("business_history"), {"category":"Üretim geçmişi kaydı"}, secure=True)
        self.assertContains(response, "Çıkma Etek Dikimi Bitti")

    def test_product_card_cost_and_box_changes_capture(self):
        from core.models import ShippingBox, ShippingBoxItem

        code = UrunKod.objects.create(kod="AUD-C")
        card = ProductCard.objects.get(urun=code)
        card.iscilik_maliyeti = Decimal("150")
        self.write("product_card_detail", lambda: card.save(update_fields=["iscilik_maliyeti"]))
        entry = BusinessChange.objects.get(category="Ürün kartı / maliyet")
        self.assertEqual(entry.fields, [{"label":"İşçilik maliyeti", "before":"0,00", "after":"150,00"}])

        order = Order.objects.create(siparis_numarasi="AUD-BOX", siparis_tipi="OZEL",
            adet=1, teslim_tarihi=date(2026,12,24))
        box = ShippingBox.objects.create(number="Q99")
        self.write("shipping_box_pick", lambda: ShippingBoxItem.objects.create(box=box, order=order))
        row = BusinessChange.objects.get(category="Koli içeriği")
        self.assertEqual(row.record_ref, "AUD-BOX")
        self.assertEqual(row.fields[0]["after"], "Koli Q99")
        self.write("shipping_box_remove_item", lambda: ShippingBoxItem.objects.filter(order=order).delete())
        self.assertEqual(BusinessChange.objects.filter(category="Koli içeriği").first().action, "deleted")
