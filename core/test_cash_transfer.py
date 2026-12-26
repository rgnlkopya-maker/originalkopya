from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from core.cash_transfer_views import CashTransferForm, create_cash_transfer
from core.cash_views import cash_day
from core.models import AuditLog, CashEntry, CashOpeningBalance, CashTransfer, Musteri
from core.party_balances import customer_balances, supplier_balances
from core.business_history_models import BusinessChange
from suppliers.models import Supplier


@override_settings(SECURE_SSL_REDIRECT=False)
class CashTransferTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("virman-qa", password="synthetic-virman-password")
        self.user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.day = timezone.localdate()
        self.url = reverse("cash_transfer")
        self.client.force_login(self.user)
        self.customer = Musteri.objects.create(ad="Virman QA Müşteri", currency="EUR")
        self.supplier = Supplier.objects.create(ad="Virman QA Tedarikçi", currency="EUR")

    def unlock(self):
        gate = reverse("salary_password_gate")
        self.assertRedirects(self.client.get(self.url), gate, fetch_redirect_response=False)
        self.assertRedirects(self.client.post(gate, {"password": "synthetic-virman-password"}),
                             self.url, fetch_redirect_response=False)
        self.client.defaults["HTTP_REFERER"] = "http://testserver" + self.url

    def data(self, **overrides):
        return {
            "action":"create", "source":"RETAIL", "destination":"WHOLESALE", "currency":"EUR",
            "date":self.day.isoformat(), "amount":"25.50", "description":"QA virman",
            "submission_key":str(uuid4()), **overrides,
        }

    def balance(self, book, code="EUR"):
        return next(t["closing"] for t in cash_day(self.day, cashbook=book)[1] if t["code"] == code)

    def cash_url(self, book, code="EUR"):
        return f'{reverse("cash_page")}?defter={book}&kasa={code}&gun={self.day.isoformat()}'

    def ledger_pair(self, row):
        return row.source_entry, row.destination_entry

    def test_permission_password_csrf_and_links(self):
        gate = reverse("salary_password_gate")
        self.assertRedirects(self.client.get(self.url),gate,fetch_redirect_response=False)
        self.assertRedirects(self.client.post(self.url,self.data()),gate,fetch_redirect_response=False)
        self.assertFalse(CashTransfer.objects.exists())
        self.unlock()
        self.assertContains(self.client.get(self.url),"Kasalar Arası Virman")
        self.assertContains(self.client.get(reverse("cash_page")),f'href="{self.url}"')
        worker = get_user_model().objects.create_user("virman-qa-worker")
        self.client.force_login(worker)
        self.assertEqual(self.client.get(self.url).status_code,403)
        self.assertEqual(self.client.post(self.url,self.data()).status_code,403)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.user)
        self.assertRedirects(csrf.get(self.url),gate,fetch_redirect_response=False)
        self.assertEqual(csrf.get(gate).status_code,200)
        token = csrf.cookies["csrftoken"].value
        self.assertRedirects(csrf.post(gate,{"password":"synthetic-virman-password","csrfmiddlewaretoken":token}),
                             self.url,fetch_redirect_response=False)
        self.assertEqual(csrf.post(self.url,self.data()).status_code,403)
        self.assertFalse(CashTransfer.objects.exists())

    def test_posts_once_updates_two_ledgers_and_leaves_cari_unchanged(self):
        self.unlock()
        balances = (customer_balances([self.customer.pk]), supplier_balances([self.supplier.pk]))
        data = self.data()
        for _ in range(2):
            self.assertEqual(self.client.post(self.url,data).status_code,302)
        self.assertEqual(CashTransfer.objects.count(),1)
        self.assertEqual(CashEntry.objects.count(),2)
        row = CashTransfer.objects.get()
        outgoing, incoming = self.ledger_pair(row)
        self.assertEqual((outgoing.cashbook, outgoing.direction, outgoing.currency, outgoing.amount),
                         ("RETAIL","OUT","EUR",Decimal("25.50")))
        self.assertEqual((incoming.cashbook, incoming.direction, incoming.currency, incoming.amount),
                         ("WHOLESALE","IN","EUR",Decimal("25.50")))
        self.assertFalse(outgoing.supplier_id or incoming.supplier_id)
        self.assertFalse(getattr(outgoing,"customer_id",None) or getattr(incoming,"customer_id",None))
        self.assertEqual(self.balance("RETAIL"),Decimal("-25.50"))
        self.assertEqual(self.balance("WHOLESALE"),Decimal("25.50"))
        self.assertEqual(self.balance("RETAIL","USD"),0)
        self.assertEqual((customer_balances([self.customer.pk]), supplier_balances([self.supplier.pk])),balances)
        self.assertContains(self.client.get(self.cash_url("RETAIL")),"Virman çıkış")
        self.assertContains(self.client.get(self.cash_url("WHOLESALE")),"Virman giriş")
        self.assertContains(self.client.get(self.url,{"virman":row.pk}),"QA virman")
        self.assertEqual(self.client.post(self.url,{**data,"amount":"99.00"}).status_code,400)
        self.assertEqual(CashEntry.objects.count(),2)
        audit = BusinessChange.objects.filter(category="Kasa hareketi",action="added")
        self.assertEqual(audit.count(),2)
        self.assertEqual(len(set(audit.values_list("operation_id",flat=True))),1)
        # Keep private reason and raw amount out of the ordinary request payload.
        self.assertTrue(AuditLog.objects.filter(path=self.url,method="POST").exists())
        for log in AuditLog.objects.filter(path=self.url,method="POST"):
            self.assertNotIn("QA virman",str(log.details))
            self.assertNotIn("25.50",str(log.details))

    def test_invalid_forms_and_preopening_leave_no_cash_rows(self):
        self.unlock()
        for overrides in (
            {"source":"TOTAL"}, {"destination":"RETAIL"},
            {"currency":"XYZ"}, {"amount":"0"}, {"amount":"-1"},
            {"date":(self.day+timedelta(days=1)).isoformat()}, {"description":" "},
        ):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.client.post(self.url,self.data(**overrides)).status_code,400)
        CashOpeningBalance.objects.create(cashbook="RETAIL",currency="EUR",date=self.day,amount=100,recorded_by=self.user)
        self.assertEqual(self.client.post(self.url,self.data(date=(self.day-timedelta(days=1)).isoformat())).status_code,400)
        self.assertFalse(CashEntry.objects.exists())
        self.assertFalse(CashTransfer.objects.exists())

    def test_reversed_only_as_pair_requires_reason_confirmation_and_keeps_rows(self):
        self.unlock()
        data = self.data()
        self.assertEqual(self.client.post(self.url,data).status_code,302)
        row = CashTransfer.objects.get()
        out, incoming = self.ledger_pair(row)
        for entry in (out,incoming):
            self.client.post(self.cash_url(entry.cashbook),{"action":"undo","entry_id":entry.pk,
                "cashbook":entry.cashbook,"currency":entry.currency,"reason":"Not paired","void_reason":"Not paired"})
            entry.refresh_from_db()
            self.assertIsNone(entry.voided_at)
        for undo in ({"reason":"", "confirm":"1"}, {"reason":"QA undo"}):
            self.client.post(self.url,{"action":"undo","transfer_id":row.pk,**undo})
            out.refresh_from_db()
            incoming.refresh_from_db()
            self.assertIsNone(out.voided_at)
            self.assertIsNone(incoming.voided_at)
        undo = {"action":"undo","transfer_id":row.pk,"reason":"QA paired undo","confirm":"1"}
        for _ in range(2):
            self.assertEqual(self.client.post(self.url,undo).status_code,302)
        out.refresh_from_db()
        incoming.refresh_from_db()
        self.assertEqual(out.voided_at,incoming.voided_at)
        self.assertIsNotNone(out.voided_at)
        self.assertEqual(out.void_reason,incoming.void_reason)
        self.assertEqual(out.voided_by,self.user)
        self.assertEqual(incoming.voided_by,self.user)
        self.assertEqual(self.balance("RETAIL"),0)
        self.assertEqual(self.balance("WHOLESALE"),0)
        self.assertEqual(CashEntry.objects.count(),2)
        self.assertEqual(CashTransfer.objects.count(),1)
        self.assertContains(self.client.get(self.url),"QA paired undo")
        self.assertEqual(self.client.post(self.url,data).status_code,400)
        self.assertEqual(BusinessChange.objects.filter(category="Kasa hareketi",action="edited").count(),2)

    def test_failure_on_second_entry_rolls_back_first_leg(self):
        form = CashTransferForm(self.data())
        self.assertTrue(form.is_valid(),form.errors)
        original = CashEntry.objects.create
        def fail_second(**kwargs):
            if kwargs["direction"] == "IN":
                raise RuntimeError("synthetic failure")
            return original(**kwargs)
        with patch.object(CashEntry.objects,"create",side_effect=fail_second):
            with self.assertRaises(RuntimeError):
                create_cash_transfer(self.user,form.cleaned_data)
        self.assertFalse(CashEntry.objects.exists())
        self.assertFalse(CashTransfer.objects.exists())

    def test_both_bank_directions_count_and_reverse(self):
        self.unlock()
        self.assertEqual(self.client.post(self.url,self.data(destination="BANK",amount="80")).status_code,302)
        outgoing = self.data(source="BANK",destination="WHOLESALE",amount="20")
        self.assertEqual(self.client.post(self.url,outgoing).status_code,302)
        bank_url = reverse("bank_statement")
        stmt = self.client.get(bank_url,{"baslangic":"","bitis":self.day.isoformat(),"kasa":"EUR"})
        self.assertContains(stmt,"Virman giriş")
        self.assertContains(stmt,"Virman çıkış")
        self.assertEqual(stmt.context["totals"][0]["range_in"],Decimal("80"))
        self.assertEqual(stmt.context["totals"][0]["range_out"],Decimal("20"))
        self.assertEqual(stmt.context["totals"][0]["range_net"],Decimal("60"))
        self.assertEqual(stmt.context["totals"][0]["closing"],Decimal("60"))
        self.assertEqual(self.balance("BANK"),Decimal("60"))
        row = CashTransfer.objects.get(submission_key=outgoing["submission_key"])
        self.client.post(self.cash_url("BANK"),{"action":"undo","entry_id":row.source_entry_id,
            "cashbook":"BANK","currency":"EUR","reason":"Single bank reversal"})
        self.assertIsNone(CashEntry.objects.get(pk=row.source_entry_id).voided_at)
        self.client.post(self.url,{"action":"undo","transfer_id":row.pk,"reason":"Pair bank rollback","confirm":"1"})
        self.assertEqual(self.balance("BANK"),Decimal("80"))
        self.assertEqual(self.balance("WHOLESALE"),0)
        self.assertEqual(CashEntry.objects.count(),4)
