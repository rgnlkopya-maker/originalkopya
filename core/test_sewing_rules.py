from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory, TestCase
from django.urls import reverse
from core.models import Order, OrderEvent
from core.views import update_stage

MAIN = "dikim_durum"
TOP = "ust_etek_dikimi"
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

    def test_new_start_blocks_other_dress_and_warning_links_back(self):
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertIs(self.a.events.get().sewing_rules_tracked, True)
        blocked = self.go(HELP, "basladi", order=self.b, hx=True)
        self.assertContains(blocked, reverse("order_detail", args=[self.a.pk]))
        self.assertContains(blocked, "Üst Etek Dikimi Bitti")
        self.assertFalse(self.b.events.exists())
        self.assertEqual(self.go(TOP, "bitti").status_code, 200)
        self.assertEqual(self.go(HELP, "basladi", order=self.b).status_code, 200)

    def test_pause_requires_reason_and_resume(self):
        self.assertEqual(self.go(TOP, "beklemede", note="Malzeme").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "beklemede").status_code, 400)
        self.assertEqual(self.go(TOP, "beklemede", note="Malzeme").status_code, 200)
        self.assertEqual(self.go(TOP, "bitti").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 409)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 409)
        self.assertEqual(self.go(MAIN, "bitti", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 200)

    def test_help_is_personal_and_does_not_finish_main(self):
        self.assertEqual(self.go(MAIN, "bitti").status_code, 409)
        self.assertEqual(self.go(HELP, "bitti", worker=self.boss).status_code, 409)
        self.assertEqual(self.go(HELP, "basladi").status_code, 200)
        self.assertEqual(self.go(HELP, "bitti", worker=self.other).status_code, 409)
        self.assertEqual(self.go(TOP, "basladi", order=self.b).status_code, 409)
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
        self.assertEqual(self.go(TOP, "basladi", order=self.b, worker=self.other).status_code, 409)
        self.assertEqual(self.go(TOP, "bitti", worker=self.boss).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", order=self.b, worker=self.other).status_code, 200)

    def test_same_stage_handoff_and_manager_exception(self):
        self.assertEqual(self.go(MAIN, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 409)
        self.assertEqual(self.go(MAIN, "basladi", worker=self.other).status_code, 200)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(MAIN, "bitti", worker=self.boss, order=self.b).status_code, 200)

    def test_obsolete_ui_actions_removed_only_in_sewing(self):
        response = self.go(MAIN, "sıraya_alındı", hx=True)
        self.assertContains(response, '>Kısmi Kesim</button>')
        self.assertContains(response, '>Fason Verildi</button>')
        self.assertContains(response, '>Kısmi Dikim</button>')
        self.assertContains(response, '"stage":"ust_etek_dikimi_yardim","value":"basladi"')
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
        self.assertEqual(self.go(TOP, "basladi", order=self.b).status_code, 409)

    def test_manager_pause_releases_original_worker_and_preserves_resume_rule(self):
        self.assertEqual(self.go(TOP, "basladi").status_code, 200)
        self.assertEqual(self.go(TOP, "beklemede", worker=self.boss, note="Malzeme").status_code, 200)
        self.assertEqual(self.go(TOP, "bitti").status_code, 409)
        self.assertEqual(self.go(TOP, "basladi").status_code, 409)
        self.assertEqual(self.go(MAIN, "basladi", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 409)
        self.assertEqual(self.go(MAIN, "bitti", order=self.b).status_code, 200)
        self.assertEqual(self.go(TOP, "basladi", note="Tekrar Başladım").status_code, 200)
