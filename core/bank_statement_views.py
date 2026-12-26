"""Read the existing BANK cash entries as a date-filtered statement."""
from decimal import Decimal
from urllib.parse import urlencode

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q, Sum
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app_settings.access import has_full_access
from .cash_views import cash_day
from .models import CashEntry


class BankStatementFilter(forms.Form):
    baslangic = forms.DateField(
        label="Başlangıç", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type":"date", "class":"form-control"}),
    )
    bitis = forms.DateField(
        label="Bitiş", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type":"date", "class":"form-control"}),
    )
    kasa = forms.ChoiceField(
        label="Para birimi", required=False, choices=[("", "Tümü"), *CashEntry.CURRENCIES],
        widget=forms.Select(attrs={"class":"form-select"}),
    )

    def clean(self):
        values = super().clean()
        today = timezone.localdate()
        start, end = values.get("baslangic"), values.get("bitis") or today
        if end > today:
            self.add_error("bitis", "Bitiş tarihi bugünden sonra olamaz.")
        if start and start > end:
            self.add_error("baslangic", "Başlangıç tarihi bitişten sonra olamaz.")
        return values


@login_required
@never_cache
@require_safe
def bank_statement(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    today = timezone.localdate()
    params = request.GET if any(key in request.GET for key in ("baslangic", "bitis", "kasa")) else {
        "baslangic": today.replace(day=1).isoformat(), "bitis": today.isoformat(), "kasa":"",
    }
    form = BankStatementFilter(params)
    context = {"form":form, "today":today}
    if not form.is_valid():
        return render(request, "core/bank_statement.html", context, status=400)
    start = form.cleaned_data["baslangic"]
    end = form.cleaned_data["bitis"] or today
    currency = form.cleaned_data["kasa"]
    qs = CashEntry.objects.filter(cashbook="BANK", date__lte=end)
    if start:
        qs = qs.filter(date__gte=start)
    if currency:
        qs = qs.filter(currency=currency)
    active = qs.filter(voided_at__isnull=True).order_by()
    grouped = {r["currency"]:r for r in active.values("currency").annotate(
        incoming=Sum("amount", filter=Q(direction="IN")),
        outgoing=Sum("amount", filter=Q(direction="OUT")),
    )}
    # Same balance calculator as the existing daily drawer. The range list
    # is a projection of CashEntry, not a second ledger or a historical repost.
    totals = []
    for total in cash_day(end, cashbook="BANK")[1]:
        if currency and total["code"] != currency:
            continue
        group = grouped.get(total["code"], {})
        incoming = group.get("incoming") or Decimal(0)
        outgoing = group.get("outgoing") or Decimal(0)
        totals.append({**total, "range_in":incoming, "range_out":outgoing, "range_net":incoming-outgoing})
    rows = qs.select_related("customer", "supplier", "folio_receipt", "recorded_by", "cash_transfer_out", "cash_transfer_in").order_by("-date", "-created_at", "-pk")
    filters = urlencode({"baslangic":start.isoformat() if start else "", "bitis":end.isoformat(), "kasa":currency})
    context.update(page=Paginator(rows, 40).get_page(request.GET.get("sayfa")), totals=totals,
                   filters=filters, start=start, end=end, selected_currency=currency or "TRY")
    return render(request, "core/bank_statement.html", context)
