import json
from datetime import date
from io import BytesIO

from django.contrib.auth.models import Group, User
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from attendance.salary_security import SalaryPasswordGateMiddleware as SalaryGate
from core.business_history_models import BusinessChange
from core.models import Musteri, Order, OrderEvent, UrunKod
from product_cards.models import ShowroomDraft
from product_cards.invoice_models import StandaloneInvoice


class OperationHistoryTests(TestCase):
    def setUp(self):
        self.boss = User.objects.create_user("audit-boss", password="synthetic-password")
        self.boss.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.client.force_login(self.boss)
        self.customer = Musteri.objects.create(ad="Örnek müşteri")
        self.product = UrunKod.objects.create(kod="AUD-2026")
        self.order = Order.objects.create(siparis_numarasi="AUD-ORDER", musteri=self.customer,
            siparis_tipi="OZEL", teslim_tarihi=date(2027, 1, 12), adet=1)

    def folio_post(self, amount="100", price="225"):
        return self.client.post(reverse("showroom_draft_autosave"), json.dumps({
            "customer_id": self.customer.pk, "currency": "TRY",
            "items": [{"urun_kodu": self.product.kod, "anlasilan_fiyat": price,
                "satirlar": [{"renk": "Siyah", "bedenler": ["38"], "adet": 1, "aciklama": "SECRET-NOTE"}]}],
            "payments": [{"entry_type": "COLLECTION", "method": "CASH", "amount": amount,
                          "payment_date": "2026-12-23", "note": "SECRET-PAYMENT-NOTE"}],
        }), content_type="application/json", secure=True)

    def test_real_folio_endpoint_unchanged_saves_no_false_delete_and_grouped_edits(self):
        self.assertEqual(self.folio_post().status_code, 200)
        lines = BusinessChange.objects.filter(category__in=["Föy ürün satırı", "Föy tahsilatı / ödeme sözü"])
        self.assertEqual(lines.count(), 2)
        group = lines.first().operation_id
        self.assertIsNotNone(group)
        self.assertTrue(lines.filter(operation_id=group).count() == 2)
        before_count = BusinessChange.objects.count()
        self.assertEqual(self.folio_post().status_code, 200)
        self.assertEqual(BusinessChange.objects.count(), before_count)
        self.assertEqual(self.folio_post(amount="145", price="265").status_code, 200)
        self.assertEqual(lines.count(), 4)
        payment = lines.filter(category="Föy tahsilatı / ödeme sözü").first()
        self.assertEqual(payment.action, "edited")
        self.assertIn({"label": "Tutar", "before":"100,00", "after":"145,00"}, payment.fields)
        self.assertNotIn("SECRET", str(list(lines.values_list("fields", flat=True))))
        page = self.client.get(reverse("business_history"), {"operation": str(payment.operation_id)}, secure=True)
        self.assertContains(page, "Aynı işlem grubuna bağlı kayıtlar")
        self.assertContains(page, "145,00")
        self.assertContains(page, "265,00")
        self.assertNotContains(page, "SECRET-PAYMENT-NOTE")
        draft = ShowroomDraft.objects.get(created_by=self.boss)
        self.assertNotContains(page, reverse("showroom_detail_page", args=[draft.pk]))
        self.assertEqual(self.client.post(reverse("showroom_draft_action"), json.dumps({"action":"save_draft","draft_id":draft.pk}),
            content_type="application/json", secure=True).status_code, 200)
        page = self.client.get(reverse("business_history"), {"operation": str(payment.operation_id)}, secure=True)
        detail_url = reverse("showroom_detail_page", args=[draft.pk])
        self.assertContains(page, detail_url)
        self.assertEqual(self.client.get(detail_url, secure=True).status_code, 200)

    def test_real_standalone_invoice_create_replacement_and_export(self):
        url = reverse("standalone_invoice_create")
        data = {"customer": self.customer.pk, "currency": "TRY", "invoice_date": "2026-12-23",
                "description": "=PRIVATE-NOTE", "quantity": "1", "unit": "Adet", "unit_price": "200",
                "vat_rate": "10", "order_id": ""}
        self.assertEqual(self.client.post(url, data, secure=True).status_code, 302)
        invoice = StandaloneInvoice.objects.get()
        lines = BusinessChange.objects.filter(category="Fatura kalemi")
        self.assertEqual(lines.count(), 1)
        self.assertEqual(lines.first().action, "added")
        self.assertEqual(self.client.post(reverse("standalone_invoice_edit", args=[invoice.pk]), data, secure=True).status_code, 302)
        self.assertEqual(lines.count(), 1)
        data["unit_price"] = "300"
        self.assertEqual(self.client.post(reverse("standalone_invoice_edit", args=[invoice.pk]), data, secure=True).status_code, 302)
        self.assertEqual(lines.count(), 2)
        self.assertIn({"label":"Birim fiyat", "before":"200,00", "after":"300,00"}, lines.first().fields)
        BusinessChange.objects.create(actor=self.boss.username, category="Fatura kalemi", action="added",
            record_ref="=HYPERLINK(1)", record_label="Synthetic", fields=[{"label": "=1+1", "after": "@example"}])
        result = self.client.get(reverse("business_history"), {"actor":self.boss.username, "category":"Fatura kalemi", "export":"xlsx"}, secure=True)
        self.assertEqual(result.status_code, 200)
        workbook = load_workbook(BytesIO(result.content), read_only=True)
        cells = list(workbook.active.iter_rows())
        self.assertIn("=HYPERLINK(1)", [c.value for row in cells for c in row])
        self.assertFalse(any(c.data_type == "f" for row in cells for c in row))
        self.assertNotIn("PRIVATE-NOTE", str([c.value for row in cells for c in row]))

    def test_finance_event_real_route_added_and_deleted_amount_preserved(self):
        self.assertEqual(self.client.post(reverse("add_order_finance_movement", args=[self.order.pk]),
            {"movement_type":"EK_MALIYET", "currency":"TRY", "amount":"125.50", "note":"PRIVATE-NOTE"}, secure=True).status_code, 302)
        event = OrderEvent.objects.get(order=self.order, stage="finans_hareketi")
        row = BusinessChange.objects.get(category="Sipariş finans hareketi")
        self.assertIn({"label":"Tutar", "after":"125,50"}, row.fields)
        self.assertEqual(self.client.post(reverse("delete_order_finance_movement", args=[self.order.pk, event.pk]), secure=True).status_code, 302)
        deleted = BusinessChange.objects.filter(category=row.category).first()
        self.assertEqual(deleted.action, "deleted")
        self.assertEqual(deleted.fields, row.fields)
        self.assertNotIn("PRIVATE-NOTE", str(deleted.fields))

    def test_salary_payment_void_and_no_general_history_leak(self):
        worker = User.objects.create_user("worker-aud")
        session = self.client.session
        session[SalaryGate.VERIFIED_SESSION_KEY] = self.boss.pk
        session[SalaryGate.ACTIVITY_KEY] = timezone.now().timestamp()
        session.save()
        form = {"year":"2026", "month":"12", "user_id":str(worker.pk),
                "action":"payment", "amount":"4578.33", "method":"cash", "kind":"payment", "paid_on":"2026-12-23"}
        self.assertEqual(self.client.post(reverse("salary_action"), form, secure=True).status_code,302)
        from attendance.models import SalaryTransaction
        tx = SalaryTransaction.objects.get(period__user=worker)
        salary = BusinessChange.objects.get(category="Maaş / avans ödemesi")
        self.assertIn({"label":"Tutar (TL)", "after":"4578,33"}, salary.fields)
        general = self.client.get(reverse("business_history"), {"q":"4578,33"}, secure=True)
        self.assertNotContains(general, "worker-aud")
        self.assertEqual(self.client.get(reverse("business_history_payroll"), secure=True).status_code,302)
        gate = reverse("salary_password_gate")
        self.assertEqual(self.client.post(gate, {"password":"synthetic-password"}, secure=True).status_code,302)
        self.assertContains(self.client.get(reverse("business_history_payroll"), secure=True), "4578,33")
        form.update(action="void", transaction_id=str(tx.pk))
        self.assertEqual(self.client.post(reverse("salary_action"), form, secure=True).status_code,302)
        self.assertEqual(BusinessChange.objects.filter(category=salary.category).first().action, "edited")
        self.assertEqual(BusinessChange.objects.filter(category=salary.category).count(),2)

    def test_current_cash_drawer_submission_and_duplicate_guard(self):
        from uuid import uuid4
        from core.models import CashEntry
        session = self.client.session
        session[SalaryGate.VERIFIED_SESSION_KEY] = self.boss.pk
        session[SalaryGate.ACTIVITY_KEY] = timezone.now().timestamp()
        session.save()
        url = reverse("cash_page") + "?defter=WHOLESALE&kasa=TRY"
        data = {"cashbook": "WHOLESALE", "currency": "TRY", "date":"2026-12-23",
                "direction":"OUT", "amount":"35.75", "description":"PRIVATE-CASH-NOTE",
                "submission_key":str(uuid4())}
        for _ in range(2):
            self.assertEqual(self.client.post(url,data,secure=True).status_code,302)
        self.assertEqual(CashEntry.objects.count(),1)
        change = BusinessChange.objects.get(category="Kasa hareketi")
        self.assertIn({"label":"Kasa hareketinin net etkisi","after":"-35,75 TRY"},change.fields)
        self.assertNotIn("PRIVATE-CASH-NOTE",str(change.fields))
        page = self.client.get(reverse("business_history"),{"category":"Kasa hareketi"},secure=True)
        self.assertContains(page,"Kasa hareketinin net etkisi")
        self.assertContains(page,"defter=WHOLESALE")

    def test_old_runtime_insert_works_during_additive_rolling_migration(self):
        from django.db import connection
        # A predecessor instance still writes only original columns after migration.
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO core_businesschange (created_at, actor, preview_actor, category, record_ref, record_label, action, fields) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                [timezone.now(), "old-runtime", "", "Sipariş", "LEGACY-123", "Legacy record", "added", "[]"],
            )
        old = BusinessChange.objects.get(actor="old-runtime")
        self.assertIsNone(old.operation_id)
        self.assertIsNone(old.target_model)
        self.assertIsNone(old.target_id)
        self.assertContains(self.client.get(reverse("business_history"), {"q": "LEGACY-123"}, secure=True), "Legacy record")
