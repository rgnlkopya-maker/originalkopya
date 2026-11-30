from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import RequestFactory, TestCase, override_settings
from django.core.exceptions import PermissionDenied
from django.urls import reverse
from django.utils import timezone

from attendance.models import SalaryPeriod, SalaryTransaction
from product_cards.models import ShowroomDraft
from product_cards.payment_models import ShowroomPayment
from .models import CashEntry
from .cash_views import cash_page


@override_settings(SECURE_SSL_REDIRECT=False)
class CashPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.manager = get_user_model().objects.create_user("kasa-mudur", password="kasa-test-password")
        cls.manager.groups.add(Group.objects.create(name="mudur"))
        cls.owner = get_user_model().objects.create_user("kasa-patron", password="kasa-test-password")
        cls.owner.groups.add(Group.objects.create(name="patron"))
        cls.worker = get_user_model().objects.create_user("kasa-personel")

    def setUp(self):
        self.day = timezone.localdate()
        self.url = reverse("cash_page")
        self.data = dict(date=self.day.isoformat(), direction="OUT", amount="12.50",
                         currency="TRY", description="Ambalaj", submission_key=str(uuid4()))

    def unlock(self, user):
        self.client.force_login(user)
        gate = reverse("salary_password_gate")
        self.assertRedirects(self.client.get(self.url), gate, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(gate, {"password": "kasa-test-password"}),
                             self.url, fetch_redirect_response=False)
        self.client.defaults["HTTP_REFERER"] = f"http://testserver{self.url}"

    def test_role_required_on_read_and_write(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.worker)
        self.assertIn(self.client.get(self.url).status_code, (302, 403))
        self.assertIn(self.client.post(self.url, self.data).status_code, (302, 403))
        request = RequestFactory().post(self.url, self.data)
        request.user = self.worker
        with self.assertRaises(PermissionDenied):
            cash_page(request)
        self.assertFalse(CashEntry.objects.exists())
        for member in (self.owner, self.manager):
            self.unlock(member)
            self.assertContains(self.client.get(self.url), "Kasa hareketleri")

    def test_only_actual_cash_on_selected_date_and_currency_separation(self):
        folio = ShowroomDraft.objects.create(created_by=self.manager, status="APPROVED", currency="USD")
        draft = ShowroomDraft.objects.create(created_by=self.manager)
        for row, kind, method, day in [
            (folio, "COLLECTION", "CASH", self.day), (folio, "PROMISE", "CASH", self.day),
            (folio, "COLLECTION", "CARD", self.day), (folio, "COLLECTION", "CHECK", self.day),
            (folio, "COLLECTION", "CASH", self.day - timedelta(days=1)),
            (folio, "COLLECTION", "CASH", None), (draft, "COLLECTION", "CASH", self.day),
        ]:
            ShowroomPayment.objects.create(draft=row, entry_type=kind, method=method, amount=123, payment_date=day)
        period = SalaryPeriod.objects.create(user=self.worker, year=self.day.year, month=self.day.month, base_net=1000)
        for method, voided in [("cash", None), ("bank", None), ("cash", timezone.now())]:
            SalaryTransaction.objects.create(period=period, amount=200, method=method, paid_on=self.day,
                                             voided_at=voided, recorded_by=self.manager)
        self.unlock(self.manager)
        response = self.client.get(self.url, {"gun": self.day.isoformat()})
        self.assertEqual(len(response.context["entries"]), 2)
        self.assertEqual(response.context["totals"], [
            {"label": "TL", "in": Decimal(0), "out": Decimal(200), "net": Decimal(-200)},
            {"label": "USD", "in": Decimal(123), "out": Decimal(0), "net": Decimal(123)},
        ])
        self.assertIn("no-store", response["Cache-Control"])

    def test_form_creates_once_and_rejects_future_and_nonpositive_entries(self):
        self.unlock(self.manager)
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, self.data),
                                 f"{self.url}?gun={self.day.isoformat()}", fetch_redirect_response=False)
        self.assertEqual(CashEntry.objects.count(), 1)
        self.assertContains(self.client.get(self.url), "Ambalaj")
        self.assertEqual(self.client.post(self.url, {**self.data, "amount": "0"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {
            **self.data, "date": (self.day + timedelta(days=1)).isoformat()}).status_code, 400)
        self.assertEqual(CashEntry.objects.count(), 1)

    def test_post_requires_csrf(self):
        from django.test import Client
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.manager)
        self.assertEqual(client.post(self.url, self.data).status_code, 302)
        session = client.session
        session["_salary_password_verified_user"] = self.manager.pk
        session["_salary_last_activity"] = timezone.now().timestamp()
        session.save()
        self.assertEqual(client.post(self.url, self.data).status_code, 403)
