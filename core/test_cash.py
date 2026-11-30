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
from .models import CashEntry, CashOpeningBalance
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

    def test_cash_gate_uses_cash_copy_and_keeps_the_drawer_destination(self):
        self.client.force_login(self.manager)
        gate = reverse("salary_password_gate")
        cash_url = f"{self.url}?gun={self.day.isoformat()}&kasa=EUR"
        self.assertRedirects(self.client.get(cash_url), gate, fetch_redirect_response=False)
        self.assertContains(self.client.get(gate), "Kasa Şifre Doğrulama")
        self.assertContains(self.client.get(gate), "Kasa Sayfasını Aç")
        wrong = self.client.post(gate, {"password": "wrong-password"})
        self.assertContains(wrong, "Şifre yanlış")
        self.assertContains(wrong, "Kasa Şifre Doğrulama")
        self.assertRedirects(self.client.post(gate, {"password": "kasa-test-password"}),
                             cash_url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(cash_url).context["selected_total"]["code"], "EUR")
        self.assertRedirects(self.client.get(reverse("salary_home")), gate, fetch_redirect_response=False)
        self.assertContains(self.client.get(gate), "Maaş Yönetimi · Güvenli Giriş")
        self.assertNotContains(self.client.get(gate), "Kasa Şifre Doğrulama")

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
            self.assertContains(self.client.get(self.url), "kasa hareketleri")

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
        self.assertEqual(len(response.context["entries"]), 1)
        self.assertEqual(response.context["entries"][0]["currency"], "TRY")
        totals = {row["code"]: row for row in response.context["totals"]}
        self.assertEqual(set(totals), {"TRY", "USD", "EUR", "GBP"})
        self.assertEqual((totals["TRY"]["net"], totals["USD"]["net"]), (Decimal(-200), Decimal(123)))
        self.assertIsNone(totals["TRY"]["closing"])
        self.assertIsNone(totals["USD"]["closing"])
        usd = self.client.get(self.url, {"gun": self.day.isoformat(), "kasa": "USD"})
        self.assertEqual([entry["currency"] for entry in usd.context["entries"]], ["USD"])
        self.assertContains(usd, 'name="kasa" value="USD"')
        self.assertIn("no-store", response["Cache-Control"])

    def test_form_creates_once_and_rejects_future_and_nonpositive_entries(self):
        self.unlock(self.manager)
        for _ in range(2):
            self.assertRedirects(self.client.post(self.url, self.data),
                                 f"{self.url}?gun={self.day.isoformat()}&kasa=TRY", fetch_redirect_response=False)
        self.assertEqual(CashEntry.objects.count(), 1)
        self.assertContains(self.client.get(self.url), "Ambalaj")
        self.assertEqual(self.client.post(self.url, {**self.data, "amount": "0"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {
            **self.data, "date": (self.day + timedelta(days=1)).isoformat()}).status_code, 400)
        self.assertEqual(CashEntry.objects.count(), 1)

    def test_manual_entries_use_current_drawer_and_hide_currency_picker(self):
        self.unlock(self.manager)
        for code, label in CashEntry.CURRENCIES:
            with self.subTest(drawer=code):
                url = f"{self.url}?kasa={code}"
                page = self.client.get(url)
                self.assertNotIn("currency", page.context["entry_form"].fields)
                self.assertContains(page, f"{label} kasası · Nakit hareketi ekle")
                key = uuid4()
                entry = {**self.data, "submission_key": str(key)}
                entry.pop("currency")
                self.assertRedirects(self.client.post(url, entry),
                                     f"{self.url}?gun={self.day.isoformat()}&kasa={code}",
                                     fetch_redirect_response=False)
                self.assertEqual(CashEntry.objects.get(submission_key=key).currency, code)
        key = uuid4()
        self.assertEqual(self.client.post(f"{self.url}?kasa=EUR", {
            **self.data, "currency": "GBP", "submission_key": str(key)}).status_code, 400)
        self.assertFalse(CashEntry.objects.filter(submission_key=key).exists())
        saved = CashEntry.objects.get(currency="EUR")
        self.assertEqual(self.client.post(f"{self.url}?kasa=GBP", {
            **self.data, "currency": "GBP", "submission_key": str(saved.submission_key)}).status_code, 400)
        self.assertEqual(self.client.post(f"{self.url}?kasa=BAD", {**self.data, "submission_key": str(uuid4())}).status_code, 400)
        self.assertEqual(CashEntry.objects.count(), 4)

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

    def test_opening_carries_by_currency_and_excludes_before_anchor(self):
        anchor = self.day - timedelta(days=3)
        CashOpeningBalance.objects.create(date=anchor, currency="TRY", amount=5000, recorded_by=self.manager)
        CashOpeningBalance.objects.create(date=anchor, currency="USD", amount=200, recorded_by=self.manager)
        for date, currency, direction, amount in [
            (anchor - timedelta(days=1), "TRY", "IN", 9999),
            (anchor, "TRY", "OUT", 200),
            (anchor + timedelta(days=1), "USD", "IN", 75),
            (self.day, "TRY", "IN", 500),
        ]:
            CashEntry.objects.create(date=date, currency=currency, direction=direction, amount=amount,
                                     description="Test", recorded_by=self.manager, submission_key=uuid4())
        folio = ShowroomDraft.objects.create(created_by=self.manager, status="APPROVED", currency="TRY")
        ShowroomPayment.objects.create(draft=folio, entry_type="COLLECTION", method="CASH", amount=300,
                                       payment_date=anchor + timedelta(days=1))
        period = SalaryPeriod.objects.create(user=self.worker, year=self.day.year, month=self.day.month, base_net=1000)
        SalaryTransaction.objects.create(period=period, amount=100, method="cash", paid_on=anchor, recorded_by=self.manager)
        self.unlock(self.manager)
        def totals(day):
            return {row["label"]: row for row in self.client.get(self.url, {"gun": day.isoformat()}).context["totals"]}
        self.assertIsNone(totals(anchor - timedelta(days=1))["TL"]["closing"])
        self.assertEqual(totals(anchor)["TL"]["opening"], Decimal(5000))
        self.assertEqual(totals(anchor)["TL"]["closing"], Decimal(4700))
        self.assertEqual(totals(anchor + timedelta(days=2))["TL"]["closing"], Decimal(5000))
        today = totals(self.day)
        self.assertEqual((today["TL"]["opening"], today["TL"]["closing"]), (Decimal(5000), Decimal(5500)))
        self.assertEqual((today["USD"]["opening"], today["USD"]["closing"]), (Decimal(275), Decimal(275)))

    def test_setup_accepts_zero_and_cannot_overwrite(self):
        self.unlock(self.manager)
        data = {"action": "opening", "currency": "TRY", "date": self.day.isoformat(), "amount": "0"}
        self.assertEqual(self.client.post(self.url, {**data, "amount": "-15.00"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {**data, "date": (self.day + timedelta(days=1)).isoformat()}).status_code, 400)
        self.assertRedirects(self.client.post(self.url, data), f"{self.url}?gun={self.day.isoformat()}&kasa=TRY",
                             fetch_redirect_response=False)
        self.assertEqual(self.client.post(self.url, {**data, "amount": "1000"}).status_code, 400)
        self.assertEqual(CashOpeningBalance.objects.get(currency="TRY").amount, Decimal(0))
        self.assertEqual(self.client.get(self.url).context["totals"][0]["closing"], Decimal(0))

    def test_each_row_reports_balance_and_last_row_matches_selected_card(self):
        CashOpeningBalance.objects.create(date=self.day, currency="EUR", amount=100, recorded_by=self.manager)
        for currency, direction, amount in [("EUR", "IN", 20), ("USD", "IN", 999), ("EUR", "OUT", 15), ("EUR", "IN", 5)]:
            CashEntry.objects.create(date=self.day, currency=currency, direction=direction, amount=amount,
                                     description="Test", recorded_by=self.manager, submission_key=uuid4())
        self.unlock(self.manager)
        r = self.client.get(self.url, {"gun": self.day.isoformat(), "kasa": "EUR"})
        self.assertEqual([entry["balance"] for entry in r.context["entries"]], [Decimal(120), Decimal(105), Decimal(110)])
        self.assertEqual(r.context["selected_total"]["closing"], Decimal(110))
        self.assertContains(r, "İşlem sonrası bakiye")
        self.assertContains(r, "text-success")
        self.assertContains(r, "text-danger")
        self.assertContains(r, "GBP kasa")
