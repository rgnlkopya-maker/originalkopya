"""New, explicit cari settlements; one cash record is the accounting source."""
from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST

from app_settings.access import has_full_access, customer_scope_allows
from core.customer_currency import card_currency
from core.models import CashEntry, CashOpeningBalance, Musteri
from suppliers.currency import supplier_currency
from suppliers.models import Supplier


class PartyPaymentForm(forms.Form):
    cashbook = forms.ChoiceField(label="Kasa / Banka")
    date = forms.DateField(label="İşlem tarihi", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    amount = forms.DecimalField(label="Tutar", min_value=Decimal("0.01"), max_digits=16, decimal_places=2,
                                widget=forms.NumberInput(attrs={"inputmode":"decimal", "step":"0.01"}))
    description = forms.CharField(label="Açıklama", max_length=200)
    currency = forms.CharField(widget=forms.HiddenInput, max_length=3)
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, party, **kwargs):
        super().__init__(*args, **kwargs)
        self.party = party
        label = dict(CashEntry.CURRENCIES).get(party.currency, "")
        self.fields["cashbook"].choices = [("", "Kasa seçin")] + [
            (code, f"{name} · {label}") for code, name in CashEntry.CASHBOOKS if code != "TOTAL" and label
        ]
        self.initial.update(currency=party.currency, date=timezone.localdate(), submission_key=uuid4())
        self.fields["date"].widget.attrs["max"] = timezone.localdate().isoformat()
        for field in self.visible_fields():
            field.field.widget.attrs["class"] = "form-select" if field.name == "cashbook" else "form-control"

    def clean_date(self):
        day = self.cleaned_data["date"]
        if day > timezone.localdate():
            raise forms.ValidationError("Gelecekteki işlem kaydedilemez.")
        return day

    def clean_currency(self):
        try:
            return (supplier_currency if isinstance(self.party, Supplier) else card_currency)(self.party, self.cleaned_data["currency"])
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc


def save_payment(party, user, data):
    is_supplier = isinstance(party, Supplier)
    with transaction.atomic():
        locked = type(party).objects.select_for_update().get(pk=party.pk)
        if not locked.aktif:
            raise ValueError("Pasif cari için yeni işlem kaydedilemez.")
        currency = (supplier_currency if is_supplier else card_currency)(locked, data["currency"])
        if data["cashbook"] not in {code for code, _ in CashEntry.CASHBOOKS if code != "TOTAL"}:
            raise ValueError("Geçerli bir kasa seçin.")
        values = {
            "customer_id": None if is_supplier else locked.pk,
            "supplier_id": locked.pk if is_supplier else None,
            "recorded_by_id": user.pk, "direction": "OUT" if is_supplier else "IN",
            "currency": currency, **{k: data[k] for k in ("cashbook", "date", "amount", "description")},
        }
        existing = CashEntry.objects.filter(submission_key=data["submission_key"]).first()
        if existing:
            if any(getattr(existing, key) != value for key, value in values.items()):
                raise ValueError("Bu form başka bir işlemde kullanıldı. Sayfayı yenileyin.")
            return False
        seed = CashOpeningBalance.objects.filter(cashbook=data["cashbook"], currency=currency).first()
        if seed and data["date"] < seed.date:
            raise ValueError("İşlem tarihi kasanın açılış tarihinden önce olamaz.")
        entry, created = CashEntry.objects.get_or_create(submission_key=data["submission_key"], defaults=values)
        if not created and any(getattr(entry, key) != value for key, value in values.items()):
            raise ValueError("Bu form başka bir işlemde kullanıldı. Sayfayı yenileyin.")
        return created


def settlement_rows(party):
    is_supplier = isinstance(party, Supplier)
    queryset = party.account_cash_entries.order_by("-date", "-pk")
    for entry in queryset:
        undone = bool(entry.voided_at)
        row = dict(date=entry.date, sequence_at=entry.created_at, kind="Banka ödemesi" if is_supplier and entry.cashbook=="BANK" else
                   "Kasa ödemesi" if is_supplier else "Banka tahsilatı" if entry.cashbook=="BANK" else "Kasa tahsilatı",
                   reference=f"Ödeme #{entry.pk}" if is_supplier else f"Tahsilat #{entry.pk}",
                   method="Banka" if entry.cashbook=="BANK" else "Nakit", description=entry.description,
                   currency=entry.currency, status="Geri alındı" if undone else "Kaydedildi",
                   void_text=(f"{entry.void_reason} · {entry.amount} {entry.get_currency_display()}" if undone else ""),
                   key=(entry.date, entry.pk, 2), undo_url=None if undone else reverse("party_cash_undo", kwargs={"pk":entry.pk}))
        if is_supplier:
            row["paid"] = Decimal(0) if undone else entry.amount
        else:
            row["amount"] = Decimal(0) if undone else -entry.amount
        yield row


@login_required
@require_POST
def party_cash_undo(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Cari işlem yetkiniz yok.")
    with transaction.atomic():
        entry = get_object_or_404(CashEntry.objects.select_for_update(), pk=pk)
        if not (entry.customer_id or entry.supplier_id):
            return HttpResponseForbidden("Bu kasa hareketi cari işlem değil.")
        if entry.customer_id and not customer_scope_allows(request.user, entry.customer):
            return HttpResponseForbidden("Bu müşteriyi görme yetkiniz yok.")
        destination = reverse("supplier_account", kwargs={"pk":entry.supplier_id}) if entry.supplier_id else reverse("customer_account", kwargs={"customer_id":entry.customer_id})
        reason = (request.POST.get("reason") or "").strip()
        if not reason or len(reason)>200:
            messages.error(request,"Geri alma nedenini girin (en fazla 200 karakter).")
        elif not entry.voided_at:
            entry.voided_at = timezone.now()
            entry.voided_by = request.user
            entry.void_reason = reason
            entry.save(update_fields=["voided_at","voided_by","void_reason"])
            messages.success(request,"Cari işlem ve kasa hareketi birlikte geri alındı.")
    return redirect(destination)
