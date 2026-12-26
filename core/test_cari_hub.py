from html.parser import HTMLParser

from django.contrib.auth.models import Group, User
from django.test import RequestFactory, TestCase
from django.urls import reverse

from app_settings.models import UserAccess


class AccountingNavigationParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.account_menu = False
        self.in_button = False
        self.button_text = ""
        self.current = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button" and "main-menu-btn" in attrs.get("class", ""):
            self.in_button = True
            self.button_text = ""
        if self.account_menu and tag == "a" and "dropdown-item" in attrs.get("class", ""):
            self.current = [attrs.get("href"), "", attrs.get("class")]

    def handle_data(self, data):
        if self.in_button:
            self.button_text += data
        if self.current:
            self.current[1] += data

    def handle_endtag(self, tag):
        if self.in_button and tag == "button":
            self.account_menu = self.button_text.strip() == "Ön Muhasebe"
            self.in_button = False
        if self.current and tag == "a":
            self.links.append((self.current[0], self.current[1].strip(), self.current[2]))
            self.current = None
        if self.account_menu and tag == "ul":
            self.account_menu = False


class CariHubTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("qa-cari-owner")
        cls.owner.groups.add(Group.objects.create(name="patron"))
        cls.manager = User.objects.create_user("qa-cari-manager")
        cls.manager.groups.add(Group.objects.create(name="mudur"))
        cls.worker = User.objects.create_user("qa-cari-worker")
        UserAccess.objects.update_or_create(user=cls.worker, defaults={"can_view_reports": True})

    def get(self, name):
        return self.client.get(reverse(name), secure=True)

    def test_hub_cards_and_navigation_order_for_management(self):
        expected = [
            ("invoice_hub", "Faturalar"), ("cari_hub", "Cariler"),
            ("product_cost_list", "Ürün Maliyetleri"), ("material_list", "Malzemeler"),
            ("instrument_list", "Çek ve Senetler"), ("salary_home", "Maaşlar"),
            ("cash_page", "Kasa"), ("financial_position", "Finans Durumu"), ("uninvoiced_shipped_orders", "Faturaya Aktarılmayanlar"),
        ]
        for user in (self.owner, self.manager):
            self.client.force_login(user)
            r = self.get("cari_hub")
            self.assertContains(r, "<h2>Cariler</h2>", html=True)
            self.assertContains(r, f'href="{reverse("customer_list")}" class="invoice-section invoice-list-card"')
            self.assertContains(r, f'href="{reverse("supplier_list")}" class="invoice-section invoice-list-card"')
            p = AccountingNavigationParser()
            p.feed(r.content.decode())
            self.assertEqual([(url, label) for url, label, _ in p.links], [(reverse(name), label) for name, label in expected])
            self.assertIn("active", p.links[1][2].split())
            for name in ("customer_list", "supplier_list"):
                page = self.get(name)
                self.assertEqual(page.status_code, 200)
                p = AccountingNavigationParser()
                p.feed(page.content.decode())
                self.assertIn("active", p.links[1][2].split())
            invoice = self.get("invoice_hub")
            self.assertContains(invoice, "Satış Faturaları")
            self.assertContains(invoice, "Alış Faturaları")
            p = AccountingNavigationParser()
            p.feed(invoice.content.decode())
            self.assertIn("active", p.links[0][2].split())

    def test_hub_preserves_access_boundaries(self):
        self.assertEqual(self.get("cari_hub").status_code, 302)
        self.client.force_login(self.worker)
        self.assertIn(self.get("cari_hub").status_code, (302, 403))
        self.assertIn(self.get("supplier_list").status_code, (302, 403))
        # Only the accounting navigation has changed; worker's existing report access stays.
        from core.customer_views import customer_list
        from django.urls import resolve
        request = RequestFactory().get(reverse("customer_list"), secure=True)
        request.user = self.worker
        request.resolver_match = resolve(reverse("customer_list"))
        customer = customer_list(request)
        self.assertEqual(customer.status_code, 200)
        p = AccountingNavigationParser()
        p.feed(customer.content.decode())
        self.assertEqual(p.links, [])
