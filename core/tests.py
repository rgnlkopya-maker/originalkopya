from unittest.mock import Mock, patch
from io import BytesIO

from django.test import RequestFactory, TestCase, override_settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from openpyxl import load_workbook

from .models import AuditLog, Musteri, Order, OrderEvent, UrunKod
from .qr import ensure_order_qr


class OrderModelTests(TestCase):
    def test_ozel_siparis_property_uses_database_value(self):
        order = Order(siparis_tipi="OZEL")
        self.assertTrue(order.is_ozel_siparis)

    def test_empty_order_type_can_generate_fallback_number(self):
        order = Order.objects.create(siparis_tipi=None)
        self.assertEqual(order.siparis_numarasi, "SP0001")

    def test_order_uses_product_code_default_type_when_empty(self):
        UrunKod.objects.create(kod="7119", urun_tipi="BALIK")
        order = Order.objects.create(siparis_tipi="SERI", urun_kodu="7119")
        self.assertEqual(order.urun_tipi, "BALIK")

    def test_manual_order_type_overrides_product_code_default(self):
        UrunKod.objects.create(kod="7119", urun_tipi="BALIK")
        order = Order.objects.create(
            siparis_tipi="SERI", urun_kodu="7119", urun_tipi="HELEN"
        )
        self.assertEqual(order.urun_tipi, "HELEN")

    def test_tekli_order_generates_tekli_number(self):
        order = Order.objects.create(siparis_tipi="TEKLI")
        self.assertTrue(order.is_tekli_siparis)
        self.assertEqual(order.siparis_numarasi, "TEKLI0001")


class OrderQrTests(TestCase):
    @override_settings(
        BASE_URL="https://example.test",
        SUPABASE_BUCKET_NAME="custom-order-qr",
    )
    @patch("core.qr.qrcode.make")
    @patch("core.qr.get_supabase")
    def test_qr_uses_order_detail_route_and_configured_bucket(
        self, get_supabase, make_qr
    ):
        bucket = Mock()
        bucket.get_public_url.return_value = "https://cdn.example.test/order.png"
        supabase = Mock()
        supabase.storage.from_.return_value = bucket
        get_supabase.return_value = supabase
        make_qr.return_value.save.side_effect = (
            lambda buffer, format: buffer.write(b"\x89PNG")
        )

        Order.objects.bulk_create([Order(siparis_tipi="OZEL", siparis_numarasi="OZEL0001")])
        order = Order.objects.get(siparis_numarasi="OZEL0001")
        url = ensure_order_qr(order)

        self.assertEqual(url, "https://cdn.example.test/order.png")
        make_qr.assert_called_once_with(
            f"https://example.test/order/{order.pk}/"
        )
        supabase.storage.from_.assert_called_with("custom-order-qr")
        uploaded_bytes = bucket.upload.call_args.args[1]
        self.assertTrue(uploaded_bytes.startswith(b"\x89PNG"))


class MultiOrderCreateTests(TestCase):
    @patch("core.signals_qr.ensure_order_qr")
    def test_multi_order_create_does_not_call_a_second_qr_implementation(
        self, ensure_order_qr
    ):
        user = get_user_model().objects.create_user("manager", password="test")
        patron, _ = Group.objects.get_or_create(name="patron")
        user.groups.add(patron)
        self.client.force_login(user)
        musteri = Musteri.objects.create(ad="Test Müşteri")

        response = self.client.post(
            "/orders/multi-create/",
            {
                "siparis_tipi": "SERI",
                "musteri": str(musteri.pk),
                "urun_kodu": "TEST-01",
                "urun_tipi": "ETEKLI_BALIK",
                "renk_row_0": "BEYAZ",
                "beden_row_0[]": ["38"],
                "adet_row_0": "2",
                "para_birimi": "TRY",
                "maliyet_para_birimi": "TRY",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(Order.objects.count(), 2)
        self.assertFalse(Order.objects.exclude(urun_tipi="ETEKLI_BALIK").exists())
        self.assertEqual(ensure_order_qr.call_count, 2)


class OrderListDescriptionTests(TestCase):
    @patch("core.signals_qr.ensure_order_qr")
    def test_long_description_is_shortened_and_available_in_popover(self, _qr):
        user = get_user_model().objects.create_user("list-user", password="test")
        self.client.force_login(user)
        Order.objects.create(
            siparis_tipi="SERI",
            aciklama="Kutusunda özel etiket kullanılacak",
        )

        response = self.client.get("/")

        self.assertContains(response, "Kutusunda …")
        self.assertContains(response, 'data-bs-title="Açıklama"')
        self.assertContains(response, "Kutusunda özel etiket kullanılacak")


class OrderLabelPrintStatusTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("label-user", password="test")
        self.user.groups.add(Group.objects.get_or_create(name="mudur")[0])
        self.client.force_login(self.user)

    @patch("core.signals_qr.ensure_order_qr")
    def test_opening_label_page_marks_all_selected_orders_as_printed(self, _qr):
        first = Order.objects.create(siparis_tipi="SERI")
        second = Order.objects.create(siparis_tipi="SERI")
        untouched = Order.objects.create(siparis_tipi="SERI")

        response = self.client.get(
            "/orders/label/print/", {"ids": [first.pk, second.pk]}
        )

        self.assertEqual(response.status_code, 200)
        first.refresh_from_db()
        second.refresh_from_db()
        untouched.refresh_from_db()
        self.assertTrue(first.cikti_alindi)
        self.assertTrue(second.cikti_alindi)
        self.assertFalse(untouched.cikti_alindi)
        self.assertFalse(Order.objects.filter(lace_label_printed=True).exists())

    @patch("core.signals_qr.ensure_order_qr")
    def test_lace_print_reuses_exact_label_without_marking_regular_print(self, _qr):
        first = Order.objects.create(siparis_tipi="SERI", urun_kodu="7119")
        second = Order.objects.create(siparis_tipi="SERI", cikti_alindi=True)
        untouched = Order.objects.create(siparis_tipi="SERI")
        params = {"ids": [first.pk, second.pk]}

        lace = self.client.get("/orders/lace-label/print/", params)

        self.assertEqual(lace.status_code, 200)
        self.assertTemplateUsed(lace, "orders/order_label_print.html")
        first.refresh_from_db()
        second.refresh_from_db()
        untouched.refresh_from_db()
        self.assertTrue(first.lace_label_printed)
        self.assertFalse(first.cikti_alindi)
        self.assertTrue(second.lace_label_printed)
        self.assertTrue(second.cikti_alindi)
        self.assertFalse(untouched.lace_label_printed)
        self.assertFalse(untouched.cikti_alindi)
        listing = self.client.get("/")
        self.assertContains(listing, '<span class="label-printed-note">Dantel Etiketi</span>', count=2)
        self.assertContains(listing, '<span class="label-printed-note">Etiket</span>', count=1)
        self.assertContains(listing, 'id="btnLaceLabelPrint"')
        self.assertEqual(lace.content, self.client.get("/orders/label/print/", params).content)

    @patch("core.signals_qr.ensure_order_qr")
    def test_lace_reset_keeps_regular_print_status(self, _qr):
        order = Order.objects.create(siparis_tipi="SERI", cikti_alindi=True, lace_label_printed=True)

        response = self.client.post(f"/order/{order.pk}/reset-print/", {"kind": "lace_label"})

        self.assertEqual(response.status_code, 200)
        order.refresh_from_db()
        self.assertTrue(order.cikti_alindi)
        self.assertFalse(order.lace_label_printed)

    @patch("core.signals_qr.ensure_order_qr")
    def test_lace_print_requires_same_manager_role_as_selection_menu(self, _qr):
        from .views import order_label_print

        order = Order.objects.create(siparis_tipi="SERI")
        request = RequestFactory().get("/orders/lace-label/print/", {"ids": [order.pk]})
        request.user = get_user_model().objects.create_user("label-staff")

        self.assertEqual(order_label_print(request, lace=True).status_code, 403)
        order.refresh_from_db()
        self.assertFalse(order.lace_label_printed)

    @patch("core.signals_qr.ensure_order_qr")
    def test_order_list_shows_printed_note_under_order_number(self, _qr):
        Order.objects.create(siparis_tipi="SERI", cikti_alindi=True)

        response = self.client.get("/")

        self.assertContains(response, '<span class="label-printed-note">Etiket</span>')
        self.assertNotContains(response, '<span class="label-printed-note">Dantel Etiketi</span>')


class DeleteOrderEventTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("patron-test", password="test")
        patron, _ = Group.objects.get_or_create(name="patron")
        self.user.groups.add(patron)
        self.client.force_login(self.user)

    @patch("core.signals_qr.ensure_order_qr")
    def test_deleting_shipped_event_shows_previous_overall_stage(self, _qr):
        order = Order.objects.create(siparis_tipi="SERI", sevkiyat_durum="gonderildi")
        OrderEvent.objects.create(
            order=order,
            user=self.user.username,
            stage="kesim_durum",
            value="bitti",
        )
        OrderEvent.objects.create(
            order=order,
            user=self.user.username,
            stage="dikim_durum",
            value="bitti",
        )
        OrderEvent.objects.create(
            order=order,
            user=self.user.username,
            stage="susleme_durum",
            value="bitti",
        )
        shipped = OrderEvent.objects.create(
            order=order,
            user=self.user.username,
            stage="sevkiyat_durum",
            value="gonderildi",
        )

        response = self.client.post(f"/events/{shipped.id}/delete/")

        self.assertEqual(response.status_code, 302)
        list_response = self.client.get("/")
        self.assertEqual(list_response.context["sevke_count"], 0)
        self.assertEqual(list_response.context["orders"][0].formatted_status, "Süslendi")

        detail_response = self.client.get(f"/order/{order.id}/")
        self.assertEqual(detail_response.context["current_status"], "Süslendi")


class MaterialStageTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("material-user", password="test")
        self.client.force_login(self.user)
        self.order = Order.objects.create(siparis_tipi="SERI")

    @patch("core.signals_qr.ensure_order_qr")
    def test_missing_material_is_saved_with_description_and_becomes_latest_status(self, _qr):
        response = self.client.get(
            f"/orders/{self.order.id}/update/",
            {
                "stage": "malzeme_durum",
                "value": "eksik",
                "aciklama": "İki metre astar eksik",
            },
        )

        self.assertEqual(response.status_code, 200)
        event = OrderEvent.objects.get(order=self.order)
        self.assertEqual(event.stage, "malzeme_durum")
        self.assertEqual(event.value, "eksik")
        self.assertEqual(event.aciklama, "İki metre astar eksik")

        list_response = self.client.get("/")
        self.assertEqual(
            list_response.context["orders"][0].formatted_status,
            "Malzemesi Eksik",
        )

    @patch("core.signals_qr.ensure_order_qr")
    def test_cutting_queue_is_saved_to_history(self, _qr):
        self.client.get(
            f"/orders/{self.order.id}/update/",
            {"stage": "kesim_durum", "value": "siraya_alindi"},
        )

        self.assertTrue(
            OrderEvent.objects.filter(
                order=self.order,
                stage="kesim_durum",
                value="siraya_alindi",
            ).exists()
        )


class OrderExcelExportTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("excel-user", password="test")
        self.client.force_login(self.user)
        self.first = Order.objects.create(
            siparis_tipi="SERI", urun_kodu="7119", renk="BEYAZ", adet=2
        )
        self.second = Order.objects.create(
            siparis_tipi="OZEL", urun_kodu="7170", renk="SİYAH", adet=1
        )

    def workbook_rows(self, response):
        workbook = load_workbook(BytesIO(response.content))
        return list(workbook.active.iter_rows(values_only=True))

    def test_selected_order_export_contains_only_selected_order(self):
        response = self.client.get("/orders/export/excel/", {"ids": self.second.id})

        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        rows = self.workbook_rows(response)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][0], self.second.siparis_numarasi)

    def test_filtered_export_uses_current_list_filter(self):
        response = self.client.get("/orders/export/excel/", {"urun_kodu": "7119"})

        rows = self.workbook_rows(response)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1][2], "7119")


class StockTransferAccessTests(TestCase):
    def setUp(self):
        self.order = Order.objects.create(siparis_tipi="SERI", urun_kodu="7119")
        self.user = get_user_model().objects.create_user(
            "stock-user", password="test-password"
        )

    def test_anonymous_user_is_redirected_to_login(self):
        response = self.client.get(f"/order/{self.order.id}/stok-ekle/")

        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.url)

    def test_regular_user_is_forbidden(self):
        self.client.force_login(self.user)

        response = self.client.get(f"/order/{self.order.id}/stok-ekle/")

        self.assertEqual(response.status_code, 403)

    def test_manager_can_open_stock_transfer(self):
        manager_group, _ = Group.objects.get_or_create(name="mudur")
        self.user.groups.add(manager_group)
        self.client.force_login(self.user)

        response = self.client.get(f"/order/{self.order.id}/stok-ekle/")

        self.assertEqual(response.status_code, 200)


class UserActionAuditTests(TestCase):
    def setUp(self):
        self.employee = get_user_model().objects.create_user(
            "audit-employee", password="safe-test-password"
        )
        self.manager = get_user_model().objects.create_user(
            "audit-manager", password="safe-test-password"
        )
        manager_group, _ = Group.objects.get_or_create(name="mudur")
        self.manager.groups.add(manager_group)

    def test_important_authenticated_action_is_recorded(self):
        self.client.force_login(self.employee)

        self.client.post("/attendance/punch/", {})

        log = AuditLog.objects.filter(user=self.employee).latest("created_at")
        self.assertEqual(log.action, "Puantaj giriş/çıkış işlemi")
        self.assertFalse(log.success)

    def test_password_is_never_stored_in_audit_details(self):
        self.client.post(
            "/login/",
            {"username": self.employee.username, "password": "safe-test-password"},
        )

        log = AuditLog.objects.filter(action="Oturum açma denemesi").latest("created_at")
        self.assertNotIn("safe-test-password", str(log.details))

    def test_regular_employee_cannot_view_audit_history(self):
        self.client.force_login(self.employee)

        response = self.client.get(
            f"/users/{self.employee.id}/islem-kayitlari/"
        )

        self.assertEqual(response.status_code, 403)

    def test_manager_can_view_employee_audit_history(self):
        AuditLog.objects.create(
            user=self.employee,
            username_snapshot=self.employee.username,
            action="Test işlemi",
            method="POST",
            path="/test/",
        )
        self.client.force_login(self.manager)

        response = self.client.get(
            f"/users/{self.employee.id}/islem-kayitlari/"
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Test işlemi")

# Create your tests here.
