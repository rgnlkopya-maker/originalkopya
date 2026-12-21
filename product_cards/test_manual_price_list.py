from decimal import Decimal
from io import BytesIO
from openpyxl import load_workbook
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, RequestFactory, TestCase
from django.urls import reverse

from app_settings.models import UserAccess
from core.models import UrunKod
from .manual_price_views import manual_price_list
from .models import ManualListPrice, PriceListSettings, ProductCard


class ManualPriceListTests(TestCase):
    def setUp(self):
        self.manager = get_user_model().objects.create_superuser("price-manager", password="test-only")
        self.client.force_login(self.manager)
        self.manual = reverse("manual_price_list")
        self.auto = reverse("price_list")
        self.export = reverse("export_manual_price_list_excel")
        PriceListSettings.objects.update_or_create(pk=1, defaults={"usd_try": 40, "eur_try": 50})
        self.product = UrunKod.objects.create(kod="7119")
        self.data = {"product_id": self.product.pk, "try_amount": "12500,50", "usd_amount": "300", "eur_amount": ""}

    def test_tabs_and_new_product_without_cost_card(self):
        with patch("product_cards.price_list_views._ensure_price_rates") as ensure_rates:
            page = self.client.get(self.manual)
            ensure_rates.assert_not_called()
        excel_link = reverse("export_price_list_excel")
        self.assertNotContains(page, 'href="' + excel_link + '"')
        self.assertContains(page, 'aria-label="Excel indir"')
        self.assertContains(page, "7119")
        self.assertContains(page, 'aria-current="page"')
        self.assertContains(page, "Maliyetlere Göre")
        self.assertNotContains(page, "Aylık vade farkı")
        UrunKod.objects.bulk_create([UrunKod(kod="8091")])
        self.assertContains(self.client.get(self.manual), "8091")
        self.assertNotContains(self.client.get(self.manual, {"q": "7119"}), "8091")
        UrunKod.objects.create(kod="PASIF123", aktif=False)
        self.assertNotContains(self.client.get(self.manual), "PASIF123")
        with patch("product_cards.price_list_views._ensure_price_rates"):
            self.assertContains(self.client.get(self.auto), "Manuel Fiyat Listesi")
            self.assertContains(self.client.get(self.auto), "Aylık vade farkı")
            self.assertContains(self.client.get(self.auto), excel_link)

    def test_save_edit_clear_and_no_effect_on_cost_calculation(self):
        code2 = UrunKod.objects.create(kod="8111")
        ManualListPrice.objects.create(product=code2, try_amount=44)
        ProductCard.objects.filter(urun=self.product).update(iscilik_maliyeti=1000)
        settings = PriceListSettings.get_solo()
        settings.profit_rate = 30
        settings.save()
        with patch("product_cards.price_list_views._ensure_price_rates"):
            old = self.client.get(self.auto).context["rows"]
            response = self.client.post(self.manual + "?q=7119", self.data, follow=True)
            self.assertContains(response, 'value="12500,50"')
            value = ManualListPrice.objects.get(product=self.product)
            self.assertEqual(value.try_amount, Decimal("12500.50"))
            self.assertEqual(value.usd_amount, Decimal("312.51"))
            self.assertEqual(value.eur_amount, Decimal("250.01"))
            self.assertContains(self.client.post(self.manual, {**self.data, "try_amount": "14012,50"}, follow=True), 'value="280,25"')
            self.client.post(self.manual, {**self.data, "try_amount": ""})
            value.refresh_from_db()
            self.assertIsNone(value.try_amount)
            self.assertIsNone(value.eur_amount)
            self.assertEqual(self.client.get(self.auto).context["rows"], old)
        self.assertEqual(ManualListPrice.objects.get(product=code2).try_amount, 44)

    def test_invalid_price_does_not_partially_save(self):
        self.client.post(self.manual, self.data)
        for invalid in ["-1", "1e2", "NaN", "1.234,56", "12345678901", "12,345"]:
            with self.subTest(invalid=invalid):
                bad = self.client.post(self.manual, {**self.data, "try_amount": invalid})
                self.assertContains(bad, "Binlik ayırıcı kullanmayın.", status_code=400)
        self.assertEqual(ManualListPrice.objects.get(product=self.product).try_amount, Decimal("12500.50"))

    def test_excel_matches_screen_with_latest_saved_rates(self):
        self.client.post(self.manual, self.data)
        PriceListSettings.objects.filter(pk=1).update(usd_try=50, eur_try=60)
        self.assertContains(self.client.get(self.manual), 'value="250,01"')
        r = self.client.get(self.export, {"q": "7119"})
        self.assertEqual(r.status_code, 200)
        rows = list(load_workbook(BytesIO(r.content)).active.values)
        self.assertEqual(rows, [("Ürün Kodu", "TL", "USD", "EUR"), ("7119", 12500.5, 250.01, 208.34)])

    def test_missing_rate_and_legacy_values(self):
        PriceListSettings.objects.filter(pk=1).update(usd_try=1, eur_try=1)
        older = UrunKod.objects.create(kod="7118")
        ManualListPrice.objects.create(product=older, usd_amount=17)
        self.assertContains(self.client.get(self.manual), 'value="17,00"')
        self.client.post(self.manual, self.data)
        self.assertIsNone(ManualListPrice.objects.get(product=self.product).usd_amount)

    def test_read_edit_and_csrf_permissions(self):
        account = get_user_model().objects.create_user("restricted", password="test-only")
        factory = RequestFactory()
        request = factory.get(self.manual)
        request.user = account
        self.assertEqual(manual_price_list(request).status_code, 403)
        UserAccess.objects.update_or_create(user=account, defaults={
            "can_view_costs": True, "feature_permissions": {"products.price_list_manage": False},
        })
        request = factory.get(self.manual)
        request.user = account
        self.assertContains(manual_price_list(request), "readonly")
        request = factory.post(self.manual, self.data)
        request.user = account
        self.assertEqual(manual_price_list(request).status_code, 403)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.manager)
        self.assertEqual(csrf_client.post(self.manual, self.data).status_code, 403)
