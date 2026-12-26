"""Management-only summary of existing financial records; no posting or mutation."""
from collections import defaultdict
from decimal import Decimal, localcontext

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Sum
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app_settings.access import has_full_access
from suppliers.models import Supplier
from .cash_views import CASHBOOKS, VISIBLE_CASHBOOKS, cash_day
from .instrument_models import NegotiableInstrument
from .models import CashEntry, Musteri
from .party_balances import customer_balances, supplier_balances
from .shipment_overview_views import shipment_overview_context


def _money_rows(totals):
    order = {label: i for i, (_, label) in enumerate(CashEntry.CURRENCIES)}
    return [
        {"label": label, "amount": totals[label]}
        for label in sorted(totals, key=lambda key: (order.get(key, len(order)), key))
    ]


def _split_party_balances(by_party):
    # Use the same posted movements as the existing party directories.
    # Positive and negative balances are split per party/currency, never
    # netted across different customers, suppliers or currencies.
    positive, negative = defaultdict(Decimal), defaultdict(Decimal)
    for rows in by_party.values():
        for row in rows:
            if row["tone"] == "plus":
                positive[row["currency"]] += abs(row["amount"])
            elif row["tone"] == "minus":
                negative[row["currency"]] += abs(row["amount"])
    return _money_rows(positive), _money_rows(negative)


def _instrument_summary(queryset):
    amounts = defaultdict(Decimal)
    count = 0
    for row in queryset.order_by().values("currency").annotate(total=Sum("amount"), count=Count("pk")):
        currency = (row["currency"] or "").strip().upper()
        label = "TL" if currency in {"TRY", "TL", "₺"} else currency or "Para birimi yok"
        amounts[label] += row["total"]
        count += row["count"]
    return {"amounts": _money_rows(amounts), "count": count}


def _cash_card(book, today):
    balances = []
    for row in cash_day(today, cashbook=book)[1]:
        # cash_day uses cumulative movement net without a seed for these books.
        # Never imply that this net is a verified opening or actual balance.
        balances.append({
            "code": row["code"],
            "label": row["label"],
            "amount": row["closing"],
            "is_balance": row["seed_date"] is not None and row["closing"] is not None,
        })
    return {"code": book, "label": CASHBOOKS[book], "balances": balances}


def _position(today):
    receivables, customer_credit = _split_party_balances(
        customer_balances(list(Musteri.objects.order_by().values_list("pk", flat=True)))
    )
    payables, supplier_credit = _split_party_balances(
        supplier_balances(list(Supplier.objects.order_by().values_list("pk", flat=True)))
    )
    cash = [_cash_card(book, today) for book in VISIBLE_CASHBOOKS if book != "BANK"]
    documents = NegotiableInstrument.objects.filter(amount__gt=0)
    return {
        "today": today,
        "cash": cash,
        "bank_cards": [_cash_card("BANK", today)],
        "receivables": receivables,
        "payables": payables,
        "customer_credit": customer_credit,
        "supplier_credit": supplier_credit,
        "portfolio": _instrument_summary(documents.filter(direction="IN", status="PORTFOLIO")),
        "at_bank": _instrument_summary(documents.filter(direction="IN", status="BANK")),
        # An endorsed own cheque/note is still due until actually paid.
        "outgoing": _instrument_summary(documents.filter(direction="OUT", status__in=("ISSUED", "ENDORSED"))),
    }


@login_required
@never_cache
@require_safe
def financial_position(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    with localcontext() as ctx:
        ctx.prec = 50
        position = _position(timezone.localdate())
    return render(request, "reports/financial_position.html", {
        **position, **shipment_overview_context(request),
    })
