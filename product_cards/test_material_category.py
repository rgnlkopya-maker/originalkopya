from decimal import Decimal
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, LiveServerTestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from product_cards.models import ExchangeRate, Material


class MaterialCategoryTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user("qa-category-manager")
        user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(user)
        ExchangeRate.objects.create(rate_date=timezone.localdate(), usd_try=Decimal("40"))
        self.url = reverse("material_list")
        self.old = Material.objects.create(kod="QA-OLD-ASTAR", ad="Eski kart", kategori="ASTAR")
        self.other = Material.objects.create(kod="QA-OLD-ACCESSORY", ad="Eski aksesuar", kategori="FERMUAR")

    def test_new_picker_and_legacy_categories(self):
        import re
        response = self.client.get(self.url, secure=True)
        picker = re.search(r'<select id="new-material-kategori"[^>]*>(.*?)</select>', response.content.decode(), re.S).group(1)
        self.assertContains(response, f'action="{self.url}" enctype="multipart/form-data" class="material-create-form"')
        self.assertContains(response, "fetch(form.getAttribute('action')||location.href,")
        self.assertNotIn("ASTAR", picker)
        self.assertNotIn("Fermuar", picker)
        self.assertIn('<option value="FERMUAR">Aksesuar</option>', picker)
        self.assertContains(response, '<option value="ASTAR" selected>Astar (mevcut)</option>', html=True, count=1)
        self.assertEqual(self.old.get_kategori_display(), "Astar")
        self.assertEqual(self.other.get_kategori_display(), "Aksesuar")

    def test_popup_rejects_retired_category_and_accepts_accessory(self):
        data = {"action": "add", "ad": "Test", "kod": "QA-NEW", "birim": "ADET",
                "kullanim_asamasi": "SUSLEME", "birim_maliyet": "5",
                "birim_maliyet_para_birimi": "TRY"}
        r = self.client.post(self.url, {**data,"kategori":"ASTAR"}, secure=True, HTTP_X_MATERIAL_FORM="popup")
        self.assertEqual(r.status_code, 400)
        self.assertIn("kategori", r.json()["errors"])
        self.assertFalse(Material.objects.filter(kod="QA-NEW").exists())
        r = self.client.post(self.url, {**data,"kategori":"FERMUAR"}, secure=True, HTTP_X_MATERIAL_FORM="popup")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(Material.objects.get(kod="QA-NEW").get_kategori_display(), "Aksesuar")

    def test_legacy_edit_preserves_category_and_prevents_assigning_to_another_card(self):
        data = {"action": "update_info", "kategori": "ASTAR", "kullanim_asamasi":"KESIM",
                "kritik_stok":"0", "birim_maliyet":"12", "birim_maliyet_para_birimi":"TRY"}
        self.client.post(self.url, {**data, "id": self.old.pk}, secure=True)
        self.old.refresh_from_db()
        self.assertEqual(self.old.kategori, "ASTAR")
        self.assertEqual(self.old.birim_maliyet, Decimal("12"))
        self.client.post(self.url, {**data, "id": self.other.pk}, secure=True)
        self.other.refresh_from_db()
        self.assertEqual(self.other.kategori, "FERMUAR")
