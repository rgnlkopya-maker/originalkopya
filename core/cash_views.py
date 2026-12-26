from decimal import Decimal
from uuid import uuid4
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access, customer_scope_allows
from attendance.models import SalaryTransaction
from product_cards.payment_models import ShowroomPayment
from .models import CashEntry, CashOpeningBalance, Musteri
from .cash_transfer_views import transfer_for_entry
from .party_payment_views import save_payment
from suppliers.models import Supplier


CASHBOOKS = dict(CashEntry.CASHBOOKS)
VISIBLE_CASHBOOKS = tuple(code for code, _ in CashEntry.CASHBOOKS if code != "TOTAL")


class CashEntryForm(forms.ModelForm):
    submission_key = forms.UUIDField(widget=forms.HiddenInput)
    customer = forms.ModelChoiceField(queryset=Musteri.objects.none(), required=False, label="Müşteri (isteğe bağlı)", empty_label="Cari bağlantısı yok", widget=forms.Select(attrs={"class": "form-select"}))
    supplier = forms.ModelChoiceField(queryset=Supplier.objects.none(), required=False, label="Tedarikçi (isteğe bağlı)", empty_label="Cari bağlantısı yok", widget=forms.Select(attrs={"class": "form-select"}))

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

    def __init__(self, *args, currency, **kwargs):
        self.currency = currency
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Musteri.objects.filter(aktif=True, currency=currency).order_by("ad", "pk")
        self.fields["customer"].help_text = "Yalnızca seçili kasanın para birimindeki aktif müşteriler. Tahsilat hem kasaya hem cariye işlenir."
        self.fields["supplier"].queryset = Supplier.objects.filter(aktif=True, currency=currency).order_by("ad", "pk")
        self.fields["supplier"].help_text = "Yalnızca seçili kasanın para birimindeki aktif tedarikçiler. Ödeme hem kasaya hem cariye işlenir."
        self.order_fields(("date", "direction", "customer", "supplier", "amount", "description", "submission_key"))
        for name in self.Meta.fields:
            self.fields[name].widget.attrs["class"] = "form-select" if name == "direction" else "form-control"

    def clean(self):
        data = super().clean()
        if data.get("customer") and data.get("direction") != "IN":
            self.add_error("customer", "Müşteri tahsilatı için Giriş seçin.")
        if data.get("supplier") and data.get("direction") != "OUT":
            self.add_error("supplier", "Tedarikçi ödemesi için Çıkış seçin.")
        return data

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


def _manual(cashbook, include_voided=False):
    entries = CashEntry.objects.all() if include_voided else CashEntry.objects.filter(voided_at__isnull=True)
    return entries.exclude(cashbook="BANK") if cashbook == "TOTAL" else entries.filter(cashbook=cashbook)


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
    for entry in _manual(cashbook, include_voided=True).filter(date=date).select_related("customer", "supplier", "voided_by",
            "cash_transfer_out__destination_entry", "cash_transfer_in__source_entry"):
        transfer = transfer_for_entry(entry)
        entries.append({
            "time": entry.created_at, "sort_id": (2, entry.pk), "direction": entry.direction, "currency": entry.currency,
            "amount": entry.amount, "title": ("Virman " + entry.get_direction_display().lower()) if transfer else entry.get_direction_display(),
            "cash_transfer_id": transfer.pk if transfer else None,
            "entry_id": entry.pk, "entry_book": entry.cashbook, "voided_at": entry.voided_at,
            "void_reason": entry.void_reason, "voided_by": entry.voided_by,
            "customer": entry.customer,
            "source": (f"Müşteri: {entry.customer.ad}" if entry.customer_id else f"Tedarikçi: {entry.supplier.ad}" if entry.supplier_id else ("Kasa" if entry.cashbook == "TOTAL" else CASHBOOKS[entry.cashbook])), "description": entry.description,
        })
    entries.sort(key=lambda entry: (entry["time"], entry["sort_id"]))
    totals = {"TRY": {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)}}
    for entry in entries:
        currency = entry["currency"]
        entry["currency_label"] = "TL" if currency == "TRY" else currency
        total = totals.setdefault(currency, {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)})
        if not entry.get("voided_at"):
            total["in" if entry["direction"] == "IN" else "out"] += entry["amount"]
        total["net"] = total["in"] - total["out"]
    by_currency = {seed.currency: seed for seed in seeds}
    # Retail and wholesale can start with a normal cash entry, without a separate opening record.
    before = {}
    if cashbook in VISIBLE_CASHBOOKS:
        before = {
            row["currency"]: (row["cash_in"] or Decimal(0)) - (row["cash_out"] or Decimal(0))
            for row in _manual(cashbook).filter(date__lt=date).order_by().values("currency").annotate(
                cash_in=Sum("amount", filter=Q(direction="IN")),
                cash_out=Sum("amount", filter=Q(direction="OUT")),
            )
        }
    for code, _ in CashEntry.CURRENCIES:
        totals.setdefault(code, {"in": Decimal(0), "out": Decimal(0), "net": Decimal(0)})
    result = []
    for code, label in CashEntry.CURRENCIES:
        total = totals[code]
        seed = by_currency.get(code)
        opening = (
            _opening_on(seed, date, cashbook) if seed
            else before.get(code, Decimal(0)) if cashbook in VISIBLE_CASHBOOKS
            else None
        )
        result.append({
            "code": code, "label": label, **total,
            "seed_date": seed.date if seed else None, "opening": opening,
            "closing": None if opening is None else opening + total["net"],
        })
    running = {total["code"]: total["opening"] for total in result}
    for entry in entries:
        code = entry["currency"]
        if running.get(code) is not None and not entry.get("voided_at"):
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
            messages.error(request, "Kasa seçilmedi. Perakende, Toptan veya Banka kasasını açıp tekrar deneyin.")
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
    if request.method == "POST" and request.POST.get("action") == "opening":
        messages.error(request, "Açılış tutarını yeni bir nakit giriş hareketi olarak ekleyin.")
        return cash_redirect(day, selected)
    valid_book_post = request.POST.get("cashbook") == cashbook
    if request.method == "POST" and request.POST.get("action") == "undo":
        reason = (request.POST.get("reason") or "").strip()
        entry_id = request.POST.get("entry_id") or ""
        if not valid_book_post or requested_currency not in currencies or request.POST.get("currency") != selected or not entry_id.isascii() or not entry_id.isdigit() or len(entry_id) > 18 or not reason or len(reason) > 200:
            messages.error(request, "Geçerli kasa hareketini ve geri alma nedenini girin (en fazla 200 karakter).")
            return cash_redirect(day, selected)
        with transaction.atomic():
            entry = CashEntry.objects.select_for_update().filter(pk=entry_id, cashbook=cashbook, currency=selected, date=day).first()
            if not entry or (entry.customer_id and not customer_scope_allows(request.user, entry.customer)):
                messages.error(request, "Seçili kasada geri alınabilecek hareket bulunamadı.")
            elif transfer_for_entry(entry):
                messages.error(request, "Virmanın iki tarafı birlikte geri alınmalıdır. Virman Geçmişi sayfasını kullanın.")
            elif entry.voided_at:
                messages.info(request, "Bu hareket daha önce geri alınmış.")
            else:
                entry.voided_at = timezone.now()
                entry.voided_by = request.user
                entry.void_reason = reason
                entry.save(update_fields=["voided_at", "voided_by", "void_reason"])
                messages.success(request, "Kasa hareketi geri alındı. Bağlı cari varsa o da güncellendi.")
        return cash_redirect(day, selected)
    entry_form = CashEntryForm(
        request.POST if request.method == "POST" else None, currency=selected,
        initial={"date": min(day, today), "direction": "IN" if request.GET.get("yon") == "IN" else "OUT", "submission_key": uuid4()},
    )
    if request.method == "POST" and entry_form.is_valid():
        if not valid_book_post or requested_currency not in currencies:
            entry_form.add_error(None, "Geçerli bir kasa seçin.")
        elif request.POST.get("currency", selected) != selected:
            entry_form.add_error(None, "Seçili kasa değişti. Sayfayı yenileyip tekrar deneyin.")
        elif entry_form.cleaned_data.get("supplier") or entry_form.cleaned_data.get("customer"):
            data = entry_form.cleaned_data
            party = data.get("supplier") or data["customer"]
            if data.get("customer") and not customer_scope_allows(request.user, party):
                raise PermissionDenied
            try:
                existing = CashEntry.objects.filter(submission_key=data["submission_key"]).first()
                if existing and existing.voided_at:
                    raise ValueError("Bu hareket geri alınmış. Yeni işlem için sayfayı yenileyin.")
                created = save_payment(party, request.user, {**data, "cashbook": cashbook, "currency": selected})
            except ValueError as exc:
                entry_form.add_error(None, str(exc))
            else:
                message = "Tedarikçi ödemesi" if data.get("supplier") else "Müşteri tahsilatı"
                messages.success(request, f"{message} kasa ve cariye kaydedildi." if created else "Bu kayıt daha önce işlendi.")
                return cash_redirect(data["date"], selected)
        else:
            entry, created = CashEntry.objects.get_or_create(
                submission_key=entry_form.cleaned_data["submission_key"],
                defaults={**{field: entry_form.cleaned_data[field] for field in entry_form.Meta.fields},
                          "currency": selected, "cashbook": cashbook, "recorded_by": request.user},
            )
            if entry.currency != selected or entry.cashbook != cashbook or entry.customer_id or entry.supplier_id or entry.voided_at:
                entry_form.add_error(None, "Bu form başka bir kasa için daha önce kullanıldı. Sayfayı yenileyip tekrar deneyin.")
            else:
                messages.success(request, "Kasa hareketi kaydedildi." if created else "Bu kayıt daha önce işlendi.")
                return cash_redirect(entry.date, selected)
    entries, totals = cash_day(day, seeds, cashbook)
    selected_total = next(total for total in totals if total["code"] == selected)
    entries = [entry for entry in entries if entry["currency"] == selected]
    for entry in entries:
        entry["can_undo"] = bool(entry.get("entry_id") and not entry.get("cash_transfer_id") and not entry.get("voided_at") and entry.get("entry_book") == cashbook and
                                 (not entry.get("customer") or customer_scope_allows(request.user, entry["customer"])))
    return render(request, "core/cash.html", {
        "day_form": day_form, "entry_form": entry_form, "day": day, "entries": entries, "totals": totals,
        "selected_total": selected_total, "is_today": day == today,
        "cashbook": cashbook, "cashbook_label": CASHBOOKS[cashbook],
        "open_entry": request.method == "GET" and request.GET.get("hareket") == "1",
    }, status=400 if request.method == "POST" or day_form.errors else 200)
