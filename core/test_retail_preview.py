import json
from unittest.mock import patch

import qrcode
from datetime import timedelta
from threading import Barrier, Thread
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import close_old_connections
from django.test import Client, RequestFactory, TestCase, TransactionTestCase, override_settings, skipUnlessDBFeature
from django.urls import reverse
from django.utils import timezone

from core.retail_preview import retail_preview
from core.retail_models import RetailActivity, RetailCollection, RetailDress, RetailRecord
from core.models import CashEntry, Musteri


class RetailFixture:
    def setUp(self):
        users = get_user_model().objects
        self.manager = users.create_user("retail-manager")
        self.manager.groups.add(Group.objects.create(name="mudur"))
        self.worker = users.create_user("retail-worker")
        self.url = reverse("retail_preview")
        self.today = timezone.localdate()
        self.client.force_login(self.manager)

    def write(self, client=None, **payload):
        return (client if client is not None else self.client).post(
            self.url, json.dumps(payload), content_type="application/json",
        )

    def base(self, piece="A1", **overrides):
        return dict(action="entry", kind="rent", customer="Örnek", piece=piece,
                    start=self.today.isoformat(), end=(self.today + timedelta(days=2)).isoformat(),
                    total="1000.00", paid="100.00", deposit="300.00", **overrides)


@override_settings(SECURE_SSL_REDIRECT=False)
class RetailTests(RetailFixture, TestCase):
    def test_page_and_role_and_csrf(self):
        self.assertContains(self.client.get(self.url), '<a href="/perakende/"', count=1)
        for label in ("Satışlar", "Kiralamalar", "Takvim"):
            self.assertContains(self.client.get(self.url), label)
        self.assertEqual(self.client.get(self.url+"?data=1").json()["rows"], [])
        self.assertEqual(Client().get(self.url).status_code, 302)
        unauthorized = Client()
        unauthorized.force_login(self.worker)
        self.assertIn(unauthorized.get(self.url+"?data=1").status_code, (302, 403))
        request = RequestFactory().get(self.url + "?data=1")
        request.user = self.worker
        with self.assertRaises(PermissionDenied):
            retail_preview(request)
        guarded = Client(enforce_csrf_checks=True)
        guarded.force_login(self.manager)
        self.assertEqual(self.write(client=guarded, action="dress", tag="A1", model="Lara").status_code, 403)
        self.assertFalse(RetailDress.objects.exists())
        self.assertEqual(self.client.post(self.url, {"customer":"Örnek"}).status_code, 400)

    def test_printable_label_encodes_private_product_calendar(self):
        dress = RetailDress.objects.create(tag="LARA / 38", model="Lara", size="38", created_by=self.manager)
        link = self.url + "?qr=LARA%20%2F%2038"
        with patch("core.retail_preview.qrcode.make", wraps=qrcode.make) as make:
            response = self.client.get(link)
        self.assertContains(response, "data:image/png;base64,")
        self.assertContains(response, dress.tag)
        path = self.url + "?urun=LARA+%2F+38"
        self.assertEqual(response.context["calendar_path"], path)
        make.assert_called_once_with(f"http://testserver{path}")
        self.assertEqual(Client().get(link).status_code, 302)
        self.assertEqual(self.client.get(self.url + "?qr=unknown").status_code, 404)

    def test_persistence_overlap_and_cleaning(self):
        for tag in ("A1","A2","A3"):
            self.assertEqual(self.write(action="dress", tag=tag, model="Lara").status_code, 200)
        self.assertEqual(self.write(action="dress", tag="a1", model="Tekrar").status_code, 409)
        self.assertEqual(self.write(**self.base()).status_code, 200)
        self.assertEqual(self.write(**self.base()).status_code, 409)
        other = Client()
        other.force_login(self.manager)
        self.assertEqual(len(other.get(self.url+"?data=1").json()["rows"]), 1)
        self.assertEqual(self.write(client=other, **self.base("A2")).status_code, 200)
        row = RetailRecord.objects.get(dress__tag="A1")
        future = {**self.base(), "start":(self.today+timedelta(days=10)).isoformat(),
                  "end":(self.today+timedelta(days=11)).isoformat()}
        self.assertEqual(self.write(action="status", pk=row.pk, status="out").status_code, 200)
        self.assertEqual(self.write(action="status", pk=row.pk, status="cleaning").status_code, 200)
        self.assertEqual(self.write(**future).status_code, 409)
        self.assertEqual(self.write(action="refund", pk=row.pk).status_code, 200)
        self.assertEqual(self.write(action="refund", pk=row.pk).status_code, 409)
        self.assertEqual(self.write(action="status", pk=row.pk, status="closed").status_code, 200)
        self.assertEqual(self.write(**future).status_code, 200)
        # Legacy amount-only POST cannot bypass the new linked cari flow.
        self.assertEqual(self.write(action="payment", pk=row.pk, amount="900.00").status_code, 409)
        customer=Musteri.objects.create(ad="Örnek müşteri", currency="TRY")
        payment_url=reverse("retail_collection_detail", args=[row.pk])
        payload={"action":"add", "customer":customer.pk, "method":"CASH", "cashbook":"RETAIL",
                 "date":self.today.isoformat(), "amount":"900.00", "description":"Ödeme", "submission_key":str(uuid4())}
        self.assertEqual(self.client.post(payment_url,payload).status_code,302)
        self.assertEqual(self.client.post(payment_url,{**payload,"amount":"1.00","submission_key":str(uuid4())}).status_code,200)
        row.refresh_from_db()
        self.assertEqual(row.paid,100)  # no rewrite of historical aggregate
        self.assertEqual(RetailCollection.objects.get(record=row).cash_entry.amount,900)
        self.assertEqual(self.client.get(self.url+"?data=1").json()["rows"][0]["paid"],1000)
        self.assertTrue(row.deposit_refunded)
        self.assertEqual(list(RetailActivity.objects.filter(record=row).order_by("pk").values_list("action", flat=True)), ["created","out","cleaning","refund","closed","cari_payment"])

    def test_retry_does_not_duplicate_payment_or_custom_sale(self):
        signup = {**self.base(), "kind":"sale", "piece":"", "model":"Özel dikim", "end":"", "requestKey": str(uuid4())}
        for _ in range(2):
            self.assertEqual(self.write(**signup).status_code, 200)
        row = RetailRecord.objects.get()
        customer=Musteri.objects.create(ad="Örnek müşteri", currency="TRY")
        payment_url=reverse("retail_collection_detail", args=[row.pk])
        payment={"action":"add", "customer":customer.pk, "method":"CASH", "cashbook":"RETAIL",
                 "date":self.today.isoformat(), "amount":"200.00", "submission_key":str(uuid4())}
        for _ in range(2):
            self.assertEqual(self.client.post(payment_url,payment).status_code,302)
        row.refresh_from_db()
        self.assertEqual(row.paid,100)
        self.assertEqual(CashEntry.objects.get().amount,200)
        self.assertEqual(self.client.get(self.url+"?data=1").json()["rows"][0]["paid"],300)
        self.assertEqual(RetailActivity.objects.filter(record=row).count(),2)

    def test_sale_reserves_stock_without_creating_wholesale_order(self):
        from core.models import Order
        count = Order.objects.count()
        self.write(action="dress", tag="A1", model="Lara")
        sale = {**self.base(), "kind":"sale","end":"","deposit":""}
        self.assertEqual(self.write(**sale).status_code,200)
        self.assertEqual(self.write(**self.base()).status_code,409)
        self.assertEqual(Order.objects.count(),count)


@override_settings(SECURE_SSL_REDIRECT=False)
class ConcurrentRetailTests(RetailFixture, TransactionTestCase):
    @skipUnlessDBFeature("has_select_for_update")
    def test_only_one_overlapping_sale_or_rent_can_reserve_the_same_dress(self):
        self.write(action="dress", tag="A1", model="Lara")
        barrier = Barrier(2, timeout=5)
        outcomes = []

        def reserve():
            try:
                c = Client()
                c.force_login(self.manager)
                barrier.wait()
                outcomes.append(self.write(client=c, **self.base()).status_code)
            finally:
                close_old_connections()

        workers = [Thread(target=reserve, daemon=True) for _ in range(2)]
        for w in workers:
            w.start()
        for w in workers:
            w.join(10)
        self.assertEqual(sorted(outcomes), [200,409])
        self.assertEqual(RetailRecord.objects.count(),1)
