from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal

from .account import _account_rows


def _card_date(raw):
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except (TypeError, ValueError):
        return None


def supplier_card_summary(supplier, params):
    start, end = (_card_date(params.get(key)) for key in ("start", "end"))
    error = None
    if any(params.get(key) and value is None for key, value in (("start", start), ("end", end))):
        error = "Geçerli bir tarih seçin."
    elif start and end and start > end:
        error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."

    rows = [
        row for row in _account_rows(supplier)
        if (not start or (row["date"] and row["date"] >= start)) and (not end or (row["date"] and row["date"] <= end))
    ] if not error else []
    debits = [row for row in rows if "debt" in row]
    purchases = [row for row in debits if row["kind"] == "Mal alışı"]
    payments = [row for row in rows if "paid" in row]
    materials = Counter(row["reference"] for row in purchases)
    units = Counter(row["unit"] for row in purchases)
    days = Counter(row["date"] for row in debits)
    invoice_lines = supplier.purchase_invoices.filter(cari_posted=True, deleted_at__isnull=True).prefetch_related("lines")
    if error:
        invoice_lines = invoice_lines.none()
    if start:
        invoice_lines = invoice_lines.filter(invoice_date__gte=start)
    if end:
        invoice_lines = invoice_lines.filter(invoice_date__lte=end)
    for invoice in invoice_lines:
        for line in invoice.lines.all():
            if line.material_id:
                materials[line.description] += 1
            if line.material_unit:
                units[line.material_unit] += 1
    currencies = defaultdict(lambda: {"purchases": Decimal("0"), "paid": Decimal("0")})
    for row in debits:
        currencies[row["currency"]]["purchases"] += row["debt"]
    for row in payments:
        currencies[row["currency"]]["paid"] += row["paid"]

    newest = debits[0] if debits else None
    return {
        "start": start.isoformat() if start else "",
        "end": end.isoformat() if end else "",
        "date_error": error,
        "purchase_count": len(purchases),
        "invoice_count": sum(row["kind"] == "Alış faturası" for row in debits),
        "debit_count": len(debits),
        "material_count": len(materials),
        "cash_count": sum(row["kind"] == "Kasa ödemesi" for row in payments),
        "instrument_count": sum(row["kind"] != "Kasa ödemesi" for row in payments),
        "purchase_dates": sorted(days),
        "last_material": newest["reference"] if newest else None,
        "top_materials": materials.most_common(3),
        "units": units.most_common(),
        "currency_totals": [{"code": code, **values} for code, values in sorted(currencies.items())],
        "purchase_chart": [{"date": key.strftime("%d.%m.%Y"), "count": days[key]} for key in sorted(days)],
        "purchase_rows": debits[:100],
    }
