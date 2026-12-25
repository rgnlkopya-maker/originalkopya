from datetime import date, datetime, timezone
from decimal import Decimal
from django.template.loader import render_to_string
from django.test import SimpleTestCase, RequestFactory
from core.party_account import ledger_rows, render_account, statement_invoice_items
from io import BytesIO
from openpyxl import load_workbook


class CariTableLayoutTests(SimpleTestCase):
    def render_table(self, rows, **kwargs):
        return render_to_string("party_account/_table.html", {"rows": ledger_rows(rows, kwargs.get("is_supplier", False)), **kwargs})

    def test_posted_invoice_no_status_column_and_readable_items(self):
        row = dict(date=date(2026, 12, 18), kind="Satış faturası", reference="FT-QA",
                   invoice_link="/invoice/1/", currency="TRY", status="Cariye Aktarıldı",
                   amount=Decimal("25300"), debit_items=[
                       dict(description="SERI-QA · 8100", quantity=1, unit="Adet", unit_price=Decimal("23000"), vat="10")])
        for print_mode in (False, True):
            html = self.render_table([row], print_mode=print_mode)
            self.assertEqual(html.count('scope="col"'), 7)
            self.assertNotIn('>Durum</th>', html)
            self.assertNotIn("Cariye Aktarıldı", html)
            self.assertIn('colspan="6"', html)
            self.assertNotIn('>Vade</th>', html)
            self.assertIn('class="cari-items-gutter"', html)
            self.assertIn("Mal / Hizmet", html)
            self.assertIn("%10", html)
            self.assertIn("Satır toplamı", html)
            self.assertIn('class="cari-item-total">25.300,00 TL', html)
            self.assertIn('class="cari-invoice-items"', html)
            self.assertIn('SERI-QA · 8100', html)
            self.assertIn("23.000,00 TL", html)
            self.assertIn("25.300,00 TL", html)

    def test_reversal_information_and_action_preserved(self):
        row = dict(date=date(2026, 12, 25), kind="Tahsilat", currency="TRY",
                   method="Nakit", status="Geri alındı", amount=0,
                   void_text="İptal nedeni", undo_url="/undo/")
        html = self.render_table([row])
        self.assertIn("Geri alındı", html)
        self.assertIn("İptal nedeni", html)
        self.assertIn('action="/undo/"', html)
        printed = self.render_table([row], print_mode=True)
        self.assertIn("İptal nedeni", printed)
        self.assertNotIn('action="/undo/"', printed)

    def test_supplier_and_empty_table_keep_column_alignment(self):
        supplier = self.render_table([dict(date=date(2026, 12, 25), kind="Alış",
                                            currency="TRY", debt=100, paid=20)], is_supplier=True)
        self.assertEqual(supplier.count('scope="col"'), 7)
        self.assertIn("Alacak", supplier)
        self.assertIn("Borç", supplier)
        self.assertIn("-80,00 TL", supplier)
        self.assertIn('colspan="7"', self.render_table([]))
        self.assertIn('colspan="7"', self.render_table([], is_supplier=True))

    def test_customer_running_balance_currency_and_reversal(self):
        rows = [
            dict(date=date(2026, 12, 25), currency="TRY", amount=0, cari_effect=0),
            dict(date=date(2026, 12, 24), currency="TL", amount=Decimal("-30"), cari_effect=Decimal("-30")),
            dict(date=date(2026, 12, 23), currency="EUR", amount=Decimal("50"), cari_effect=Decimal("50")),
            dict(date=date(2026, 12, 18), currency="TRY", amount=Decimal("100"), cari_effect=Decimal("100")),
        ]
        actual = ledger_rows(rows, False)
        self.assertEqual([r["ledger_balance"] for r in actual], [100, 50, 70, 70])
        self.assertEqual(actual[2]["ledger_credit"], 30)
        self.assertEqual(actual[2]["ledger_debit"], 0)
        self.assertEqual(actual[0]["ledger_debit"], 100)
        self.assertNotIn("ledger_balance", rows[0])

    def test_supplier_runs_in_reverse_direction(self):
        rows = [
            dict(date=date(2026, 12, 25), currency="TRY", paid=Decimal("30")),
            dict(date=date(2026, 12, 24), currency="TRY", debt=Decimal("100")),
        ]
        actual = ledger_rows(rows, True)
        self.assertEqual([r["ledger_balance"] for r in actual], [-100, -70])
        self.assertEqual(actual[1]["ledger_debit"], 30)
        self.assertEqual(actual[0]["ledger_credit"], 100)

    def test_filter_keeps_prior_balance_in_excel_and_print(self):
        rows = [
            dict(date=date(2026, 12, 25), currency="TRY", amount=Decimal("-30"), cari_effect=Decimal("-30"), kind="Tahsilat"),
            dict(date=date(2026, 12, 18), currency="TRY", amount=Decimal("100"), cari_effect=Decimal("100"), kind="Satış"),
        ]
        excel = render_account(RequestFactory().get("/", {"start": "2026-12-25", "format": "excel"}),
                               rows, template="party_account/print.html", name="QA")
        sheet = load_workbook(BytesIO(excel.content)).active
        values = list(sheet.values)
        self.assertEqual(len(values), 2)
        self.assertEqual(values[0][4:7], ("Alacak", "Borç", "Bakiye"))
        self.assertEqual(values[1][4:7], (30, 0, 70))
        printed = render_account(RequestFactory().get("/", {"start": "2026-12-25", "format": "print"}),
                                 rows, template="party_account/print.html", name="QA")
        self.assertContains(printed, "70,00 TL")
        self.assertNotContains(printed, "100,00 TL")

    def test_vat_gross_calculates_from_snapshot_and_does_not_mutate(self):
        raw = [dict(description="Malzeme", quantity="2.5", unit_price="100", vat="20"),
               dict(description="KDV sıfır", quantity="2", unit_price="40", vat="0"),
               dict(description="Eski kayıt", quantity="1", unit_price="50"),
               dict(description="Hatalı veri", quantity="1", unit_price="50", vat="NaN")]
        details = statement_invoice_items(raw)
        self.assertEqual(details[0]["gross_total"], Decimal("300.00"))
        self.assertEqual(details[1]["gross_total"], Decimal("80.00"))
        self.assertTrue(details[1]["vat_known"])
        self.assertFalse(details[2]["gross_known"])
        self.assertFalse(details[3]["vat_known"])
        self.assertNotIn("gross_total", raw[0])

    def test_same_day_new_record_at_bottom_and_no_due_column(self):
        day = date(2026, 12, 25)
        older = dict(date=day, sequence_at=datetime(2026, 12, 25, 8, tzinfo=timezone.utc),
                     currency="TRY", reference="FT-QA", amount=Decimal("100"), cari_effect=Decimal("100"))
        newer = dict(date=day, sequence_at=datetime(2026, 12, 25, 9, tzinfo=timezone.utc),
                     currency="TRY", reference="Tahsilat #1", method="Nakit",
                     due=date(2027, 1, 1), amount=Decimal("-20"), cari_effect=Decimal("-20"))
        actual = ledger_rows([older, newer], False)
        self.assertEqual([r["reference"] for r in actual], ["FT-QA", "Tahsilat #1"])
        self.assertEqual([r["ledger_balance"] for r in actual], [100, 80])
        html = self.render_table([older, newer])
        self.assertLess(html.index("FT-QA"), html.index("Tahsilat #1"))
        self.assertNotIn(">Vade</th>", html)
        self.assertNotIn("01.01.2027", html)
        response = render_account(RequestFactory().get("/", {"format": "excel"}),
                                  [older, newer], template="party_account/print.html", name="QA")
        sheet = list(load_workbook(BytesIO(response.content)).active.values)
        self.assertNotIn("Vade", sheet[0])
        self.assertEqual([r[2] for r in sheet[1:]], ["FT-QA", "Tahsilat #1"])
