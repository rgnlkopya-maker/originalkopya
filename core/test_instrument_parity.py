from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase, Client
from django.urls import reverse
from django.utils import timezone

from core.models import Musteri
from core.instrument_models import NegotiableInstrument
from core.party_balances import customer_balances, supplier_balances
from suppliers.models import Supplier


class InstrumentParityTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_superuser(
            "qa-instrument-parity", "qa@example.invalid", "isolated-qa-password"
        )
        cls.customer = Musteri.objects.create(ad="QA EUR customer", currency="EUR")
        cls.unset = Musteri.objects.create(ad="QA no currency")
        cls.supplier = Supplier.objects.create(ad="QA active supplier", currency="EUR")
        cls.inactive = Supplier.objects.create(ad="QA historical supplier", currency="EUR", aktif=False)
        cls.day = timezone.localdate()
        cls.list_url = reverse("instrument_list")
        cls.base_data = dict(
            kind="CK_CUST", direction="IN", customer=cls.customer.pk, issuer_name=cls.customer.ad,
            amount="15.00", currency="EUR", due_date=cls.day.isoformat(),
            transaction_date=cls.day.isoformat(), status="PORTFOLIO", document_number="QA-current"
        )

    def setUp(self):
        self.client.force_login(self.user)
        self.client.defaults["HTTP_REFERER"] = "https://testserver" + self.list_url
        self.client.post(reverse("instrument_password_gate"), {"password":"isolated-qa-password"}, secure=True)

    def get(self, url, data=None):
        return self.client.get(url, data or {}, secure=True)

    def post(self, url, data):
        return self.client.post(url, data, secure=True)

    def create(self, number, supplier=None):
        return NegotiableInstrument.objects.create(
            kind="CK_OWN", direction="OUT", supplier=supplier,
            issuer_name="Kendi Çekimiz", document_number=number, amount=Decimal("10"),
            currency="EUR", transaction_date=self.day, due_date=self.day,
            given_date=self.day if supplier else None, status="ENDORSED" if supplier else "ISSUED",
            created_by=self.user,
        )

    def test_supplier_filter_including_inactive_history_and_graph(self):
        a=self.create("QA-one", self.supplier)
        b=self.create("QA-two", self.inactive)
        self.create("QA-unrelated")
        params={"supplier":[self.supplier.pk, self.inactive.pk],"q":"QA","direction":"OUT"}
        response=self.get(self.list_url, params)
        self.assertEqual({r.pk for r in response.context["records"]},{a.pk,b.pk})
        self.assertEqual(response.context["filter_count"],3)
        self.assertContains(response,'name="supplier" data-supplier-select multiple')
        self.assertContains(response, "QA historical supplier (pasif)")
        self.assertContains(response,'data-supplier-select-id="supplier-inline"')
        self.assertContains(response,f'data-supplier-select-id="supplier-{a.pk}"')
        self.assertContains(response,'id="sharedSupplierDialog"')
        self.assertContains(response,'name="given_to" form="inlineInstrumentForm" type="hidden"')
        self.assertNotContains(response,'placeholder="Diğer firma / banka"')
        graph=self.get(self.list_url,params|{"graph_view":"1"})
        self.assertEqual(graph.context["graph_total"],2)
        self.assertIn(f"supplier={self.supplier.pk}",graph.context["graph_rows"][0]["query"])
        self.assertIn(f"supplier={self.inactive.pk}",graph.context["graph_rows"][0]["query"])

    def test_inline_status_keeps_supplier_filter_and_cari(self):
        add=reverse("instrument_inline_add")
        self.post(add,self.base_data)
        record=NegotiableInstrument.objects.get(document_number="QA-current")
        data=self.base_data|{"status":"ENDORSED","given_date":self.day.isoformat(),"supplier":self.supplier.pk,
                             "filters":f"supplier={self.supplier.pk}&q=QA"}
        response=self.post(reverse("instrument_inline_status_update",args=[record.pk]),data)
        self.assertIn(f"supplier={self.supplier.pk}",response.url)
        record.refresh_from_db()
        self.assertEqual(record.given_to,self.supplier.ad)
        self.assertEqual(record.supplier_id,self.supplier.pk)
        self.assertEqual(customer_balances([self.customer.pk])[self.customer.pk][0]["amount"],Decimal("-15"))
        self.assertEqual(supplier_balances([self.supplier.pk])[self.supplier.pk][0]["amount"],Decimal("-15"))

    def test_new_forms_currency_and_supplier_quick_add(self):
        response=self.get(self.list_url)
        self.assertContains(response,'data-currency="EUR"')
        self.assertContains(response,'data-active="1"')
        form=self.get(reverse("instrument_new"),{"musteri":self.customer.pk})
        self.assertContains(form,'id="instrumentCustomerCurrencies"')
        self.assertContains(form,'data-supplier-select-id="id_supplier"')
        self.assertEqual(form.context["form"]["currency"].value(),"EUR")
        new_supplier=self.post(reverse("supplier_quick_add"),{"ad":"QA quick supplier","currency":"EUR"})
        self.assertEqual(new_supplier.status_code,201)
        self.assertEqual(new_supplier.json()["currency"],"EUR")
        data=self.base_data|{"status":"ENDORSED","given_date":self.day.isoformat(),
                             "supplier":new_supplier.json()["id"],"document_number":"QA-full"}
        self.assertEqual(self.post(reverse("instrument_new"),data).status_code,302)
        record=NegotiableInstrument.objects.get(document_number="QA-full")
        self.assertEqual(record.supplier_id,new_supplier.json()["id"])
        self.assertTrue(record.credited_to_customer)

    def test_wrong_or_unset_currency_rejected_at_both_entry_points(self):
        for name in ("instrument_inline_add","instrument_new"):
            self.post(reverse(name),self.base_data|{"currency":"USD"})
            self.post(reverse(name),self.base_data|{"customer":self.unset.pk})
            self.assertEqual(NegotiableInstrument.objects.count(),0)
        for name in ("instrument_inline_add","instrument_new"):
            self.post(reverse(name),self.base_data|{"kind":"CK_OWN","currency":"GBP","status":"ISSUED",
                                                  "document_number":name})
        self.assertEqual(NegotiableInstrument.objects.filter(kind="CK_OWN",currency="GBP",customer=None).count(),2)

    def test_legacy_record_currency_not_automatically_changed(self):
        legacy=NegotiableInstrument.objects.create(
            kind="CK_CUST",direction="IN",customer=self.customer,issuer_name=self.customer.ad,
            currency="USD",amount="9",document_number="QA-legacy",due_date=self.day,
            transaction_date=self.day,created_by=self.user,status="PORTFOLIO"
        )
        listing=self.get(self.list_url)
        self.assertContains(listing,f'id="instrument-row-{legacy.pk}" data-currency-mode="legacy"')
        self.assertEqual(self.get(reverse("instrument_edit",args=[legacy.pk])).context["form"]["currency"].value(),"USD")
        self.post(reverse("instrument_inline_status_update",args=[legacy.pk]),self.base_data|{
            "amount":"9","currency":"USD","document_number":"QA-legacy"})
        legacy.refresh_from_db()
        self.assertEqual(legacy.currency,"USD")
        self.assertFalse(legacy.credited_to_customer)


    def test_legacy_free_recipient_preserved_in_supplier_picker(self):
        old=self.create("QA-legacy-external")
        old.status="ENDORSED"
        old.given_to="QA earlier bank"
        old.given_date=self.day
        old.save()
        self.assertContains(self.get(self.list_url),"Mevcut alıcı: QA earlier bank")
        self.assertContains(self.get(reverse("instrument_edit",args=[old.pk])),"Mevcut alıcı: QA earlier bank")
        data=self.base_data|{"kind":"CK_OWN","direction":"OUT","document_number":old.document_number,"amount":"10",
                             "status":"ENDORSED","given_date":self.day.isoformat(),"given_to":"Forged recipient","customer":""}
        for name in ("instrument_inline_status_update","instrument_edit"):
            self.post(reverse(name,args=[old.pk]),data)
            old.refresh_from_db()
            self.assertEqual(old.given_to,"QA earlier bank")
            self.assertEqual(old.status,"ENDORSED")
        data=data|{"status":"PAID","given_to":""}
        self.post(reverse("instrument_inline_status_update",args=[old.pk]),data)
        old.refresh_from_db()
        self.assertEqual(old.given_to,"QA earlier bank")
        self.assertEqual(old.status,"PAID")

    def test_new_endorsement_requires_supplier_selection(self):
        for name in ("instrument_inline_add","instrument_new"):
            self.post(reverse(name), self.base_data | {
                "status":"ENDORSED","given_to":"Unlinked free recipient",
                "given_date":self.day.isoformat()
            })
        self.assertEqual(NegotiableInstrument.objects.count(),0)
        saved=self.create("QA-awaiting-endorsement")
        data=self.base_data|{"kind":"CK_OWN","customer":"","direction":"OUT","document_number":saved.document_number,
                             "amount":"10","status":"ENDORSED","given_date":self.day.isoformat(),
                             "given_to":"Forged external recipient"}
        for name in ("instrument_inline_status_update","instrument_edit"):
            self.post(reverse(name,args=[saved.pk]),data)
            saved.refresh_from_db()
            self.assertEqual(saved.status,"ISSUED")
            self.assertEqual(saved.given_to,"")

    def test_gate_and_permissions_preserved(self):
        fresh=Client()
        fresh.force_login(self.user)
        self.assertEqual(fresh.get(self.list_url,secure=True).status_code,302)
        staff=get_user_model().objects.create_user("qa-instrument-staff")
        fresh.force_login(staff)
        self.assertIn(fresh.get(self.list_url,secure=True).status_code,(302,403))
        self.assertIn(fresh.post(reverse("supplier_quick_add"),{"ad":"bad","currency":"EUR"},secure=True).status_code,(302,403))
