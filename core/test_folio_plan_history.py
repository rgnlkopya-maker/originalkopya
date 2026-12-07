import json
from datetime import date
from unittest.mock import patch

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse

from core.business_history_models import BusinessChange
from core.models import Musteri, Order, UrunKod
from planning.models import ShipmentPlan
from product_cards.invoice_models import StandaloneInvoice
from product_cards.models import ProductCard, ShowroomDraft, ShowroomDraftItem
from product_cards.showroom_transfer_views import suspend_order_qr


class FolioPlanHistoryTest(TestCase):
    def setUp(self):
        self.user = User.objects.create_user("patron_folyo_ornek")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.user)
        self.customer = Musteri.objects.create(ad="Örnek cari")
        product = UrunKod.objects.create(kod="GECMIS-FOY", urun_tipi="DIGER")
        self.card = ProductCard.objects.get(urun=product)

    def order(self):
        with suspend_order_qr():
            return Order.objects.create(
                siparis_numarasi="ORNEK-PLAN", siparis_tipi="SERI", musteri=self.customer,
                urun_kodu=self.card.urun.kod, adet=1, satis_fiyati=100,
                para_birimi="TRY", qr_code_url="https://example.invalid/qr",
            )

    def folio(self, status="PENDING", quantity=1):
        folio = ShowroomDraft.objects.create(
            created_by=self.user, status=status, customer=self.customer, delivery_date=date(2027, 1, 22),
        )
        ShowroomDraftItem.objects.create(
            draft=folio, product_card=self.card, color="Taş", size="38", quantity=quantity, unit_price=100,
        )
        return folio

    def folio_action(self, **data):
        return self.client.post(reverse("showroom_draft_action"), json.dumps(data),
                                content_type="application/json", secure=True)

    def folio_rows(self):
        return BusinessChange.objects.filter(category="Sipariş föyü").order_by("id")

    def plan_rows(self):
        return BusinessChange.objects.filter(category="Sevkiyat planı").order_by("id")

    def test_explicit_approval_and_cancel_and_delete_not_automatic_editor_cleanup(self):
        draft = self.folio()
        empty = ShowroomDraft.objects.create(created_by=self.user, status="DRAFT")
        self.assertTrue(self.folio_action(action="open_saved", draft_id=draft.pk).json()["ok"])
        self.assertFalse(ShowroomDraft.objects.filter(pk=empty.pk).exists())
        self.assertEqual(self.folio_rows().count(), 0)
        denied = self.folio_action(action="approve", confirm_approval=False)
        self.assertEqual(denied.status_code, 400)
        self.assertFalse(self.folio_rows().exists())
        self.assertTrue(self.folio_action(action="approve", confirm_approval=True).json()["ok"])
        response = self.client.post(reverse("showroom_toggle_approval", args=[draft.pk]), secure=True)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.folio_action(action="delete_saved", draft_id=draft.pk).json()["ok"])
        self.assertFalse(ShowroomDraft.objects.filter(pk=draft.pk).exists())
        entries = list(self.folio_rows())
        self.assertEqual([row.action for row in entries], ["edited", "edited", "deleted"])
        self.assertEqual([row.fields[0]["after"] for row in entries], ["Onaylandı", "Onay Bekliyor", "Onay Bekliyor"])
        self.assertEqual({row.actor for row in entries}, {self.user.username})

    def test_batches_have_real_counts_and_skip_empty_retry(self):
        folio = self.folio(status="APPROVED", quantity=3)
        url = reverse("showroom_transfer_create", args=[folio.pk])
        with patch("product_cards.showroom_transfer_views.TRANSFER_BATCH_SIZE", 2):
            out = [self.client.post(url, secure=True, HTTP_X_REQUESTED_WITH="XMLHttpRequest").json()
                   for _ in range(3)]
        self.assertEqual([row["created"] for row in out], [2, 1, 0], out)
        self.assertEqual(folio.order_links.count(), 3)
        self.assertEqual([tuple(f["after"] for f in row.fields) for row in self.folio_rows()],
                         [("2", "2", "1"), ("1", "3", "0")])

    def test_shipment_plan_add_move_noop_remove(self):
        order = self.order()
        url = reverse("plan_order_shipment", args=[order.pk])
        for day in ("2027-01-13", "2027-01-14", "2027-01-14"):
            self.assertEqual(self.client.post(url, {"planned_date": day}, secure=True).status_code, 302)
        plan = ShipmentPlan.objects.get(order=order)
        self.assertEqual(self.client.post(reverse("remove_shipment_plan", args=[plan.pk]), secure=True).status_code, 302)
        rows = list(self.plan_rows())
        self.assertEqual([r.action for r in rows], ["added", "edited", "deleted"])
        self.assertEqual(rows[1].fields[0], {"label": "Planlanan gün", "before": "13.01.2027", "after": "14.01.2027"})
        self.assertEqual({r.record_ref for r in rows}, {"ORNEK-PLAN"})

    def test_manual_invoice_bulk_date_move_is_audited_without_duplicate(self):
        order = self.order()
        values = {"customer": self.customer.pk, "currency": "TRY", "invoice_date": "2027-01-13",
                  "description": "Örnek", "quantity": "1", "unit": "Adet", "unit_price": "100",
                  "vat_rate": "10", "order_id": order.pk}
        self.assertEqual(self.client.post(reverse("standalone_invoice_create"), values, secure=True).status_code, 302)
        invoice = StandaloneInvoice.objects.get()
        values["invoice_date"] = "2027-01-14"
        for _ in range(2):
            self.assertEqual(self.client.post(reverse("standalone_invoice_edit", args=[invoice.pk]),
                                              values, secure=True).status_code, 302)
        self.assertEqual(ShipmentPlan.objects.get(order=order).planned_date, date(2027, 1, 14))
        rows = list(self.plan_rows())
        self.assertEqual([r.action for r in rows], ["added", "edited"])
        self.assertEqual(rows[-1].fields[0]["after"], "14.01.2027")

    def test_unapproved_transfer_does_not_log_a_batch(self):
        folio = self.folio(status="PENDING")
        response = self.client.post(reverse("showroom_transfer_create", args=[folio.pk]),
                                    secure=True, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(self.folio_rows().exists())
        self.assertFalse(folio.order_links.exists())
