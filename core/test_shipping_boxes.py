from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from attendance.models import AttendanceRecord
from app_settings.models import UserAccess
from core.models import Musteri, Order, OrderEvent, ShippingBox, ShippingBoxItem, UserProfile


class ShippingBoxTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = datetime(2026, 12, 7, 8, 30, tzinfo=timezone.utc)
        User = get_user_model()
        cls.owner = User.objects.create_user("synthetic-owner", pk=100)
        cls.owner.groups.add(Group.objects.create(name="patron"))
        cls.shipper = User.objects.create_user("synthetic-shipper", pk=101)
        cls.sewer = User.objects.create_user("synthetic-sewer", pk=102)
        for user, role in [(cls.shipper, "sevkiyat"), (cls.sewer, "dikim")]:
            UserProfile.objects.update_or_create(user=user, defaults={"gorev": role})
            AttendanceRecord.objects.create(user=user, work_date=cls.now.date(), check_in=cls.now - timedelta(hours=1))
        customer = Musteri.objects.create(ad="Örnek Müşteri")
        with patch("core.signals_qr.ensure_order_qr"):
            cls.order = Order.objects.create(musteri=customer, siparis_tipi="SERI", urun_kodu="MODEL-1", renk="Krem", beden="42", adet=3)
            cls.other = Order.objects.create(musteri=customer, siparis_tipi="SERI", urun_kodu="MODEL-2", adet=1)

    def setUp(self):
        clock = patch("django.utils.timezone.now", return_value=self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.client.force_login(self.owner)

    def pick(self, order, **data):
        return self.client.post(reverse("shipping_box_pick", args=[order.pk]), data)

    def test_full_flow_and_sevkiyat_unchanged(self):
        detail = reverse("order_detail", args=[self.order.pk])
        index = reverse("shipping_box_list")
        before = self.order.sevkiyat_durum
        self.assertContains(self.client.get(detail), "📦 Kolide")
        self.assertContains(self.client.get(detail), f'href="{index}"')
        self.assertEqual(self.pick(self.order, box="new", number="  7  ").status_code, 302)
        box = ShippingBox.objects.get()
        self.assertEqual(box.number, "7")
        self.assertContains(self.client.get(detail), "Koli 7")
        self.assertEqual(self.pick(self.order, box="new").status_code, 409)
        self.assertEqual(ShippingBox.objects.count(), 1)
        self.assertContains(self.client.get(reverse("shipping_box_pick", args=[self.other.pk])), "Koli 7")
        self.assertEqual(self.pick(self.other, box=str(box.pk)).status_code, 302)
        page = reverse("shipping_box_detail", args=[box.pk])
        self.assertContains(self.client.get(page), "MODEL-1")
        self.assertContains(self.client.get(page), "MODEL-2")
        self.assertContains(self.client.get(page), "Krem")
        self.assertContains(self.client.get(page), ">3</td>")
        close = reverse("shipping_box_close", args=[box.pk])
        self.assertEqual(self.client.get(close).status_code, 405)
        self.assertRedirects(self.client.post(close), page, fetch_redirect_response=False)
        self.assertNotIn(box, self.client.get(index).context["boxes"])
        self.assertContains(self.client.get(index, {"durum": "kapali"}), "Koli 7")
        self.assertNotContains(self.client.get(page), "Koliyi Kapat")
        self.assertEqual(self.pick(self.other, box="new", previous=str(box.pk)).status_code, 409)
        self.order.refresh_from_db()
        self.assertEqual(self.order.sevkiyat_durum, before)
        self.assertFalse(self.order.events.filter(stage="sevkiyat_durum").exists())

    def test_optional_number_and_open_only_even_with_stale_selection(self):
        self.assertEqual(self.pick(self.order, box="new").status_code, 302)
        box = ShippingBox.objects.get()
        self.assertEqual(box.number, "")
        self.assertEqual(box.display_name, f"Koli #{box.pk}")
        self.client.post(reverse("shipping_box_close", args=[box.pk]))
        self.assertNotIn(box, self.client.get(reverse("shipping_box_pick", args=[self.other.pk])).context["boxes"])
        self.assertEqual(self.pick(self.other, box=str(box.pk)).status_code, 409)
        self.assertFalse(ShippingBoxItem.objects.filter(order=self.other).exists())

    def test_worker_permissions_and_shipped_order_lock(self):
        self.client.force_login(self.shipper)
        self.assertContains(self.client.get(reverse("order_detail", args=[self.order.pk])), "📦 Kolide")
        self.assertEqual(self.pick(self.order, box="new").status_code, 302)
        box = ShippingBox.objects.get()
        self.client.force_login(self.sewer)
        self.assertNotContains(self.client.get(reverse("order_detail", args=[self.order.pk])), "Koli Değiştir")
        self.assertEqual(self.client.get(reverse("shipping_box_list")).status_code, 403)
        self.assertEqual(self.pick(self.other, box=str(box.pk)).status_code, 403)
        self.client.force_login(self.owner)
        OrderEvent.objects.create(order=self.other, user="synthetic-owner", stage="sevkiyat_durum", value="gonderildi")
        self.assertEqual(self.pick(self.other, box=str(box.pk)).status_code, 409)

    def test_restricted_scope_does_not_expose_mixed_box(self):
        self.assertEqual(self.pick(self.order, box="new").status_code, 302)
        box = ShippingBox.objects.get()
        Order.objects.filter(pk=self.order.pk).update(is_active=False)
        UserAccess.objects.update_or_create(user=self.shipper, defaults={"data_scope": {"orders": "active_only"}})
        self.client.force_login(self.shipper)
        self.assertNotIn(box, self.client.get(reverse("shipping_box_list")).context["boxes"])
        self.assertEqual(self.client.get(reverse("shipping_box_detail", args=[box.pk])).status_code, 404)
        self.assertEqual(self.pick(self.other, box=str(box.pk)).status_code, 409)
