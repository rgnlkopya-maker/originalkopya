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
                   "Birim Fiyat", "Alış Tutarı", "Ödeme Tutarı", "Para Birimi")
        widths = (15, 22, 34, 42, 12, 12, 16, 17, 17, 15)
    else:
        headers = ("Tarih", "İşlem", "Belge", "Yöntem", "Vade", "Durum", "Tutar", "Para Birimi", "Açıklama / Fatura Kalemleri")
        widths = (15, 24, 20, 17, 15, 22, 17, 15, 60)
    sheet.append(headers)
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="253E72")

    def invoice_items(items):
        return "\n".join(
            f"{item.get('description', '')} · {item.get('quantity', '')} "
            f"{item.get('unit', '')} × {item.get('unit_price', '')}"
            for item in items
        )

    for row_number, row in enumerate(rows, 2):
        prefix = tuple(row.get(k) for k in ("date", "kind", "reference"))
        if is_supplier:
            description = "\n".join(filter(None,[row.get("description"),row.get("void_text")]))
            values = prefix + (description,) + tuple(row.get(k) for k in (
                "quantity", "unit", "unit_price", "debt", "paid", "currency"))
        else:
            values = prefix + tuple(row.get(k) for k in ("method", "due", "status", "amount", "currency"))
            values += ("\n".join(filter(None,[row.get("description"),row.get("void_text"),invoice_items(row.get("debit_items") or [])])),)
        sheet.append([ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v for v in values])
        for cell in sheet[row_number]:
            if isinstance(cell.value, str):
                # All customer-entered labels and notes must remain plain text.
                cell.data_type = "s"
                if "\n" in cell.value:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
            elif isinstance(cell.value, date):
                cell.number_format = "dd.mm.yyyy"
        for col in ((7, 8, 9) if is_supplier else (7,)):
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
