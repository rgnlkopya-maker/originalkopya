from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .instrument_models import NegotiableInstrument
from .models import Musteri


class InstrumentBookkeepingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser(
            "bookkeeping-test", "manager@example.invalid", "test-password"
        )
        cls.staff = get_user_model().objects.create_user("ordinary-staff")
        cls.customer = Musteri.objects.create(ad="Deneme Cari")
        cls.received = NegotiableInstrument.objects.create(
            kind="CK_CUST", direction="IN", customer=cls.customer,
            issuer_name=cls.customer.ad, received_from=cls.customer.ad, given_to="Deneme Alıcı", amount="1250.00",
            due_date=date(2026, 12, 31), transaction_date=date(2026, 12, 1),
            document_number="TEST-ENTRY", created_by=cls.manager,
        )
        cls.issued = NegotiableInstrument.objects.create(
            kind="NT_OWN", direction="OUT", issuer_name="Kendi Senedimiz",
            amount="3100.00", due_date=date(2026, 12, 30),
            document_number="TEST-EXIT", created_by=cls.manager,
        )

    def setUp(self):
        self.client.force_login(self.manager)
        self.client.post(reverse("instrument_password_gate"), {"password": "test-password"})
        self.client.defaults["HTTP_REFERER"] = "http://testserver" + reverse("instrument_list")

    def mark(self, record, direction, intent="mark", **extra):
        return self.client.post(reverse("instrument_bookkeeping_mark", args=[record.pk]), {
            "intent": intent, "direction": direction, **extra
        })

    def pending_ids(self, **filters):
        response = self.client.get(reverse("instrument_list"), {"bh_pending": "1", **filters})
        self.assertEqual(response.status_code, 200)
        return {obj.pk for obj in response.context["records"]}

    def ciro(self, **updates):
        data = {
            "kind": "CK_END", "customer": self.customer.pk, "status": "ENDORSED",
            "amount": "1250.00", "currency": "TRY", "due_date": "2026-12-31",
            "transaction_date": "2026-12-01", "given_date": "2026-12-03", "given_to": "Deneme Alıcı",
        }
        response = self.client.post(reverse("instrument_inline_status_update", args=[self.received.pk]), data | updates)
        self.assertEqual(response.status_code, 302)
        self.received.refresh_from_db()

    def test_pending_filter_includes_old_unconfirmed_and_own_outgoing(self):
        self.assertEqual(self.pending_ids(), {self.received.pk, self.issued.pk})
        self.assertEqual(self.pending_ids(q="TEST-ENTRY"), {self.received.pk})
        self.assertEqual(self.mark(self.received, "IN").status_code, 302)
        self.assertEqual(self.pending_ids(), {self.issued.pk})
        self.assertEqual(self.mark(self.issued, "IN").status_code, 400)
        self.assertEqual(self.mark(self.issued, "OUT").status_code, 302)
        self.assertEqual(self.pending_ids(), set())

    def test_ciro_becomes_pending_independently_from_receipt(self):
        self.mark(self.received, "IN")
        self.assertEqual(self.mark(self.received, "OUT").status_code, 400)
        self.ciro()
        self.assertEqual(self.received.direction, "IN")
        self.assertEqual(self.received.status, "ENDORSED")
        self.assertIn(self.received.pk, self.pending_ids())
        detail = reverse("instrument_detail", args=[self.received.pk])
        self.assertContains(self.client.get(detail), "Giriş işlendi")
        self.assertContains(self.client.get(detail), "Ciro / Çıkış: İşledim")
        self.mark(self.received, "OUT")
        self.assertNotIn(self.received.pk, self.pending_ids())
        self.assertContains(self.client.get(detail), "Ciro / Çıkış işlendi")
        self.assertFalse(self.received.movements.filter(action="BH_IN_UNMARKED").exists())

    def test_idempotence_undo_and_audit_actor(self):
        self.mark(self.received, "IN")
        self.mark(self.received, "IN")
        e = self.received.movements.get(action="BH_IN_MARKED")
        self.assertEqual(e.actor_id, self.manager.pk)
        self.assertIsNotNone(e.created_at)
        self.mark(self.received, "IN", "undo")
        self.mark(self.received, "IN", "undo")
        self.assertEqual(self.received.movements.filter(action="BH_IN_UNMARKED").count(), 1)
        self.assertIn(self.received.pk, self.pending_ids())

    def test_historical_recipient_cannot_be_overwritten_and_amount_edit_resets_marks(self):
        self.mark(self.received, "IN")
        self.ciro()
        self.mark(self.received, "OUT")
        self.ciro(given_to="Başka Alıcı")
        self.assertEqual(self.received.given_to, "Deneme Alıcı")
        self.assertNotIn(self.received.pk, self.pending_ids())
        self.assertFalse(self.received.movements.filter(action="BH_OUT_UNMARKED").exists())
        self.assertFalse(self.received.movements.filter(action="BH_IN_UNMARKED").exists())
        self.ciro(amount="1550.00")
        self.assertTrue(self.received.movements.filter(action="BH_IN_UNMARKED").exists())
        self.assertEqual(self.received.movements.filter(action="BH_OUT_UNMARKED").count(), 1)

    def test_detail_edit_invalidates_stale_confirmation(self):
        self.mark(self.received, "IN")
        response = self.client.post(reverse("instrument_edit", args=[self.received.pk]), {
            "kind": "CK_CUST", "direction": "IN", "customer": self.customer.pk,
            "issuer_name": self.customer.ad, "amount": "1500.00", "currency": "TRY",
            "due_date": "2026-12-31", "transaction_date": "2026-12-01", "status": "PORTFOLIO",
            "document_number": "TEST-ENTRY",
        })
        self.assertEqual(response.status_code, 302)
        self.assertIn(self.received.pk, self.pending_ids())

    def test_list_action_keeps_filters_and_get_does_not_mutate(self):
        self.assertContains(self.client.get(reverse("instrument_list")), "Giriş: İşledim")
        url = reverse("instrument_bookkeeping_mark", args=[self.received.pk])
        self.assertEqual(self.client.get(url).status_code, 405)
        response = self.mark(self.received, "IN", return_to="list", filters="bh_pending=1&q=TEST")
        self.assertEqual(response.url, reverse("instrument_list") + "?bh_pending=1&q=TEST")

    def test_staff_cannot_mark(self):
        self.client.force_login(self.staff)
        self.assertIn(self.mark(self.received, "IN").status_code, (302, 403))
        self.assertFalse(self.received.movements.exists())
