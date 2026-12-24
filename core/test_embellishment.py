from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from attendance.models import AttendanceRecord
from core.models import Order, OrderEvent, UrunKod, UserProfile
from core.services.embellishment import BODICE_COVERING, EMBELLISHMENT_SUBSTAGES, RESTART
from product_cards.models import Material, MaterialStockMovement, MaterialWarehouseStock, ProductCard, ProductMaterial, Warehouse


class EmbellishmentPanelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.now = datetime(2026, 12, 2, 8, 30, tzinfo=timezone.utc)
        User = get_user_model()
        cls.worker = User.objects.create_user("embellishment-worker")
        cls.helper = User.objects.create_user("embellishment-helper")
        cls.material_user = User.objects.create_user("material-worker", id=10)
        cls.sewing = User.objects.create_user("sewing-worker")
        cls.manager = User.objects.create_user("manager-without-material", id=100)
        cls.manager.groups.add(Group.objects.get_or_create(name="mudur")[0])
        for user, role in [(cls.worker, "susleme"), (cls.helper, "susleme"), (cls.material_user, "sevkiyat"), (cls.sewing, "dikim")]:
            UserProfile.objects.update_or_create(user=user, defaults={"gorev": role})
            AttendanceRecord.objects.create(user=user, work_date=cls.now.date(), check_in=cls.now - timedelta(hours=1))
        with patch("core.signals_qr.ensure_order_qr"):
            cls.order = Order.objects.create(siparis_tipi="SERI", urun_kodu="TESTMODEL", adet=1)
            cls.other = Order.objects.create(siparis_tipi="SERI", urun_kodu="OTHERTEST", adet=1)

    def setUp(self):
        self.clock = patch("django.utils.timezone.now", return_value=self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.client.force_login(self.worker)

    def apply(self, stage, value, order=None, hx=False, **fields):
        headers = {"HTTP_HX_REQUEST": "true"} if hx else {}
        return self.client.post(
            reverse("update_stage", args=[(order or self.order).pk]),
            {"stage": stage, "value": value, **fields},
            **headers,
        )

    def test_controls_and_roles_on_order_detail(self):
        def detail():
            return self.client.get(reverse("order_detail", args=[self.order.pk]))
        page = detail()
        for heading, *_ in EMBELLISHMENT_SUBSTAGES.values():
            self.assertContains(page, heading)
        self.assertContains(page, "Süslemeye Başladım")
        self.assertContains(page, "Nakış ve Fason")
        self.assertNotContains(page, "Ortak İşlemler")
        self.assertNotContains(page, "Malzemesi Kesildi")
        self.assertNotContains(page, 'id="lace-stock-dialog"')
        self.client.force_login(self.sewing)
        page = detail()
        self.assertNotContains(page, "Beden Kaplaması Başladı")
        self.assertContains(page, "Üst Etek Dikimi Başladı")
        self.assertNotContains(page, "Pileye Başladım")
        self.client.force_login(self.material_user)
        self.assertContains(detail(), "Malzemesi Kesildi")
        self.client.force_login(self.manager)
        self.assertNotContains(detail(), "Malzemesi Kesildi")

    def test_sewing_sections_are_collapsed_role_scoped_and_refreshable(self):
        url = reverse("order_detail", args=[self.order.pk])
        self.assertNotContains(self.client.get(url), "data-sewing-section=")
        self.client.force_login(self.sewing)
        page = self.client.get(url)
        for stage in ("dikim_durum", "beden_dikimi", "ust_etek_dikimi", "cikma_etek_dikimi", "aparat_dikimi", "beden_pitpit", "etek_pitpit", "dikim_yardim"):
            with self.subTest(stage=stage):
                self.assertContains(page, f'<details class="embellish-section" data-sewing-section="{stage}">')
        self.assertContains(page, '<summary class="embellish-summary embellish-summary-main">Dikim</summary>')
        self.assertContains(page, '<summary class="embellish-summary">Komple Dikim</summary>')
        self.assertContains(page, '<summary class="embellish-summary">Beden Pıtpıt</summary>')
        self.assertContains(page, '<summary class="embellish-summary">Etek Pıtpıt</summary>')
        self.assertContains(page, ">Çıkma Etek Dikimi</summary>")
        for label in ("Çıkma Etek Dikimi Sırasına Alındı", "Çıkma Etek Dikmeye Başlandı",
                      "Çıkma Etek Dikimi Bitti", "Çıkma Etek Dikimi Beklemeye Alındı",
                      "Çıkma Etek Dikimine Tekrar Başladım"):
            self.assertContains(page, f">{label}</button>")
        self.assertContains(page, ">Yardım Etme</summary>")
        self.assertContains(page, ">Yardım Etmeye Başladım</button>")
        self.assertContains(page, ">Yardım Etmek Bitti</button>")
        self.assertNotContains(page, ">Kısmi Dikim</button>")
        self.assertNotContains(page, "data-embellish-section=")
        response = self.apply("dikim_durum", "basladi", hx=True)
        self.assertContains(response, 'data-sewing-section="dikim_durum"')
        self.assertContains(response, "htmx:beforeSwap")
        self.assertContains(response, "htmx:afterSwap")


    def test_detachable_skirt_latest_status_and_filter_match_production_history(self):
        self.client.force_login(self.sewing)
        stage = "cikma_etek_dikimi"
        self.assertEqual(self.apply(stage, "basladi").status_code, 200)
        self.assertEqual(self.apply(stage, "beklemede", aciklama="Malzeme").status_code, 200)
        self.assertEqual(self.apply(stage, "basladi", aciklama="Tekrar Başladım").status_code, 200)
        self.client.force_login(self.manager)
        label = "Çıkma Etek Dikimine Tekrar Başladım"
        response = self.client.get(reverse("order_list"), {"status": label})
        self.assertEqual(response.status_code, 200)
        rows = list(response.context["orders"])
        self.assertEqual([o.pk for o in rows], [self.order.pk])
        self.assertEqual(rows[0].formatted_status, label)
        self.assertIn(label, response.context["status_options"])
        initial = self.client.get(reverse("order_list"), {"status": "Çıkma Etek Dikmeye Başlandı"})
        self.assertNotIn(self.order.pk, [o.pk for o in initial.context["orders"]])

    def test_pitpit_actions_history_latest_status_filter_and_graph(self):
        from core.services.sewing_rules import PITPIT_STAGES, sewing_panel_labels
        from core.services.order_status import status_label
        from core.team_views import _event_label
        from core.workshop_live_views import LOCAL_STAGES

        for stage, name in PITPIT_STAGES.items():
            with self.subTest(stage=stage):
                self.client.force_login(self.sewing)
                labels = sewing_panel_labels(stage)
                self.assertEqual(LOCAL_STAGES[stage], name)
                self.assertEqual(self.apply(stage, "bitti").status_code, 409)
                self.assertEqual(self.apply(stage, "basladi", aciklama="Tekrar Başladım").status_code, 409)
                for value, note, label in (
                    ("siraya_alindi", "", labels[1]),
                    ("basladi", "", labels[2]),
                    ("beklemede", "Mola", labels[3]),
                    ("basladi", "Tekrar Başladım", labels[4]),
                    ("bitti", "", labels[5]),
                ):
                    self.client.force_login(self.sewing)
                    response = self.apply(stage, value, aciklama=note, hx=True)
                    self.assertContains(response, f">{label}</")
                    event = self.order.events.filter(stage=stage).latest("id")
                    self.assertEqual(status_label(event), label)
                    self.assertEqual(_event_label(stage, value, note), label)
                    self.client.force_login(self.manager)
                    listing = self.client.get(reverse("order_list"), {"status": label, "graph_view": "1"})
                    self.assertEqual(listing.status_code, 200)
                    rows = list(listing.context["orders"])
                    self.assertEqual([order.pk for order in rows], [self.order.pk], label)
                    self.assertEqual(rows[0].formatted_status, label)
                    self.assertIn(label, listing.context["status_options"])
                    bucket = next(item for item in listing.context["graph_data"] if item["key"] == "sewing")
                    self.assertIn(label, [item["label"] for item in bucket["details"]])
                    if note == "Tekrar Başladım":
                        initial = self.client.get(reverse("order_list"), {"status": labels[2]})
                        self.assertNotIn(self.order.pk, [row.pk for row in initial.context["orders"]])
                self.order.refresh_from_db()
                self.assertEqual(self.order.dikim_durum, "bekliyor")

    def test_other_accordions_keep_existing_role_visibility(self):
        url = reverse("order_detail", args=[self.order.pk])
        page = self.client.get(url)
        self.assertContains(page, 'data-embellish-section="susleme_yardim"')
        self.assertContains(page, 'data-production-section="material"')
        self.assertContains(page, 'data-production-section="outsourcing"')
        self.assertContains(page, ">Malzemesi Eksik</button>")
        self.assertNotContains(page, ">Malzemesi Kesildi</button>")
        self.assertNotContains(page, 'data-production-section="cut"')
        self.assertNotContains(page, 'data-production-section="ready_ship"')
        self.client.force_login(self.manager)
        for section in ("material", "cut", "ready_ship", "outsourcing"):
            self.assertContains(self.client.get(url), f'data-production-section="{section}"')
        self.assertContains(self.client.get(url), ">Hazır &amp; Sevkiyat</summary>")

    def test_employee_specific_panel_does_not_change_modelling_role(self):
        url = reverse("order_detail", args=[self.order.pk])
        UserProfile.objects.filter(user__in=[self.material_user, self.sewing]).update(gorev="modelleme")
        self.client.force_login(self.material_user)
        page = self.client.get(url)
        self.assertContains(page, 'data-production-section="material"')
        self.assertContains(page, 'data-production-section="outsourcing"')
        self.assertContains(page, 'data-embellish-section="susleme_yardim"')
        for label in ("Malzemesi Eksik", "Malzemesi Kesildi", "Malzemesi Boyandı", "Dantel Ayır"):
            self.assertContains(page, f">{label}</button>")
        for section in ("cut", "ready_ship"):
            self.assertNotContains(page, f'data-production-section="{section}"')
        self.assertNotContains(page, 'data-sewing-section="dikim_durum"')
        self.client.force_login(self.sewing)
        peer_page = self.client.get(url)
        self.assertContains(peer_page, 'data-production-section="cut"')
        self.assertContains(peer_page, 'data-production-section="ready_ship"')
        self.assertContains(peer_page, 'data-sewing-section="dikim_durum"')

    def test_all_substage_sequences_and_labels(self):
        for stage, labels in EMBELLISHMENT_SUBSTAGES.items():
            with self.subTest(stage=stage):
                self.assertEqual(self.apply(stage, "siraya_alindi").status_code, 200)
                self.assertEqual(self.apply(stage, "bitti").status_code, 409)
                self.assertEqual(self.apply(stage, "basladi", aciklama=RESTART).status_code, 409)
                self.assertEqual(self.apply(stage, "basladi").status_code, 200)
                self.assertEqual(self.apply(stage, "basladi").status_code, 409)
                self.assertEqual(self.apply(stage, "beklemede").status_code, 400)
                self.assertEqual(self.apply(stage, "beklemede", aciklama="Mola").status_code, 200)
                self.assertEqual(self.apply(stage, "basladi").status_code, 409)
                self.assertEqual(self.apply(stage, "bitti").status_code, 409)
                restart = self.apply(stage, "basladi", aciklama=RESTART, hx=True)
                self.assertContains(restart, labels[4])
                self.assertEqual(self.apply(stage, "bitti").status_code, 200)
                self.assertEqual(self.apply(stage, "bitti").status_code, 409)
                order_page = self.client.get(reverse("order_detail", args=[self.order.pk]))
                self.assertEqual(order_page.context["current_status"], labels[5])
                list_page = self.client.get(reverse("order_list"), {"graph_view": "1"})
                row = next(order for order in list_page.context["orders"] if order.pk == self.order.pk)
                self.assertEqual(row.formatted_status, labels[5])
        self.assertFalse(self.order.events.filter(stage="susleme_durum").exists())

    def test_cross_order_lock_and_substage_independence(self):
        self.assertEqual(self.apply("pelerin_montesi", "basladi").status_code, 200)
        self.assertEqual(self.apply("pile_yapimi", "basladi").status_code, 200)
        self.assertEqual(self.apply("pile_yapimi", "bitti").status_code, 200)
        blocked = self.apply("susleme_durum", "basladi", self.other)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["order_id"], self.order.pk)
        self.assertContains(self.apply("susleme_yardim", "basladi", self.other, hx=True), "Pelerin Montesi")
        self.assertEqual(self.apply("pelerin_montesi", "beklemede", aciklama="Ara").status_code, 200)
        self.assertEqual(self.apply("susleme_durum", "basladi", self.other).status_code, 200)
        self.assertEqual(self.apply("pelerin_montesi", "basladi", aciklama=RESTART).status_code, 409)

    def test_main_finish_alone_closes_help_and_consumes_material(self):
        item, _ = UrunKod.objects.get_or_create(kod="TESTMODEL")
        card, _ = ProductCard.objects.get_or_create(urun=item)
        material = Material.objects.create(kod="THREAD", ad="İp", kullanim_asamasi="SUSLEME")
        warehouse = Warehouse.objects.create(kod="MAIN", ad="Test deposu")
        stock = MaterialWarehouseStock.objects.create(material=material, warehouse=warehouse, miktar=10)
        ProductMaterial.objects.create(product_card=card, material=material, miktar=2, kullanim_asamasi="SUSLEME")
        self.assertEqual(self.apply("susleme_durum", "basladi").status_code, 200)
        self.client.force_login(self.helper)
        self.assertEqual(self.apply("susleme_yardim", "bitti").status_code, 409)
        self.assertEqual(self.apply("susleme_yardim", "basladi").status_code, 200)
        self.client.force_login(self.worker)
        self.assertEqual(self.apply("nakis_yapimi", "basladi").status_code, 200)
        self.assertEqual(self.apply("nakis_yapimi", "bitti").status_code, 200)
        self.assertFalse(self.order.events.filter(stage="susleme_yardim", value="bitti").exists())
        stock.refresh_from_db()
        self.assertEqual(stock.miktar, Decimal("10"))
        self.assertEqual(self.apply("susleme_durum", "bitti").status_code, 200)
        self.assertTrue(self.order.events.filter(stage="susleme_yardim", value="bitti").exists())
        stock.refresh_from_db()
        self.assertEqual(stock.miktar, Decimal("8"))

    def test_material_allowlist_enforced_on_lace_selection_and_stock_change(self):
        material = Material.objects.create(kod="LACE", ad="Dantel", kategori="DANTEL")
        warehouse = Warehouse.objects.create(kod="MAIN", ad="Test deposu")
        stock = MaterialWarehouseStock.objects.create(material=material, warehouse=warehouse, miktar=5)
        url = reverse("order_lace_stock_options", args=[self.order.pk])
        payload = {"lace_stock_id": stock.pk, "lace_quantity": "2"}
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.apply("malzeme_durum", "dantel_ayrildi", **payload).status_code, 403)
        self.assertEqual(self.apply("malzeme_durum", "kesildi").status_code, 403)
        stock.refresh_from_db()
        self.assertEqual(stock.miktar, Decimal("5"))
        self.client.force_login(self.material_user)
        self.assertEqual(self.client.get(url).json()["stocks"][0]["id"], stock.pk)
        self.assertEqual(self.apply("malzeme_durum", "kesildi").status_code, 200)
        self.assertEqual(self.apply("malzeme_durum", "dantel_ayrildi", **payload).status_code, 200)
        stock.refresh_from_db()
        self.assertEqual(stock.miktar, Decimal("3"))
        self.assertTrue(MaterialStockMovement.objects.filter(order=self.order, movement_type="DANTEL_AYIR").exists())

    def test_shipped_order_cannot_start_a_substage(self):
        OrderEvent.objects.bulk_create([
            OrderEvent(order=self.order, user=self.manager.username, stage="sevkiyat_durum", value="gonderildi")
        ])
        self.assertEqual(self.apply("pile_yapimi", "basladi").status_code, 400)
        self.assertFalse(OrderEvent.objects.filter(order=self.order, stage="pile_yapimi").exists())

    def test_handoff_applies_to_matching_substage_only(self):
        self.assertEqual(self.apply("pile_yapimi", "basladi").status_code, 200)
        self.client.force_login(self.manager)
        self.assertEqual(self.apply("pelerin_montesi", "bitti").status_code, 200)
        self.client.force_login(self.worker)
        self.assertEqual(self.apply("nakis_yapimi", "basladi", self.other).status_code, 409)
        self.client.force_login(self.manager)
        self.assertEqual(self.apply("pile_yapimi", "bitti").status_code, 200)
        self.client.force_login(self.worker)
        self.assertEqual(self.apply("nakis_yapimi", "basladi", self.other).status_code, 200)

    def test_open_drape_shares_the_embellishment_lock(self):
        self.assertEqual(self.apply("drape_yapimi", "basladi").status_code, 200)
        blocked = self.apply("pile_yapimi", "basladi", self.other)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["order_id"], self.order.pk)
        self.assertEqual(self.apply("drape_yapimi", "beklemede", aciklama="Ara").status_code, 200)
        self.assertEqual(self.apply("pile_yapimi", "basladi", self.other).status_code, 200)
        self.assertEqual(self.apply("drape_yapimi", "basladi", aciklama=RESTART).status_code, 409)

    def test_old_bodice_start_remains_finishable_without_blocking_new_work(self):
        old = OrderEvent.objects.create(
            order=self.order, user=self.worker.username, stage=BODICE_COVERING,
            value="basladi", timestamp=self.now, sewing_rules_tracked=True,
        )
        self.assertEqual(self.apply("drape_yapimi", "basladi", self.other).status_code, 200)
        self.assertEqual(self.apply(BODICE_COVERING, "bitti").status_code, 200)
        old.refresh_from_db()
        self.assertEqual(old.value, "basladi")
        self.assertTrue(old.sewing_rules_tracked)

    def test_old_bodice_pause_can_resume_and_new_start_blocks_other_orders(self):
        for value in ("basladi", "beklemede"):
            OrderEvent.objects.create(
                order=self.order, user=self.worker.username, stage=BODICE_COVERING,
                value=value, timestamp=self.now,
                sewing_rules_tracked=True if value == "basladi" else None,
            )
        self.assertEqual(self.apply(BODICE_COVERING, "bitti").status_code, 409)
        self.assertEqual(self.apply(BODICE_COVERING, "basladi", aciklama=RESTART).status_code, 200)
        self.assertEqual(self.apply("pile_yapimi", "basladi", self.other).status_code, 409)
        self.assertEqual(self.apply("dikim_durum", "basladi", self.other).status_code, 200)
        self.assertEqual(self.apply(BODICE_COVERING, "bitti").status_code, 200)
        self.assertEqual(self.apply("pile_yapimi", "basladi", self.other).status_code, 200)

    def test_missing_material_is_shared_without_granting_other_actions(self):
        from app_settings.models import UserAccess

        view_url = reverse("order_detail", args=[self.order.pk])
        report_url = reverse("report_missing_material", args=[self.order.pk])
        access, _ = UserAccess.objects.get_or_create(user=self.worker)
        access.feature_permissions = {"orders.update_production": False}
        access.save(update_fields=["feature_permissions"])

        page = self.client.get(view_url)
        self.assertContains(page, ">Malzemesi Eksik</button>", count=1)
        self.assertNotContains(page, ">Malzemesi Kesildi</button>")
        self.assertNotContains(page, ">Malzemesi Boyandı</button>")
        self.assertNotContains(page, ">Dantel Ayır</button>")
        self.assertEqual(self.client.post(report_url, {"aciklama": "  "}).status_code, 400)
        self.assertEqual(self.client.get(report_url).status_code, 405)
        self.assertEqual(self.apply("malzeme_durum", "boyandi").status_code, 403)
        self.assertEqual(self.apply("malzeme_durum", "dantel_ayrildi").status_code, 403)

        response = self.client.post(report_url, {
            "aciklama": "  İki metre astar  ", "stage": "sevkiyat_durum",
            "value": "gonderildi", "fasoncu": "999", "nakisci": "999",
        }, HTTP_HX_REQUEST="true")
        self.assertContains(response, "İki metre astar")
        event = OrderEvent.objects.get(order=self.order)
        self.assertEqual((event.stage, event.value, event.aciklama),
                         ("malzeme_durum", "eksik", "İki metre astar"))
        self.assertEqual(event.user, self.worker.username)
        self.assertIsNone(event.fasoncu_id)
        self.assertIsNone(event.nakisci_id)
        self.assertFalse(MaterialStockMovement.objects.filter(order=self.order).exists())

    def test_missing_material_keeps_order_and_shipment_permissions(self):
        from app_settings.models import UserAccess

        report_url = reverse("report_missing_material", args=[self.order.pk])
        access, _ = UserAccess.objects.get_or_create(user=self.worker)
        access.feature_permissions = {"orders.view_detail": False}
        access.save(update_fields=["feature_permissions"])
        self.assertEqual(self.client.post(report_url, {"aciklama": "Astar"}).status_code, 403)
        access.feature_permissions = {}
        access.save(update_fields=["feature_permissions"])
        OrderEvent.objects.bulk_create([
            OrderEvent(order=self.order, user=self.manager.username, stage="sevkiyat_durum", value="gonderildi")
        ])
        self.assertEqual(self.client.post(report_url, {"aciklama": "Astar"}).status_code, 400)
        self.assertFalse(self.order.events.filter(value="eksik").exists())

    def test_embellishment_sections_are_initially_collapsed_with_large_mobile_buttons(self):
        from html.parser import HTMLParser

        class AccordionParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.sections = {}
                self.current = None

            def handle_starttag(self, tag, attributes):
                attrs = dict(attributes)
                if tag == "details" and "data-embellish-section" in attrs:
                    self.current = {"open": "open" in attrs, "summaries": 0, "buttons": 0}
                    self.sections[attrs["data-embellish-section"]] = self.current
                if self.current is not None and tag in ("summary", "button"):
                    self.current[{"summary": "summaries", "button": "buttons"}[tag]] += 1

            def handle_endtag(self, tag):
                if tag == "details":
                    self.current = None

        response = self.client.get(reverse("order_detail", args=[self.order.pk]))
        self.assertEqual(response.status_code, 200)
        parsed = AccordionParser()
        parsed.feed(response.content.decode())
        self.assertEqual(set(parsed.sections), {"susleme_durum", "susleme_yardim", *EMBELLISHMENT_SUBSTAGES})
        for stage, section in parsed.sections.items():
            self.assertEqual(section, {"open": False, "summaries": 1,
                                      "buttons": 2 if stage == "susleme_yardim" else 5})
        self.assertNotContains(response, '<meta name="viewport"')
        self.assertContains(response, "@media (pointer: coarse), (max-width: 767px)")
        self.assertContains(response, "#uretim-paneli .embellish-body .stage-actions > button.soft-btn")
        self.assertContains(response, "min-height: 192px")
        self.assertContains(response, "min-height: 264px")

        response = self.apply("pile_yapimi", "basladi", hx=True)
        self.assertContains(response, 'data-embellish-section="pile_yapimi"')
        self.assertContains(response, "htmx:beforeSwap")
        self.assertContains(response, "htmx:afterSwap")
