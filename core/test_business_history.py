from datetime import date

from django.contrib.auth.models import Group, User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from .business_history import BusinessHistoryMiddleware
from .business_history_models import BusinessChange
from .business_history_views import business_history
from .models import Order, OrderEvent


class BusinessHistoryTest(TestCase):
    def setUp(self):
        self.rf = RequestFactory()
        self.boss = User.objects.create_user("patron_ornek")
        self.boss.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.worker = User.objects.create_user("personel_ornek")
        self.manager = User.objects.create_user("mudur_ornek")
        self.manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        self.order = Order.objects.create(
            siparis_numarasi="ORNEK-13", siparis_tipi="OZEL", adet=1,
            qr_code_url="https://example.invalid/ornek", teslim_tarihi=date(2026, 12, 12),
        )

    def write(self, task, status=200, preview=False):
        req = self.rf.post("/order/1/edit/")
        req.user = self.worker
        if preview:
            req.real_user = self.boss
            req.is_user_preview = True

        def view(_):
            task()
            return HttpResponse(status=status)

        return BusinessHistoryMiddleware(view)(req)

    def test_real_before_after_no_change_or_failed_write(self):
        self.write(lambda: self.order.save())
        self.assertFalse(BusinessChange.objects.exists())
        self.order.teslim_tarihi = date(2026, 12, 15)
        self.write(lambda: self.order.save(update_fields=["teslim_tarihi"]), status=400)
        self.assertFalse(BusinessChange.objects.exists())
        self.order.refresh_from_db()
        self.assertEqual(self.order.teslim_tarihi, date(2026, 12, 12))
        self.order.teslim_tarihi = date(2026, 12, 15)
        self.write(lambda: self.order.save(update_fields=["teslim_tarihi"]), preview=True)
        change = BusinessChange.objects.get()
        self.assertEqual(change.actor, "patron_ornek")
        self.assertEqual(change.preview_actor, "personel_ornek")
        self.assertEqual(change.fields, [{"label": "Teslim tarihi", "before": "12.12.2026", "after": "15.12.2026"}])

    def test_deletion_history_outlives_order_and_does_not_duplicate_cascade(self):
        OrderEvent.objects.create(order=self.order, user="ornek", stage="dikim_durum", value="bitti")
        self.write(lambda: self.order.delete())
        change = BusinessChange.objects.get()
        self.assertEqual((change.action, change.record_ref, change.actor), ("deleted", "ORNEK-13", "personel_ornek"))
        self.assertFalse(OrderEvent.objects.exists())

    def test_direct_access(self):
        request = self.rf.get("/yonetim/degisiklik-gecmisi/")
        request.user = self.worker
        self.assertEqual(business_history(request).status_code, 403)

        request = self.rf.get("/yonetim/degisiklik-gecmisi/")
        request.user = self.boss
        request.is_user_preview = True
        self.assertEqual(business_history(request).status_code, 403)

    def test_patron_and_manager_see_page_and_filter(self):
        BusinessChange.objects.create(
            actor="ornek", category="Sipariş", record_label="ORNEK-13 numaralı sipariş",
            record_ref="ORNEK-13", action="edited",
            fields=[{"label": "Teslim tarihi", "before": "12.12.2026", "after": "15.12.2026"}],
        )
        for user in (self.boss, self.manager):
            self.client.force_login(user)
            response = self.client.get(reverse("business_history"), {"q": "ORNEK-13"}, secure=True)
            self.assertContains(response, "Değişiklik Geçmişi")
            self.assertContains(response, "15.12.2026")
            self.assertContains(response, 'href="/yonetim/degisiklik-gecmisi/"')
