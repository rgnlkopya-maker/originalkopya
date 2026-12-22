from datetime import timedelta
from io import BytesIO

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from app_settings.models import UserAccess
from app_settings.permission_registry import feature_for_path
from core.models import Order, OrderEvent, ShippingBox, ShippingBoxItem


@override_settings(SECURE_SSL_REDIRECT=False)
class MissingMaterialOrdersTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser("manager")
        cls.missing, cls.resolved, cls.packed, cls.older_box, cls.blank, cls.shipped_box = (
            Order.objects.bulk_create([
                Order(siparis_numarasi=f"SERI{n:04}", urun_kodu=product, siparis_tipi="SERI", renk=color)
                for n, product, color in (
                    (1, "Alpha", "TAŞ"), (2, "Alpha", "TAŞ"), (3, "Box", "MAVİ"),
                    (4, "Older", "MAVİ"), (5, "None", "MAVİ"), (6, "Shipped", "MAVİ"),
                )
            ])
        )
        now = timezone.now()
        cls.marked_at = now - timedelta(hours=1)
        OrderEvent.objects.bulk_create([
            OrderEvent(order=order, stage="malzeme_durum", value="eksik", timestamp=cls.marked_at)
            for order in (cls.missing, cls.resolved, cls.packed, cls.older_box, cls.shipped_box)
        ] + [
            OrderEvent(order=cls.missing, stage="satis_fiyati", value="123", timestamp=now),
            OrderEvent(order=cls.missing, stage="duzenlendi", value="renk", event_type="order_update", timestamp=now),
            OrderEvent(order=cls.resolved, stage="malzeme_durum", value="kesildi", timestamp=cls.marked_at),
            OrderEvent(order=cls.shipped_box, stage="sevkiyat_durum", value="gonderildi",
                       timestamp=cls.marked_at - timedelta(minutes=1)),
        ])
        box = ShippingBox.objects.create(number="QA")
        for order in (cls.packed, cls.older_box, cls.shipped_box):
            item = ShippingBoxItem.objects.create(box=box, order=order)
            if order == cls.older_box:
                ShippingBoxItem.objects.filter(pk=item.pk).update(packed_at=cls.marked_at - timedelta(minutes=1))
            if order == cls.packed:
                ShippingBoxItem.objects.filter(pk=item.pk).update(packed_at=cls.marked_at)

    def setUp(self):
        self.client.force_login(self.manager)
        self.url = reverse("missing_material_orders")

    def assert_orders(self, response, *orders):
        self.assertContains(response, 'id="orderTable"')
        self.assertEqual({order.pk for order in response.context["orders"]}, {order.pk for order in orders})

    def test_menu_scope_matches_displayed_latest_status_and_preserves_regular_list(self):
        normal = self.client.get(reverse("order_list"))
        self.assertContains(normal, f'href="{self.url}"')
        html = normal.content.decode()
        self.assertLess(html.index(">Siparişler</a>"), html.index(">Malzemesi Eksik Siparişler</a>"))
        expected = [order for order in normal.context["orders"]
                    if not getattr(order, "packing_box_label", None)
                    and getattr(order, "formatted_status", None) == "Malzemesi Eksik"]
        self.assertEqual({order.pk for order in expected}, {self.missing.pk, self.older_box.pk, self.shipped_box.pk})
        scoped = self.client.get(self.url)
        self.assertTemplateUsed(scoped, "core/order_list.html")
        self.assert_orders(scoped, *expected)
        self.assertContains(scoped, 'id="searchInput"')
        self.assertContains(scoped, 'class="bi bi-sliders"')

    def test_search_and_filter_narrow_the_fixed_scope_and_refresh_gets_current_data(self):
        self.assert_orders(self.client.get(self.url, {"q": "Alpha", "renk": "TAŞ"}), self.missing)
        self.assert_orders(self.client.get(self.url, {"q": "Alpha", "renk": "MAVİ"}))
        self.assert_orders(self.client.get(self.url, {"status": "Kesildi"}),
                           self.missing, self.older_box, self.shipped_box)
        OrderEvent.objects.bulk_create([
            OrderEvent(order=self.missing, stage="dikim_durum", value="basladi"),
        ])
        self.assert_orders(self.client.get(self.url, {"q": "Alpha"},
                                           headers={"X-Order-List-Refresh": "1"}))

    def test_scoped_excel_and_permission_mapping(self):
        export = reverse("missing_material_orders_excel")
        self.assertEqual(feature_for_path(self.url), feature_for_path(reverse("order_list")))
        self.assertEqual(feature_for_path(export), feature_for_path(reverse("order_excel_export")))
        response = self.client.get(export, {"q": "Alpha"})
        self.assertEqual(response.status_code, 200)
        rows = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertEqual([row[0] for row in rows[1:]], [self.missing.siparis_numarasi])

    def test_direct_entry_uses_the_same_access_rule_as_normal_orders(self):
        staff = get_user_model().objects.create_user("staff")
        UserAccess.objects.update_or_create(user=staff, defaults={"can_view_orders": False})
        # Existing authenticated management role preview, including normal middleware checks.
        session = self.client.session
        session["moli_preview_user_id"] = staff.pk
        session.save()
        self.assertEqual(self.client.get(reverse("order_list")).status_code, 403)
        self.assertEqual(self.client.get(self.url).status_code, 403)
