from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access
from attendance.models import SalaryTransaction
from product_cards.payment_models import ShowroomPayment
from .models import CashEntry


class CashEntryForm(forms.ModelForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    class Meta:
        model = CashEntry
        fields = ("date", "direction", "currency", "amount", "description")
        widgets = {
            "date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
        }
        labels = {
            "date": "Hareket tarihi", "direction": "Hareket", "currency": "Para birimi",
            "amount": "Tutar", "description": "Açıklama",
        }
        localized_fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.Meta.fields:
            self.fields[name].widget.attrs["class"] = "form-select" if name in ("direction", "currency") else "form-control"

    def clean_amount(self):
        amount = self.cleaned_data["amount"]
        if amount <= 0:
            raise forms.ValidationError("Tutar sıfırdan büyük olmalı.")
        return amount

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date > timezone.localdate():
            raise forms.ValidationError("Gelecekteki ödeme, gerçekleşmiş kasa hareketi olarak kaydedilemez.")
        return date


class DayForm(forms.Form):
    gun = forms.DateField(label="Tarih", input_formats=["%Y-%m-%d"], widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}))


def cash_day(date):
    entries = []
    for payment in ShowroomPayment.objects.filter(
        payment_date=date, entry_type="COLLECTION", method="CASH", amount__gt=0,
        draft__status__in=("APPROVED", "TRANSFERRED"),
    ).select_related("draft__customer"):
        entries.append({
            "time": payment.created_at, "direction": "IN", "currency": payment.draft.currency,
            "amount": payment.amount, "title": "Nakit tahsilat",
            "source": f"Föy #{payment.draft_id}", "description": str(payment.draft.customer or ""),
        })
    for payment in SalaryTransaction.objects.filter(
        paid_on=date, method="cash", voided_at__isnull=True, amount__gt=0,
    ):
        entries.append({
            "time": payment.created_at, "direction": "OUT", "currency": "TRY",
            "amount": payment.amount, "title": payment.get_kind_display(),
            "source": "Maaşlar", "description": "",
        })
    for entry in CashEntry.objects.filter(date=date):
        entries.append({
            "time": entry.created_at, "direction": entry.direction, "currency": entry.currency,
            "amount": entry.amount, "title": entry.get_direction_display(),
            "source": "Kasa", "description": entry.description,
        })
    entries.sort(key=lambda entry: entry["time"], reverse=True)
    totals = {"TRY": {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)}}
    for entry in entries:
        currency = entry["currency"]
        entry["currency_label"] = "TL" if currency == "TRY" else currency
        total = totals.setdefault(currency, {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)})
        total["in" if entry["direction"] == "IN" else "out"] += entry["amount"]
        total["net"] = total["in"] - total["out"]
    return entries, [{"label": "TL" if code == "TRY" else code, **total} for code, total in totals.items()]


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def cash_page(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    today = timezone.localdate()
    day_form = DayForm(request.GET if "gun" in request.GET else None, initial={"gun": today})
    day = day_form.cleaned_data["gun"] if day_form.is_valid() else today
    entry_form = CashEntryForm(
        request.POST if request.method == "POST" else None,
        initial={"date": min(day, today), "direction": "OUT", "currency": "TRY", "submission_key": uuid4()},
    )
    if request.method == "POST" and entry_form.is_valid():
        _, created = CashEntry.objects.get_or_create(
            submission_key=entry_form.cleaned_data["submission_key"],
            defaults={**{field: entry_form.cleaned_data[field] for field in entry_form.Meta.fields},
                      "recorded_by": request.user},
        )
        messages.success(request, "Kasa hareketi kaydedildi." if created else "Bu kayıt daha önce işlendi.")
        return redirect(f"{request.path}?gun={entry_form.cleaned_data['date'].isoformat()}")
    entries, totals = cash_day(day)
    return render(request, "core/cash.html", {
        "day_form": day_form, "entry_form": entry_form, "day": day, "entries": entries, "totals": totals,
    }, status=400 if request.method == "POST" or day_form.errors else 200)
