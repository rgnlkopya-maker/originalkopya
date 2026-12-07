from datetime import date
from types import SimpleNamespace
from time import time

from django.contrib.auth.models import Group, User
from django.http import HttpResponse
from django.test import RequestFactory, TestCase
from django.urls import reverse

from app_settings.models import UserAccess
from attendance.models import AttendanceDevice
from product_cards.invoice_models import InvoiceDraft, ParasutInvoiceTransfer
from product_cards.models import Material, Warehouse

from .business_history import BusinessHistoryMiddleware, SPECS
from .business_history_models import BusinessChange
from .instrument_models import InstrumentMovement, NegotiableInstrument
from .models import Musteri


class ExpandedHistoryTest(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("patron_ornek")
        self.owner.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.user = User.objects.create_user("personel_ornek")
        self.user.groups.add(Group.objects.get_or_create(name="personel")[0])
        self.client.force_login(self.owner)

    def run_action(self, route, fn, status=200):
        request = RequestFactory().post("/ornek/")
        request.user = self.owner
        request.resolver_match = SimpleNamespace(url_name=route, kwargs={})
        return BusinessHistoryMiddleware(lambda _: (fn(), HttpResponse(status=status))[1])(request)

    def test_administered_accounts_roles_and_password_no_credential_data(self):
        self.client.post(reverse("user_management"), {
            "action": "create_user", "username": "yeni_kullanici", "password": "SYNTHETIC-NEW-A",
            "role": "personel", "phone_number": "SYNTHETIC-CONTACT",
        }, secure=True)
        target = User.objects.get(username="yeni_kullanici")
        self.client.post(reverse("user_management"), {
            "action": "reset_password", "user_id": target.pk, "new_password": "SYNTHETIC-NEW-B",
        }, secure=True)
        target.refresh_from_db()
        self.assertTrue(target.check_password("SYNTHETIC-NEW-B"))
        changes = list(BusinessChange.objects.filter(category="Personel hesabı").order_by("id"))
        self.assertEqual([c.action for c in changes], ["added", "edited", "edited"])
        self.assertEqual(changes[1].fields[0]["after"], "Personel")
        self.assertEqual(changes[2].fields, [{"label": "Giriş şifresi", "private": True}])
        self.assertNotIn(target.password, str([c.fields for c in changes]))
        self.assertNotIn("SYNTHETIC", str([c.fields for c in changes]))
        def unchanged_role():
            roles = list(target.groups.all())
            target.groups.clear()
            target.groups.add(*roles)
        self.run_action("employee_detail", unchanged_role)
        self.assertEqual(BusinessChange.objects.count(), 3)
        self.client.post(reverse("employee_detail", args=[target.pk]), {"action": "mark_departed"}, secure=True)
        self.assertEqual(BusinessChange.objects.first().fields[0]["after"], "Pasif")
        # A historical GalleryUploadJob table is not in the test migration chain;
        # exercise the actual deletion hook separately rather than patch that schema.
        from django.db.models.signals import pre_delete
        self.run_action("user_management", lambda: pre_delete.send(sender=User, instance=target, using="default", origin=target))
        self.assertEqual(BusinessChange.objects.first().action, "deleted")
        self.assertIn("yeni_kullanici", BusinessChange.objects.first().record_label)

    def test_permission_changes_are_named_and_defaults_not_double_counted(self):
        access, _ = UserAccess.objects.get_or_create(user=self.user)
        def update():
            access.feature_permissions = {"orders.delete": True}
            access.data_scope = {"orders": "active_only"}
            access.save(update_fields=["feature_permissions", "data_scope"])
        self.run_action("employee_detail", update)
        entry = BusinessChange.objects.get()
        self.assertEqual(entry.category, "Personel yetkisi")
        self.assertEqual([field["after"] for field in entry.fields], ["Açık", "Yalnızca aktif olanlar"])
        self.assertIn("Sipariş Sil", entry.fields[0]["label"])

    def test_manual_attendance_actual_endpoint_shows_old_and_new_local_times(self):
        from attendance.attendance_security import AttendancePasswordGateMiddleware
        session = self.client.session
        session[AttendancePasswordGateMiddleware.VERIFIED_SESSION_KEY] = self.owner.pk
        session[AttendancePasswordGateMiddleware.VERIFIED_UNTIL_KEY] = time() + 300
        session.save()
        url = reverse("attendance_edit_record")
        data = {"user_id": self.user.pk, "work_date": "2026-12-04", "check_in": "08:30", "check_out": "18:00"}
        self.assertEqual(self.client.post(url, data, secure=True).status_code, 200)
        data["check_out"] = "19:00"
        response = self.client.post(url, data, secure=True)
        self.assertEqual(response.status_code, 200)
        actual = BusinessChange.objects.filter(category="Puantaj düzeltmesi").first()
        self.assertEqual(actual.fields, [{"label": "Çıkış saati", "before": "04.12.2026 18:00", "after": "04.12.2026 19:00"}])
        self.assertEqual(BusinessChange.objects.count(), 2)
        self.client.post(url, data, secure=True)
        self.assertEqual(BusinessChange.objects.count(), 2)
        self.assertContains(self.client.get(reverse("business_history"), {"category": "Puantaj düzeltmesi"}, secure=True), "19:00")

    def test_device_actions_without_token_and_no_unrelated_device_event(self):
        device = AttendanceDevice.objects.create(user=self.user, token_hash="SYNTHETIC-DEVICE")
        self.run_action("attendance_punch", lambda: device.save())
        self.assertFalse(BusinessChange.objects.exists())
        self.assertEqual(self.client.post(reverse("attendance_approve_device", args=[self.user.pk]), secure=True).status_code, 302)
        self.assertEqual(self.client.post(reverse("attendance_reset_device", args=[self.user.pk]), secure=True).status_code, 302)
        self.assertEqual(list(BusinessChange.objects.order_by("pk").values_list("action", flat=True)), ["edited", "deleted"])
        self.assertNotIn("SYNTHETIC-DEVICE", str(list(BusinessChange.objects.values_list("fields", flat=True))))

    def test_invoice_transfer_logs_only_confirmed_success_and_no_external_identifiers(self):
        invoice = InvoiceDraft.objects.create(customer=Musteri.objects.create(ad="Örnek"), invoice_date=date(2026,12,4), created_by=self.owner)
        transfer = ParasutInvoiceTransfer.objects.create(invoice=invoice)
        def set_status(status):
            transfer.status = status
            transfer.external_invoice_id = "SYNTHETIC-EXT"
            transfer.save()
        self.run_action("invoice_parasut_send", lambda: set_status("SENDING"))
        self.run_action("invoice_parasut_send", lambda: set_status("UNKNOWN"), 400)
        transfer.refresh_from_db()
        self.assertEqual(transfer.status, "UNKNOWN")
        self.assertFalse(BusinessChange.objects.exists())
        self.run_action("invoice_parasut_send", lambda: set_status("SENT"))
        self.run_action("invoice_parasut_send", lambda: set_status("SENT"))
        row = BusinessChange.objects.get()
        self.assertEqual(row.category, "Fatura aktarımı")
        self.assertIn("Paraşüt", row.record_label)
        self.assertNotIn("SYNTHETIC", str(row.fields))
        self.run_action("invoice_delete_empty", lambda: transfer.delete())
        self.run_action("invoice_delete_empty", lambda: invoice.delete())
        self.assertEqual(BusinessChange.objects.first().category, "Fatura taslağı")
        self.assertEqual(BusinessChange.objects.first().action, "deleted")

    def test_stock_adjustment_records_once_and_excludes_free_text(self):
        warehouse = Warehouse.objects.create(kod="AUD-01", ad="Örnek depo")
        material = Material.objects.create(kod="AUD-K", ad="Örnek kumaş")
        url = reverse("inventory_add_material_movement", args=[warehouse.kod])
        data = {"material_id": material.pk, "movement_type": "GIRIS", "quantity": "12", "note": "SYNTHETIC-NOTE"}
        self.assertEqual(self.client.post(url, data, secure=True).status_code, 302)
        movement = material.stock_movements.get()
        cancel = reverse("inventory_cancel_material_movement", args=[warehouse.kod, material.pk, movement.pk])
        self.assertEqual(self.client.post(cancel, secure=True).status_code, 302)
        self.assertEqual(self.client.post(cancel, secure=True).status_code, 302)
        rows = list(BusinessChange.objects.filter(category="Malzeme stok hareketi").order_by("pk"))
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1].fields[0]["after"], "Stok hareketi iptal edildi")
        self.assertEqual(rows[0].record_ref, rows[1].record_ref)

    def test_bookkeeping_only_in_moli(self):
        if "InstrumentMovement" not in SPECS:
            return
        document = NegotiableInstrument.objects.create(kind="CHECK", direction="IN", issuer_name="Örnek",
                                                         amount=200, due_date=date(2026,12,9), created_by=self.owner)
        for action in ("BH_IN_MARKED", "BH_IN_UNMARKED", "UNRELATED"):
            self.run_action("instrument_bookkeeping_mark", lambda action=action: InstrumentMovement.objects.create(
                instrument=document, actor=self.owner, action=action, description="SYNTHETIC-NOTE"))
        self.assertEqual([row.fields[0]["after"] for row in BusinessChange.objects.order_by("id")],
                         ["BizimHesap giriş işareti: işlendi", "BizimHesap giriş işareti: geri alındı"])

    def test_outer_failure_suppresses_new_logs_and_rolled_back_savepoint_never_leaks(self):
        from django.db import transaction
        def rollback():
            with transaction.atomic():
                User.objects.create_user("vazgecilen_hesap")
                transaction.set_rollback(True)
        self.run_action("user_management", rollback)
        self.run_action("user_management", lambda: User.objects.create_user("basarisiz_istek"), status=400)
        self.assertFalse(BusinessChange.objects.exists())
