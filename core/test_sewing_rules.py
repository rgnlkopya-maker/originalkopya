from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase
from django.urls import reverse
from core.models import Order, OrderEvent
from core.views import update_stage

MAIN = "dikim_durum"
TOP = "ust_etek_dikimi"
EMBELLISH = "susleme_durum"
HELP = "dikim_yardim"
TOP_HELP = "ust_etek_dikimi_yardim"

class SewingRulesTests(TestCase):
    def setUp(self):
        manager = get_user_model().objects
        self.worker = manager.create_user("sewing-test-a")
        self.other = manager.create_user("sewing-test-b")
        self.boss = manager.create_user("sewing-test-manager")
        self.boss.groups.add(Group.objects.create(name="mudur"))
        self.a = Order.objects.create(siparis_numarasi="TEST-SEW-A", siparis_tipi="SERI", adet=1)
        self.b = Order.objects.create(siparis_numarasi="TEST-SEW-B", siparis_tipi="SERI", adet=1)

    def go(self, stage, value, *, order=None, worker=None, note="", hx=False):
        order = order or self.a
        request = RequestFactory().post(
            reverse("update_stage", args=[order.pk]),
            {"stage": stage, "value": value, "aciklama": note},
            **({"HTTP_HX_REQUEST": "true"} if hx else {}),
        )
        request.user = worker or self.worker
        SessionMiddleware(lambda _: None).process_request(request)
        return update_stage(request, order.pk)

    def test_legacy_start_does_not_block_and_can_be_finished(self):
        event = OrderEvent.objects.create(order=self.a, stage=TOP, value="basladi", user=self.worker.username)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "bitti").status_code, 200)
        event.refresh_from_db()
        self.assertIsNone(event.sewing_rules_tracked)
        self.assertEqual(event.value, "basladi")

    def test_new_starts_on_other_orders_keep_previous_sewing_open(self):
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertIs(self.a.events.get().sewing_rules_tracked, True)
        for stage in (MAIN, TOP, HELP, TOP_HELP):
            with self.subTest(stage=stage):
                self.assertEqual(self.go(stage, "basladi", order=self.b).status_code, 200)
                self.assertEqual(self.b.events.filter(stage=stage).latest("id").value, "basladi")
        self.assertEqual(self.a.events.filter(stage=TOP).latest("id").value, "basladi")

    def test_embellishment_still_blocks_a_second_order(self):
        self.assertEqual(self.go(EMBELLISH, "basladi").status_code, 200)
        self.assertEqual(self.go(EMBELLISH, "basladi", order=self.b).status_code, 409)
        self.assertFalse(self.b.events.exists())

    def test_new_sewing_substages_are_independent_and_record_named_transitions(self):
        from core.services.order_status import status_label

        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        for stage, name in (("beden_dikimi", "Beden Dikimi"), ("aparat_dikimi", "Aparat")):
            with self.subTest(stage=stage):
                self.assertEqual(self.go(stage, "siraya_alindi").status_code, 200)
                self.assertEqual(self.go(stage, "bitti").status_code, 409)
                self.assertEqual(self.go(stage, "basladi", note="Tekrar Başladım").status_code, 409)
                self.assertEqual(self.go(stage, "basladi").status_code, 200)
                self.assertEqual(self.go(stage, "basladi", order=self.b).status_code, 200)
                self.assertEqual(self.go(stage, "beklemede").status_code, 400)
                self.assertEqual(self.go(stage, "beklemede", note="Malzeme").status_code, 200)
                self.assertEqual(self.go(stage, "bitti").status_code, 409)
                self.assertEqual(self.go(stage, "basladi", note="Tekrar Başladım").status_code, 200)
                self.assertEqual(status_label(self.a.events.filter(stage=stage).latest("id")),
                                 f"Tekrar {name} Başladı")
                self.assertEqual(self.go(stage, "bitti").status_code, 200)
                self.assertEqual(status_label(self.a.events.filter(stage=stage).latest("id")), f"{name} Bitti")
        self.a.refresh_from_db()
        self.assertEqual(self.a.dikim_durum, "basladi")


    def test_detachable_skirt_sewing_records_all_five_actions(self):
        from core.services.order_status import status_label
        stage = "cikma_etek_dikimi"
        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        for value, note, label in (
            ("siraya_alindi", "", "Çıkma Etek Dikimi Sırasına Alındı"),
            ("basladi", "", "Çıkma Etek Dikmeye Başlandı"),
            ("beklemede", "Malzeme", "Çıkma Etek Dikimi Beklemeye Alındı"),
            ("basladi", "Tekrar Başladım", "Çıkma Etek Dikimine Tekrar Başladım"),
            ("bitti", "", "Çıkma Etek Dikimi Bitti"),
        ):
            with self.subTest(value=value, note=note):
                self.assertEqual(self.go(stage, value, note=note, hx=True).status_code, 200)
                self.assertEqual(status_label(self.a.events.filter(stage=stage).latest("id")), label)
        self.a.refresh_from_db()
        self.assertEqual(self.a.dikim_durum, "basladi")

    def test_pause_requires_reason_and_resume(self):
        self.assertEqual(self.go(TOP, "beklemede", note="Malzeme").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "beklemede").status_code, 400)
        self.assertEqual(self.go(TOP, "beklemede", note="Malzeme").status_code, 200)
        self.assertEqual(self.go(TOP, "bitti").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 409)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 200)
        self.assertEqual(self.go(MAIN, "bitti", order=self.b).status_code, 200)

    def test_help_is_personal_and_does_not_finish_main(self):
        self.assertEqual(self.go(MAIN, "bitti").status_code, 409)
        self.assertEqual(self.go(HELP, "bitti", worker=self.boss).status_code, 409)
        self.assertEqual(self.go(HELP, "basladi").status_code, 200)
        self.assertEqual(self.go(HELP, "bitti", worker=self.other).status_code, 409)
        self.assertEqual(self.go(HELP, "bitti").status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.dikim_durum, "bekliyor")
        self.assertEqual(self.go(MAIN, "bitti").status_code, 200)  # A helper can close the completed main work.
        self.assertEqual(self.go(TOP, "basladi", order=self.b).status_code, 200)

    def test_main_completion_closes_only_its_own_helpers(self):
        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        self.assertEqual(self.go(HELP, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(TOP_HELP, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(MAIN, "bitti").status_code, 200)
        self.assertEqual(self.a.events.filter(stage=HELP, user=self.other.username).latest("id").value, "bitti")
        self.assertEqual(self.a.events.filter(stage=TOP_HELP, user=self.other.username).latest("id").value, "basladi")
        self.assertEqual(self.go(TOP, "basladi", order=self.b, worker=self.other).status_code, 200)
        self.assertEqual(self.go(TOP, "bitti", worker=self.boss).status_code, 200)
        self.assertEqual(self.b.events.filter(stage=TOP).latest("id").value, "basladi")

    def test_same_stage_handoff_and_manager_exception(self):
        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(MAIN, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(MAIN, "bitti", worker=self.boss, order=self.b).status_code, 200)

    def test_obsolete_ui_actions_removed_only_in_sewing(self):
        response = self.go(MAIN, "sıraya_alındı", hx=True)
        for label in ("Kesim Sırasına Alındı", "Kesime Başladım", "Kesim Bitti",
                      "Kesimi Beklemeye Al", "Tekrar Kesmeye Başladım"):
            self.assertContains(response, f">{label}</button>")
        self.assertNotContains(response, ">Kısmi Kesim</button>")
        self.assertContains(response, '>Fasona Verildi</button>')
        self.assertNotContains(response, '>Kısmi Dikim</button>')
        self.assertContains(response, '"stage":"dikim_yardim","value":"basladi"')
        self.assertEqual(self.go(MAIN, "kismi_bitti").status_code, 409)
        self.assertEqual(self.go(HELP, "yardim_etti").status_code, 409)


    def test_partial_progress_does_not_close_or_overwrite_main_state(self):
        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        self.assertEqual(self.go(MAIN, "kismi_bitti").status_code, 409)
        self.assertEqual(self.go(MAIN, "kismi_bitti", note="Yaka").status_code, 200)
        self.a.refresh_from_db()
        self.assertEqual(self.a.dikim_durum, "basladi")
        self.assertEqual(self.a.events.get(value="kismi_bitti").aciklama, "Yaka")
        from core.services.order_status import sync_order_stage_from_events
        self.assertEqual(sync_order_stage_from_events(self.a, MAIN), "basladi")
        self.assertEqual(self.go(TOP, "basladi", order=self.b).status_code, 200)

    def test_manager_pause_releases_original_worker_and_preserves_resume_rule(self):
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "beklemede", worker=self.boss, note="Malzeme").status_code, 200)
        self.assertEqual(self.go(TOP, "bitti").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 409)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 200)
        self.assertEqual(self.go(MAIN, "bitti", order=self.b).status_code, 200)
