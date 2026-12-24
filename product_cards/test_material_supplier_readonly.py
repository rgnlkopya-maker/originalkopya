from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from product_cards.models import ExchangeRate, Material, MaterialStockMovement, Warehouse


class MaterialSupplierReadonlyTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("synthetic-material-manager")
        user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(user)
        ExchangeRate.objects.create(rate_date=timezone.localdate(), usd_try=Decimal("40.000000"))
        self.warehouse = Warehouse.objects.create(kod="QA-MAT", ad="Test depo")
        self.url = reverse("material_list")
        self.material = Material.objects.create(kod="QA-LEGACY", ad="Örnek eski kart", tedarikci="Eski kayıt tedarikçisi",
                                                birim_maliyet=Decimal("10.0000"), birim_maliyet_para_birimi="TRY")

    def _create(self, kod, currency="USD", **extra):
        return self.client.post(self.url, {"action": "add", "kod": kod, "ad": "Örnek kart",
            "warehouse": self.warehouse.pk, "kategori": "KUMAS", "birim": "M", "kullanim_asamasi": "KESIM",
            "birim_maliyet": "3.0000", "birim_maliyet_para_birimi": currency, **extra}, secure=True)

    def test_create_and_edit_forms_remove_supplier_but_keep_currency_choices_and_legacy_label(self):
        response = self.client.get(self.url, secure=True)
        self.assertContains(response, "Yeni Malzeme Kartı")
        self.assertContains(response, "Eski kayıt tedarikçisi")
        self.assertContains(response, 'name="birim_maliyet_para_birimi"', count=2)
        self.assertContains(response, '<option value="TRY">TL</option>', html=True)
        self.assertContains(response, '<option value="USD">USD</option>', html=True)
        self.assertNotContains(response, 'name="tedarikci"')
        self.assertContains(response, '<legend>Malzeme Bilgileri</legend>', html=True)
        self.assertContains(response, '<legend>Depo ve Stok</legend>', html=True)
        self.assertContains(response, '<legend>Maliyet ve Alış Bilgileri</legend>', html=True)
        for field in ("kod", "ad", "kategori", "kullanim_asamasi", "birim", "warehouse", "renk",
                      "stok_miktari", "kritik_stok", "birim_maliyet", "birim_maliyet_para_birimi",
                      "son_alis_tarihi", "material_image", "aciklama"):
            self.assertContains(response, f'id="new-material-{field}"', count=1)
            self.assertContains(response, f'for="new-material-{field}"', count=1)


    def test_new_card_accepts_currency_independent_of_supplier_and_keeps_opening_stock(self):
        self.assertEqual(self._create("QA-NEW-USD", stok_miktari="5", tedarikci="IGNORED").status_code, 302)
        created = Material.objects.get(kod="QA-NEW-USD")
        self.assertEqual(created.tedarikci, "")
        self.assertEqual(created.birim_maliyet_para_birimi, "USD")
        self.assertEqual(created.birim_maliyet, Decimal("3.0000"))
        self.assertEqual(created.stok_miktari, Decimal("5.000"))
        self.assertTrue(MaterialStockMovement.objects.filter(material=created, movement_type="BASLANGIC").exists())
        self.assertEqual(self._create("QA-NEW-TL", currency="TRY").status_code, 302)
        tl = Material.objects.get(kod="QA-NEW-TL")
        self.assertEqual(tl.tedarikci, "")
        self.assertEqual(tl.birim_maliyet_para_birimi, "TRY")

    def test_edit_and_duplicate_code_upsert_do_not_erase_or_replace_existing_supplier(self):
        base = {"action":"update_info", "id":str(self.material.pk), "kategori":"KUMAS", "kullanim_asamasi":"KESIM",
                "kritik_stok":"0", "birim_maliyet":"7.5000", "birim_maliyet_para_birimi":"USD", "son_alis_tarihi":"", "aciklama":""}
        for data in (base, {**base, "tedarikci":"IGNORED", "birim_maliyet_para_birimi":"TRY"}):
            self.assertEqual(self.client.post(self.url, data, secure=True).status_code, 302)
            self.material.refresh_from_db()
            self.assertEqual(self.material.tedarikci, "Eski kayıt tedarikçisi")
            self.assertEqual(self.material.birim_maliyet_para_birimi, data["birim_maliyet_para_birimi"])
            self.assertEqual(self.material.birim_maliyet, Decimal("7.5000"))
        self.assertEqual(self._create(self.material.kod, tedarikci="IGNORED-UPSERT").status_code, 302)
        self.material.refresh_from_db()
        self.assertEqual(self.material.tedarikci, "Eski kayıt tedarikçisi")
        self.assertEqual(self.material.birim_maliyet_para_birimi, "USD")
