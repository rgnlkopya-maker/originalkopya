from datetime import date

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from .instrument_models import NegotiableInstrument


class InstrumentGraphTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_superuser(
            "graph-test", "manager@example.invalid", "test-password"
        )
        data = dict(issuer_name="Deneme", amount=100, due_date=date(2026, 12, 31),
                    created_by=cls.manager)
        NegotiableInstrument.objects.bulk_create([
            NegotiableInstrument(kind="CK_CUST", direction="IN", status="PORTFOLIO", **data)
            for _ in range(300)
        ] + [
            NegotiableInstrument(kind="NT_OWN", direction="OUT", status="ISSUED", **data),
            NegotiableInstrument(kind="CK_CUST", direction="IN", status="COLLECTED",
                                 document_number="TEST-123", **data),
        ])

    def setUp(self):
        self.url = reverse("instrument_list")
        self.client.force_login(self.manager)
        self.client.defaults["HTTP_REFERER"] = "http://testserver" + self.url
        self.client.post(reverse("instrument_password_gate"), {"password": "test-password"})

    def test_graph_counts_full_filtered_result_not_only_visible_list_rows(self):
        response = self.client.get(self.url, {"graph_view": "1"})
        self.assertEqual(response.context["graph_total"], 302)
        self.assertEqual([row["count"] for row in response.context["graph_rows"]], [300, 1, 1])
        self.assertContains(response, 'data-count="300"')
        self.assertContains(response, '<svg viewBox="0 0 100 100"')
        self.assertNotContains(response, 'id="newInstrumentRow"')

    def test_filter_and_view_links_preserve_selection(self):
        response = self.client.get(self.url, {"graph_view": "1", "direction": "IN", "q": "TEST-123"})
        self.assertEqual(response.context["graph_total"], 1)
        self.assertEqual(response.context["list_query"], "direction=IN&q=TEST-123")
        self.assertEqual(response.context["graph_rows"][0]["query"],
                         "direction=IN&q=TEST-123&status=COLLECTED")
        self.assertContains(response, 'name="graph_view" value="1"')
        listing = self.client.get(self.url, {"direction": "IN", "q": "TEST-123", "status": "COLLECTED"})
        self.assertEqual(len(listing.context["records"]), 1)
        self.assertContains(listing, 'id="newInstrumentRow"')

    def test_empty_graph(self):
        response = self.client.get(self.url, {"graph_view": "1", "q": "not-found"})
        self.assertContains(response, "Bu filtrelerle eşleşen çek veya senet yok.")
