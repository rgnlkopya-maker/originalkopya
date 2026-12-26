"""Audit metadata and explicit snapshots for carefully scoped bulk replacement paths."""
import json
from collections import Counter
from decimal import Decimal, InvalidOperation


def target_for(obj):
    kind = type(obj).__name__
    if kind in {"Order", "Musteri", "ProductCard", "ShowroomDraft", "InvoiceDraft",
                "StandaloneInvoice", "NegotiableInstrument", "CashEntry", "User"}:
        return kind, obj.pk
    if kind in {"OrderEvent", "OrderImage", "OrderVideo", "ShipmentPlan", "ShippingBoxItem",
                "InvoiceFreeDelivery", "LegacyInvoiceAcknowledgement", "OrderFinancialSnapshot",
                "ShipmentFinancialSnapshot"} and obj.order_id:
        return "Order", obj.order_id
    if kind == "ShowroomPayment":
        return "ShowroomDraft", obj.draft_id
    if kind in {"InvoiceLine", "InvoiceManualLine", "BizimHesapInvoiceTransfer", "ParasutInvoiceTransfer"}:
        return "InvoiceDraft", obj.invoice_id
    if kind in {"StandaloneInvoiceLine", "StandaloneInvoiceTransfer"}:
        return "StandaloneInvoice", obj.invoice_id
    if kind in {"InstrumentMovement", "InstrumentEndorser", "InstrumentCariCorrection"}:
        return "NegotiableInstrument", obj.instrument_id
    if kind in {"UserProfile", "UserAccess", "AttendanceDevice", "AttendanceRecord",
                "AttendancePeriodNote", "AnnualLeaveOpeningUsage", "SalaryPeriod", "SalaryProfile",
                "SalaryRate", "SalaryPaymentPlan"}:
        return "User", obj.user_id
    if kind == "SalaryTransaction":
        return "User", obj.period.user_id
    if kind == "AttendanceAccountingMark":
        return "User", obj.record.user_id
    if kind == "CustomerPricingRule":
        return "Musteri", obj.customer_id
    if kind == "CustomerInvoiceDebit":
        return "Musteri", obj.customer_id
    if kind == "Supplier":
        return "Supplier", obj.pk
    if kind == "SupplierPurchase":
        return "Supplier", obj.supplier_id
    if kind == "PurchaseInvoice":
        return "PurchaseInvoice", obj.pk
    if kind == "PurchaseInvoiceLine":
        return "PurchaseInvoice", obj.invoice_id
    if kind == "ProductMaterial":
        return "ProductCard", obj.product_card_id
    return "", None


def is_finance_event(obj):
    from product_cards.finance_views import FINANCE_STAGE, FINANCIAL_MOVEMENT_LABELS
    return obj.stage == FINANCE_STAGE and obj.value in FINANCIAL_MOVEMENT_LABELS


def write_finance_event(action, obj):
    from .business_history import _write
    from product_cards.finance_views import FINANCIAL_MOVEMENT_LABELS

    label = FINANCIAL_MOVEMENT_LABELS[obj.value]
    fields = [{"label": "İşlem", "after": label}]
    # Only recognized financial values, parsed to numbers: do not copy JSON payload or note.
    try:
        data = json.loads(obj.new_value or "{}")
    except (ValueError, TypeError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    for key, name in (("amount", "Tutar"), ("tl_amount", "TL karşılığı"), ("usd_try", "USD kuru")):
        value = data.get(key)
        try:
            amount = Decimal(str(value))
            if not amount.is_finite() or abs(amount) > Decimal("1e18") or abs(amount.as_tuple().exponent) > 30:
                continue
        except (InvalidOperation, ValueError, TypeError):
            continue
        fields.append({"label": name, "after": format(amount, "f").replace(".", ",")[:80]})
    if data.get("currency") in ("TRY", "USD", "EUR", "GBP"):
        fields.append({"label": "Para birimi", "after": "TL" if data["currency"] == "TRY" else data["currency"]})
    ref = obj.order.siparis_numarasi or f"#{obj.order_id}"
    _write(action, obj, fields, "default", (ref, f"{ref} — {label}"), "Sipariş finans hareketi")


REPLACEMENT_ROUTES = {"showroom_draft_autosave", "showroom_edit_save", "showroom_draft_action"}
INVOICE_ROUTES = {"standalone_invoice_create", "standalone_invoice_edit",
                  "proforma_invoice_create", "proforma_invoice_edit"}


def skip_replacement_signal(kind, context):
    from .business_history_extra import route
    return ((kind == "ShowroomPayment" and route(context) in REPLACEMENT_ROUTES)
            or (kind == "StandaloneInvoiceLine" and route(context) in INVOICE_ROUTES))


def _row_tuples(queryset, field_names):
    return Counter(queryset.order_by().values_list(*field_names))


def _in_scope():
    from .business_history import _scope
    return _scope.get() is not None


def folio_snapshot(draft):
    if not _in_scope():
        return None
    # Notes are kept only in memory to detect note-only edits, never written to the log.
    return (
        draft.currency, draft.status,
        _row_tuples(draft.payments, ("entry_type", "method", "amount", "payment_date", "due_date", "note")),
        _row_tuples(draft.items, ("product_card__urun__kod", "color", "size", "quantity", "unit_price", "discount_selected", "description")),
    )


def invoice_snapshot(invoice):
    if not _in_scope():
        return None
    return (invoice.currency, _row_tuples(invoice.lines, (
        "order__siparis_numarasi", "quantity", "unit", "unit_price", "vat_rate", "description",
    )))


def _fmt(value):
    from datetime import date
    if value is None or value == "":
        return "Boş"
    if isinstance(value, Decimal):
        return format(value, "f").replace(".", ",")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, bool):
        return "Evet" if value else "Hayır"
    return str(value)[:200]


def _changes(before, after, old_currency, new_currency, fields, labels, private_index, match_indices, cash_status=None):
    """Multiset subtraction preserves duplicate legitimate rows and ignores DB row-ID churn."""
    # Currency changes alter the economic meaning of a monetary row.
    if old_currency == new_currency:
        removed, added = before - after, after - before
    else:
        removed, added = before, after
    def display(row, curr):
        values = {}
        for i, (label, lookup) in enumerate(zip(fields, labels)):
            value = row[i]
            values[label] = _fmt(lookup.get(value, value) if lookup else value)
        values["Para birimi"] = _fmt("TL" if curr == "TRY" else curr)
        return values

    def key(row):
        return tuple(row[i] for i in match_indices)

    # Only pair uniquely identified changed rows, never guess across duplicates.
    for old in list(removed):
        possible = [new for new in added if added[new] and key(old) == key(new)]
        if removed[old] != 1 or len(possible) != 1 or added[possible[0]] != 1:
            continue
        new = possible[0]
        if sum(removed[r] for r in removed if key(r) == key(new)) != 1:
            continue
        old_labels, new_labels = display(old, old_currency), display(new, new_currency)
        changed = [{"label": label, "before": old_labels[label], "after": new_labels[label]} for label in old_labels
                   if old_labels[label] != new_labels[label]]
        if private_index is not None and old[private_index] != new[private_index]:
            changed.append({"label": "Açıklama / not", "private": True})
        if cash_status and old[0:2] == ("COLLECTION", "CASH"):
            # TOTAL is the existing legacy combined cash source, not the retail/wholesale drawers.
            was = old[2] if cash_status[0] in {"APPROVED", "TRANSFERRED"} and old[3] else Decimal(0)
            now = new[2] if cash_status[1] in {"APPROVED", "TRANSFERRED"} and new[3] else Decimal(0)
            if was != now or old_currency != new_currency:
                changed.append({"label": "Toplam kasa tahsilatı", "before": f"{_fmt(was)} {old_currency}",
                                "after": f"{_fmt(now)} {new_currency}"})
        if changed:
            # Show the stable identifying fields too, so the altered row is recognizable.
            changed += [{"label": fields[i], "before": old_labels[fields[i]], "after": new_labels[fields[i]]}
                        for i in match_indices if i < len(fields) and fields[i] not in {f["label"] for f in changed}]
            yield "edited", changed
        removed[old] = 0
        added[new] = 0

    for action, rows, curr in (("deleted", removed, old_currency), ("added", added, new_currency)):
        for row, count in rows.items():
            if not count:
                continue
            values = [{"label": label, "after": value} for label, value in display(row, curr).items()]
            if private_index is not None and row[private_index]:
                values.append({"label": "Açıklama / not", "private": True})
            values.append({"label": "Aynı satır adedi", "after": str(count)})
            if cash_status and row[0:2] == ("COLLECTION", "CASH") and row[3]:
                status = cash_status[0 if action == "deleted" else 1]
                if status in {"APPROVED", "TRANSFERRED"}:
                    values.append({"label": "Toplam kasa tahsilatı", "after": f"{_fmt(row[2] * count)} {curr}"})
            yield action, values


def record_folio_snapshot(draft, before, *, deleted=False):
    if before is None:
        return
    from .business_history import _write
    from product_cards.payment_models import ShowroomPayment
    currency, status, payments, items = before
    after_currency, after_status, after_payments, after_items = (currency, status, Counter(), Counter()) if deleted else folio_snapshot(draft)
    for action, fields in _changes(payments, after_payments, currency, after_currency,
            ("Kayıt türü", "Ödeme türü", "Tutar", "Tahsilat tarihi", "Vade tarihi"),
            (dict(ShowroomPayment.ENTRY_CHOICES), dict(ShowroomPayment.METHOD_CHOICES), None, None, None), 5, (0, 1, 3, 4), (status, after_status)):
        _write(action, draft, fields, "default", (f"Föy #{draft.pk}", f"Föy #{draft.pk} — tahsilat / ödeme sözü satırı"),
               "Föy tahsilatı / ödeme sözü")
    for action, fields in _changes(items, after_items, currency, after_currency,
            ("Ürün kodu", "Renk", "Beden", "Adet", "Birim fiyat", "İndirim seçimi"),
            (None,) * 6, 6, (0, 1, 2)):
        _write(action, draft, fields, "default", (f"Föy #{draft.pk}", f"Föy #{draft.pk} — ürün satırı"),
               "Föy ürün satırı")


def record_invoice_snapshot(invoice, before):
    if before is None:
        return
    from .business_history import _write
    from .business_history_extra import label_for
    old_curr, old_rows = before
    new_curr, new_rows = invoice_snapshot(invoice)
    ref, label = label_for(invoice)
    for action, fields in _changes(old_rows, new_rows, old_curr, new_curr,
            ("Bağlı sipariş", "Miktar", "Birim", "Birim fiyat", "KDV oranı"), (None,) * 5, 5, (0, 2, 5)):
        _write(action, invoice, fields, "default", (ref, f"{label.removesuffix(' kaydı')} — fatura satırı"),
               "Fatura kalemi")
