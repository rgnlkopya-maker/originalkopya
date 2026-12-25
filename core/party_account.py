from datetime import date
from io import BytesIO
from urllib.parse import urlencode

from django import forms
from django.core.paginator import Paginator
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import render


class AccountPeriod(forms.Form):
    start = forms.DateField(label="Başlangıç", required=False, input_formats=["%Y-%m-%d"])
    end = forms.DateField(label="Bitiş", required=False, input_formats=["%Y-%m-%d"])

    def clean(self):
        values = super().clean()
        start, end = values.get("start"), values.get("end")
        if start and end and start > end:
            raise forms.ValidationError("Başlangıç tarihi bitiş tarihinden sonra olamaz.")
        return values


def account_query(params, is_supplier):
    values = {} if is_supplier else {"gorunum": "cari"}
    values.update((key, params[key]) for key in ("start", "end") if params.get(key))
    return urlencode(values)


def statement_invoice_items(items):
    """Calculate displayed line details from the immutable posted invoice snapshot."""
    from decimal import Decimal, InvalidOperation, ROUND_HALF_UP, localcontext
    result = []
    for source in items or ():
        if not isinstance(source, dict):
            continue
        item = dict(source)
        item.update(vat_known=False, gross_known=False)
        try:
            vat = Decimal(str(item["vat"]))
            if not vat.is_finite() or not 0 <= vat <= 100:
                raise ValueError("Invalid VAT")
            item.update(vat_known=True, vat_rate=vat)
            quantity = Decimal(str(item["quantity"]))
            price = Decimal(str(item["unit_price"]))
            if not quantity.is_finite() or not price.is_finite() or quantity <= 0 or price < 0:
                raise ValueError("Invalid quantity or price")
            with localcontext() as ctx:
                ctx.prec = 40
                gross = (quantity * price * (1 + vat / Decimal(100))).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP)
            item.update(gross_known=True, gross_total=gross)
        except (KeyError, InvalidOperation, ValueError, TypeError, OverflowError):
            pass
        result.append(item)
    return result


def ledger_rows(rows, is_supplier):
    """Read existing accounting effects, never post or alter an entry.

    Accumulate oldest first across the full history
    before filtering or pagination; currencies must never be added together.
    """
    from collections import defaultdict
    from decimal import Decimal
    zero = Decimal(0)
    balances = defaultdict(Decimal)
    result = []
    # Stable same-day ordering by the actual recording time when available.
    def chronology(row):
        stamp = row.get("sequence_at")
        return (row.get("date") or date.min, stamp.timestamp() if stamp else float("-inf"))

    for source in sorted(reversed(rows), key=chronology):
        row = dict(source)
        if row.get("debit_items"):
            row["debit_items"] = statement_invoice_items(row["debit_items"])
        if is_supplier:
            # Supplier purchase increases our payable, payment reduces it.
            effect = (row.get("paid") or zero) - (row.get("debt") or zero)
        else:
            effect = row.get("amount") or zero
        currency = (row.get("currency") or "").strip().upper()
        if currency in ("TL", "₺"):
            currency = "TRY"
        balances[currency] += effect
        row.update(ledger_debit=max(effect, zero), ledger_credit=max(-effect, zero),
                   ledger_balance=balances[currency])
        result.append(row)
    return result


def _excel(rows, is_supplier, filename):
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Cari Hesap Hareketleri"
    if is_supplier:
        headers = ("Tarih", "İşlem", "Malzeme / Evrak", "Açıklama", "Miktar", "Birim",
                   "Birim Fiyat", "Alacak", "Borç", "Bakiye", "Para Birimi")
        widths = (15, 22, 34, 42, 12, 12, 16, 17, 17, 17, 15)
    else:
        headers = ("Tarih", "İşlem", "Belge", "Yöntem", "Alacak", "Borç", "Bakiye", "Para Birimi", "Açıklama / Fatura Kalemleri")
        widths = (15, 24, 20, 17, 17, 17, 17, 15, 60)
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="253E72")

    def invoice_items(items):
        return "\n".join(
            f"{item.get('description', '')} · {item.get('quantity', '')} "
            f"{item.get('unit', '')} × {item.get('unit_price', '')}"
            + (f" · KDV %{item['vat_rate']:f}" if item.get("vat_known") else "")
            + (f" · Satır toplamı {item['gross_total']:f}" if item.get("gross_known") else "")
            for item in items
        )

    for row_number, row in enumerate(rows, 2):
        prefix = tuple(row.get(k) for k in ("date", "kind", "reference"))
        money = tuple(row.get(k) for k in ("ledger_credit", "ledger_debit", "ledger_balance"))
        if is_supplier:
            description = "\n".join(filter(None, [row.get("description"), row.get("void_text")]))
            values = prefix + (description,) + tuple(row.get(k) for k in ("quantity", "unit", "unit_price")) + money + (row.get("currency"),)
        else:
            details = [row.get("description"), row.get("void_text"), invoice_items(row.get("debit_items") or [])]
            if row.get("status") not in (None, "", "Cariye Aktarıldı", "Kaydedildi"):
                details.append(row["status"])
            if row.get("unposted_amount"):
                details.append(f"Cariye işlenmedi: {row['unposted_amount']} {row.get('currency', '')}")
            values = prefix + (row.get("method"),) + money + (row.get("currency"), "\n".join(filter(None, details)))
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v for v in values])
        for cell in sheet[row_number]:
            if isinstance(cell.value, str):
                # All customer-entered labels and notes must remain plain text.
                cell.data_type = "s"
                if "\n" in cell.value:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
            elif isinstance(cell.value, date):
                cell.number_format = "dd.mm.yyyy"
        for col in ((7, 8, 9, 10) if is_supplier else (5, 6, 7)):
            cell = sheet.cell(row_number, col)
            cell.number_format = '#,##0.00##' if is_supplier and col == 7 else '#,##0.00'
    for col, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def render_account(request, rows, *, template, name, is_supplier=False, **extra):
    rows = ledger_rows(rows, is_supplier)
    params = request.GET
    period = AccountPeriod({key: params.get(key, "") for key in ("start", "end")})
    valid = period.is_valid()
    start = period.cleaned_data.get("start") if valid else None
    end = period.cleaned_data.get("end") if valid else None
    if not valid:
        rows = []
    elif start or end:
        rows = [row for row in rows if row["date"] is not None
                and (not start or start <= row["date"]) and (not end or row["date"] <= end)]
    query = account_query(params, is_supplier)
    mode = params.get("format") if request.method == "GET" else None
    if mode in {"excel", "print"} and not valid:
        return HttpResponseBadRequest("Tarih aralığı geçersiz.")
    if mode == "excel":
        return _excel(rows, is_supplier, "tedarikci-cari-hareketler.xlsx" if is_supplier else "musteri-cari-hareketler.xlsx")
    from collections import defaultdict
    from decimal import Decimal
    totals = defaultdict(Decimal)
    for row in rows:
        totals[row["currency"]] += ((row.get("debt") or Decimal(0)) - (row.get("paid") or Decimal(0))) if is_supplier else (row.get("amount") or Decimal(0))
    context = {
        "period_balances": [{"currency":"TL" if key=="TRY" else key,"amount":value} for key,value in sorted(totals.items())],
        **extra, "party_name": name, "is_supplier": is_supplier, "period": period,
        "start": start, "end": end, "account_query_prefix": query + "&" if query else "",
    }
    if mode == "print":
        return render(request, "party_account/print.html", {**context, "rows": rows, "print_mode": True})
    page = Paginator(rows, 50).get_page(params.get("sayfa"))
    return render(request, template, {**context, "page": page, "rows": page})
