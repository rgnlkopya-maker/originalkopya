"""Read-only, per-currency balances for the active directory page."""
from collections import defaultdict
from decimal import Decimal, localcontext

from django.db.models import Sum


def _aggregate(totals, queryset, party_key, currency_key, amount_key, sign):
    grouped = queryset.order_by().values(party_key, currency_key).annotate(total=Sum(amount_key))
    for row in grouped:
        currency = (row[currency_key] or "").strip().upper()
        if currency in {"TL", "₺"}:
            currency = "TRY"
        if row["total"] is not None:
            with localcontext() as ctx:
                ctx.prec = 50
                totals[row[party_key]][currency] += row["total"] * sign


def _display(totals, positive, negative):
    order = {"TRY": 0, "USD": 1, "EUR": 2, "GBP": 3}
    return {
        party: [
            {"currency": "TL" if code == "TRY" else code or "Para birimi yok",
             "amount": value if negative is None else value.copy_abs(),
             "state": positive if value > 0 else (negative or "") if value < 0 else "Denk",
             "tone": "plus" if value > 0 else "minus" if value < 0 else "zero"}
            for code, value in sorted(values.items(), key=lambda entry: (order.get(entry[0], 9), entry[0]))
        ]
        for party, values in totals.items()
    }


def supplier_balances(ids):
    from django.db.models import F
    from suppliers.models import PurchaseInvoice, SupplierPurchase
    from core.models import CashEntry
    from .cari_instruments import supplier_credits
    totals = defaultdict(lambda: defaultdict(Decimal))
    if not ids:
        return {}
    _aggregate(totals, PurchaseInvoice.objects.filter(supplier_id__in=ids, cari_posted=True, deleted_at__isnull=True)
               .annotate(invoice_amount=F("subtotal") + F("vat")),
               "supplier_id", "currency", "invoice_amount", 1)
    _aggregate(totals, SupplierPurchase.objects.filter(supplier_id__in=ids),
               "supplier_id", "currency", "total", 1)
    _aggregate(totals, CashEntry.objects.filter(supplier_id__in=ids, voided_at__isnull=True, direction="OUT"),
               "supplier_id", "currency", "amount", -1)
    _aggregate(totals, supplier_credits().filter(supplier_id__in=ids), "supplier_id", "currency", "amount", -1)
    return _display(totals, "", None)

def customer_balances(ids):
    from product_cards.invoice_models import CustomerInvoiceDebit
    from core.models import Musteri, CashEntry
    from .cari_instruments import customer_credits
    totals = defaultdict(lambda: defaultdict(Decimal))
    for customer in Musteri.objects.filter(pk__in=ids).exclude(currency=""):
        totals[customer.pk][customer.currency] = Decimal(0)
    _aggregate(totals, CustomerInvoiceDebit.objects.filter(customer_id__in=ids, active=True),
               "customer_id", "currency", "amount", 1)
    _aggregate(totals, CashEntry.objects.filter(customer_id__in=ids, voided_at__isnull=True, direction="IN"),
               "customer_id", "currency", "amount", -1)
    _aggregate(totals, customer_credits().filter(customer_id__in=ids), "customer_id", "currency", "amount", -1)
    balances = _display(totals, "", None)
    for entries in balances.values():
        for entry in entries:
            entry["state"] = ""
    return balances
