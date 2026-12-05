from decimal import Decimal
from uuid import uuid4
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q, Sum
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access
from attendance.models import SalaryTransaction
from product_cards.payment_models import ShowroomPayment
from .models import CashEntry, CashOpeningBalance


CASHBOOKS = dict(CashEntry.CASHBOOKS)
VISIBLE_CASHBOOKS = ("RETAIL", "WHOLESALE")


class CashEntryForm(forms.ModelForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    class Meta:
        model = CashEntry
        fields = ("date", "direction", "amount", "description")
        widgets = {
            "date": forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
            "amount": forms.NumberInput(attrs={"min": "0.01", "step": "0.01"}),
        }
        labels = {
            "date": "Hareket tarihi", "direction": "Hareket",
            "amount": "Tutar", "description": "Açıklama",
        }
        localized_fields = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in self.Meta.fields:
            self.fields[name].widget.attrs["class"] = "form-select" if name == "direction" else "form-control"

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
    defter = forms.ChoiceField(choices=CashEntry.CASHBOOKS, widget=forms.HiddenInput, required=False)
    kasa = forms.ChoiceField(choices=CashEntry.CURRENCIES, widget=forms.HiddenInput)
    gun = forms.DateField(label="Tarih", input_formats=["%Y-%m-%d"], widget=forms.DateInput(
        format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}))


class CashOpeningForm(forms.Form):
    currency = forms.ChoiceField(label="Para birimi", choices=CashEntry.CURRENCIES,
                                 widget=forms.Select(attrs={"class": "form-select"}))
    date = forms.DateField(label="Başlangıç tarihi", input_formats=["%Y-%m-%d"],
                           widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date", "class": "form-control"}))
    amount = forms.DecimalField(label="Günün ilk işleminden önceki nakit", min_value=Decimal(0), max_digits=16, decimal_places=2,
                                widget=forms.NumberInput(attrs={"min": "0", "step": "0.01", "class": "form-control"}))

    def __init__(self, *args, configured=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].choices = [(code, label) for code, label in CashEntry.CURRENCIES if code not in configured]

    def clean_date(self):
        date = self.cleaned_data["date"]
        if date > timezone.localdate():
            raise forms.ValidationError("Başlangıç tarihi gelecekte olamaz.")
        return date


def _collections():
    return ShowroomPayment.objects.filter(
        entry_type="COLLECTION", method="CASH", amount__gt=0,
        draft__status__in=("APPROVED", "TRANSFERRED"),
    )


def _salary_cash():
    return SalaryTransaction.objects.filter(method="cash", voided_at__isnull=True, amount__gt=0)


def _opening_on(seed, day, cashbook):
    if day < seed.date:
        return None
    if day == seed.date:
        return seed.amount
    collections = Decimal(0)
    if cashbook == "TOTAL":
        collections = _collections().filter(
            draft__currency=seed.currency, payment_date__gte=seed.date, payment_date__lt=day,
        ).aggregate(total=Sum("amount"))["total"] or Decimal(0)
    payroll = Decimal(0)
    if cashbook == "TOTAL" and seed.currency == "TRY":
        payroll = _salary_cash().filter(paid_on__gte=seed.date, paid_on__lt=day).aggregate(total=Sum("amount"))["total"] or Decimal(0)
    manual = _manual(cashbook).filter(currency=seed.currency, date__gte=seed.date, date__lt=day).aggregate(
        cash_in=Sum("amount", filter=Q(direction="IN")), cash_out=Sum("amount", filter=Q(direction="OUT")),
    )
    return seed.amount + collections - payroll + (manual["cash_in"] or 0) - (manual["cash_out"] or 0)


def _manual(cashbook):
    entries = CashEntry.objects.all()
    return entries if cashbook == "TOTAL" else entries.filter(cashbook=cashbook)


def cash_day(date, seeds=None, cashbook="TOTAL"):
    seeds = seeds if seeds is not None else list(CashOpeningBalance.objects.filter(cashbook=cashbook))
    entries = []
    for payment in (_collections().filter(payment_date=date).select_related("draft__customer") if cashbook == "TOTAL" else ()):
        entries.append({
            "time": payment.created_at, "sort_id": (0, payment.pk), "direction": "IN", "currency": payment.draft.currency,
            "amount": payment.amount, "title": "Nakit tahsilat",
            "source": f"Föy #{payment.draft_id}", "description": str(payment.draft.customer or ""),
        })
    for payment in (_salary_cash().filter(paid_on=date) if cashbook == "TOTAL" else ()):
        entries.append({
            "time": payment.created_at, "sort_id": (1, payment.pk), "direction": "OUT", "currency": "TRY",
            "amount": payment.amount, "title": payment.get_kind_display(),
            "source": "Maaşlar", "description": "",
        })
    for entry in _manual(cashbook).filter(date=date):
        entries.append({
            "time": entry.created_at, "sort_id": (2, entry.pk), "direction": entry.direction, "currency": entry.currency,
            "amount": entry.amount, "title": entry.get_direction_display(),
            "source": ("Kasa" if entry.cashbook == "TOTAL" else CASHBOOKS[entry.cashbook]), "description": entry.description,
        })
    entries.sort(key=lambda entry: (entry["time"], entry["sort_id"]))
    totals = {"TRY": {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)}}
    for entry in entries:
        currency = entry["currency"]
        entry["currency_label"] = "TL" if currency == "TRY" else currency
        total = totals.setdefault(currency, {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)})
        total["in" if entry["direction"] == "IN" else "out"] += entry["amount"]
        total["net"] = total["in"] - total["out"]
    by_currency = {seed.currency: seed for seed in seeds}
    for code, _ in CashEntry.CURRENCIES:
        totals.setdefault(code, {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)})
    result = []
    for code, label in CashEntry.CURRENCIES:
        total = totals[code]
        seed = by_currency.get(code)
        opening = _opening_on(seed, date, cashbook) if seed else None
        result.append({
            "code": code, "label": label, **total,
            "seed_date": seed.date if seed else None, "opening": opening,
            "closing": None if opening is None else opening + total["net"],
        })
    running = {total["code"]: total["opening"] for total in result}
    for entry in entries:
        code = entry["currency"]
        if running.get(code) is not None:
            running[code] += entry["amount"] if entry["direction"] == "IN" else -entry["amount"]
        entry["balance"] = running.get(code)
    return entries, result


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def cash_page(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    today = timezone.localdate()
    currencies = dict(CashEntry.CURRENCIES)
    requested_book = request.GET.get("defter", "TOTAL")
    if requested_book not in VISIBLE_CASHBOOKS:
        if request.method == "POST":
            messages.error(request, "Kasa seçilmedi. Perakende veya Toptan kasasını açıp tekrar deneyin.")
            return redirect("cash_page")
        overview_form = DayForm({"gun": request.GET["gun"], "kasa": "TRY"} if "gun" in request.GET else None)
        overview_day = overview_form.cleaned_data["gun"] if overview_form.is_valid() else today
        cards = [
            {"code": code, "label": CASHBOOKS[code], "totals": cash_day(overview_day, cashbook=code)[1]}
            for code in VISIBLE_CASHBOOKS
        ]
        return render(request, "core/cash.html", {"cash_cards": cards, "day": overview_day})
    cashbook = requested_book
    requested_currency = request.GET.get("kasa", "TRY")
    selected = requested_currency if requested_currency in currencies else "TRY"
    day_form = DayForm(
        {"gun": request.GET["gun"], "kasa": selected, "defter": cashbook} if "gun" in request.GET else None,
        initial={"gun": today, "kasa": selected, "defter": cashbook},
    )
    day = day_form.cleaned_data["gun"] if day_form.is_valid() else today

    def cash_redirect(date, currency):
        return redirect(f"{request.path}?{urlencode({'gun': date.isoformat(), 'kasa': currency, 'defter': cashbook})}")
    seeds = list(CashOpeningBalance.objects.filter(cashbook=cashbook))
    opening_post = request.method == "POST" and request.POST.get("action") == "opening"
    opening_form = CashOpeningForm(request.POST if opening_post else None,
                                  auto_id="id_cash_opening_%s",
                                  configured={seed.currency for seed in seeds},
                                  initial={"date": min(day, today), "currency": selected})
    valid_book_post = requested_book in CASHBOOKS and request.POST.get("cashbook", "TOTAL") == cashbook
    if opening_post and opening_form.is_valid() and not valid_book_post:
        opening_form.add_error(None, "Kasa değişti. Sayfayı yenileyip tekrar deneyin.")
    if opening_post and opening_form.is_valid():
        data = opening_form.cleaned_data
        _, created = CashOpeningBalance.objects.get_or_create(
            cashbook=cashbook, currency=data["currency"], defaults={"date": data["date"], "amount": data["amount"], "recorded_by": request.user},
        )
        if not created:
            opening_form.add_error("currency", "Bu para biriminin açılış kaydı zaten var.")
        else:
            messages.success(request, "Kasa açılış tutarı kaydedildi.")
            return cash_redirect(data["date"], data["currency"])
    entry_form = CashEntryForm(
        request.POST if request.method == "POST" and not opening_post else None,
        initial={"date": min(day, today), "direction": "OUT", "submission_key": uuid4()},
    )
    if request.method == "POST" and not opening_post and entry_form.is_valid():
        if not valid_book_post or requested_currency not in currencies:
            entry_form.add_error(None, "Geçerli bir kasa seçin.")
        elif request.POST.get("currency", selected) != selected:
            entry_form.add_error(None, "Seçili kasa değişti. Sayfayı yenileyip tekrar deneyin.")
        else:
            entry, created = CashEntry.objects.get_or_create(
                submission_key=entry_form.cleaned_data["submission_key"],
                defaults={**{field: entry_form.cleaned_data[field] for field in entry_form.Meta.fields},
                          "currency": selected, "cashbook": cashbook, "recorded_by": request.user},
            )
            if entry.currency != selected or entry.cashbook != cashbook:
                entry_form.add_error(None, "Bu form başka bir kasa için daha önce kullanıldı. Sayfayı yenileyip tekrar deneyin.")
            else:
                messages.success(request, "Kasa hareketi kaydedildi." if created else "Bu kayıt daha önce işlendi.")
                return cash_redirect(entry.date, selected)
    entries, totals = cash_day(day, seeds, cashbook)
    selected_total = next(total for total in totals if total["code"] == selected)
    entries = [entry for entry in entries if entry["currency"] == selected]
    return render(request, "core/cash.html", {
        "day_form": day_form, "entry_form": entry_form, "day": day, "entries": entries, "totals": totals,
        "opening_form": opening_form, "opening_post": opening_post,
        "selected_total": selected_total, "is_today": day == today,
        "cashbook": cashbook, "cashbook_label": CASHBOOKS[cashbook],
        "open_entry": request.method == "GET" and request.GET.get("hareket") == "1",
    }, status=400 if request.method == "POST" or day_form.errors else 200)
