"""New retail payments: a single cash entry is the ledger source.

RetailRecord.paid is legacy, already recorded retail history. We do not
rewrite it or import it into the cari/cash ledgers. A retail receipt points
to exactly one new CashEntry; undoing that entry updates both balances and
the retail detail automatically.
"""
from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access, customer_scope_allows
from .customer_currency import card_currency
from .models import CashEntry, Musteri
from .party_payment_views import save_payment
from .retail_models import RetailActivity, RetailCollection, RetailRecord


METHOD_CHOICES = (
    ("CASH", "Nakit"),
    ("CARD", "Kredi Kartı"),
    ("TRANSFER", "Havale / EFT"),
)
METHOD_LABELS = dict(METHOD_CHOICES)
BOOK_LABELS = dict(CashEntry.CASHBOOKS)


def linked_customer_id(record):
    """The explicit first receipt fixes the customer for future receipts.

    Even a voided receipt keeps the linkage; we never infer it from the
    free-text name and never silently post to another cari account.
    """
    ids = list(record.cari_collections.values_list("cash_entry__customer_id", flat=True).distinct())
    if len(ids) > 1 or (ids and ids[0] is None):
        raise ValueError("Cari hesabı doğrulanamadı. Önce mevcut tahsilatları kontrol edin.")
    return ids[0] if ids else None


def collection_total(record):
    return record.cari_collections.filter(cash_entry__voided_at__isnull=True).aggregate(
        total=Sum("cash_entry__amount")
    )["total"] or Decimal(0)


def retail_balance(record):
    return record.total - record.paid - collection_total(record)


class RetailCashForm(forms.Form):
    customer = forms.ModelChoiceField(
        label="Cari müşteri", queryset=Musteri.objects.none(), empty_label="Cari müşteri seçin"
    )
    method = forms.ChoiceField(label="Ödeme şekli", choices=[("", "Seçin"), *METHOD_CHOICES])
    cashbook = forms.ChoiceField(
        label="Kasa / Banka", choices=[("", "Seçin")] + [
            (code, f"{name} · TL") for code, name in CashEntry.CASHBOOKS if code != "TOTAL"
        ]
    )
    date = forms.DateField(label="İşlem tarihi", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    amount = forms.DecimalField(label="Tutar (TL)", min_value=Decimal("0.01"), max_digits=14, decimal_places=2,
                                widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01"}))
    description = forms.CharField(label="Açıklama", required=False, max_length=130)
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, record, linked_id=None, **kwargs):
        super().__init__(*args, **kwargs)
        # The existing retail records and screen are TL-only. There is no stored
        # order FX rate; using a non-TL cari would silently change the currency.
        self.fields["customer"].queryset = Musteri.objects.filter(aktif=True, currency="TRY").order_by("ad", "pk")
        self.linked_id = linked_id
        if linked_id:
            self.fields["customer"].queryset = self.fields["customer"].queryset.filter(pk=linked_id)
        self.initial.update(
            customer=linked_id, cashbook="RETAIL", date=timezone.localdate(), submission_key=uuid4()
        )
        if linked_id:
            self.fields["customer"].help_text = "İlk tahsilatta bağlanan cari."
        self.fields["date"].widget.attrs["max"] = timezone.localdate().isoformat()
        self.fields["amount"].widget.attrs["max"] = str(max(Decimal(0), retail_balance(record)))
        for field in self.visible_fields():
            field.field.widget.attrs["class"] = (
                "form-select" if field.name in ("customer", "method", "cashbook") else "form-control"
            )

    def clean_date(self):
        day = self.cleaned_data["date"]
        if day > timezone.localdate():
            raise forms.ValidationError("Gelecekteki işlem kaydedilemez.")
        return day

    def clean(self):
        data = super().clean()
        method, book = data.get("method"), data.get("cashbook")
        if method in ("TRANSFER", "CARD") and book and book != "BANK":
            self.add_error("cashbook", "Havale veya kart tahsilatı için Banka Kasası seçin.")
        if method == "CASH" and book == "BANK":
            self.add_error("cashbook", "Nakit tahsilatı için Perakende veya Toptan Kasası seçin.")
        return data


class RetailUndoForm(forms.Form):
    receipt_id = forms.IntegerField(min_value=1)
    reason = forms.CharField(label="Geri alma nedeni", max_length=200, strip=True)


def _description(record, data):
    suffix = f" · {data['description']}" if data["description"] else ""
    return f"Perakende M-{record.pk} · {METHOD_LABELS[data['method']]}{suffix}"


@transaction.atomic
def save_retail_collection(record_id, user, data):
    row = RetailRecord.objects.select_for_update().get(pk=record_id)
    customer = Musteri.objects.select_for_update().get(pk=data["customer"].pk)
    if not customer.aktif or not customer_scope_allows(user, customer):
        raise ValueError("Aktif ve yetkili olduğunuz bir cari müşteri seçin.")
    card_currency(customer, "TRY")
    linked_id = linked_customer_id(row)
    if linked_id and linked_id != customer.pk:
        raise ValueError("Bu kayıt başka bir cari müşteriye bağlı. Cari değiştirilemez.")

    desc = _description(row, data)
    old = RetailCollection.objects.filter(
        cash_entry__submission_key=data["submission_key"]
    ).select_related("cash_entry").first()
    if old:
        entry = old.cash_entry
        if not (old.record_id == row.pk and old.method == data["method"] and
                entry.customer_id == customer.pk and entry.recorded_by_id == user.pk and
                entry.amount == data["amount"] and entry.date == data["date"] and
                entry.cashbook == data["cashbook"] and entry.currency == "TRY" and
                entry.description == desc):
            raise ValueError("Bu tahsilat formu daha önce başka işlemde kullanıldı.")
        # A replay of a previously submitted form never creates another entry,
        # including when the original was reversed afterwards.
        return False
    if (CashEntry.objects.filter(submission_key=data["submission_key"]).exists() or
            RetailActivity.objects.filter(request_key=data["submission_key"]).exists()):
        raise ValueError("Bu kayıt anahtarı başka işlemde kullanıldı. Sayfayı yenileyin.")
    if row.status == "cancelled" or not Decimal(0) < data["amount"] <= retail_balance(row):
        raise ValueError("Tahsilat sıfırdan büyük olmalı ve kalan tutarı aşmamalı.")
    method, book = data["method"], data["cashbook"]
    if (method == "CASH" and book not in ("RETAIL", "WHOLESALE")) or (
        method in ("CARD", "TRANSFER") and book != "BANK"
    ):
        raise ValueError("Ödeme şekline uygun kasa seçin.")
    if method not in METHOD_LABELS:
        raise ValueError("Geçerli ödeme şekli seçin.")
    if data["date"] > timezone.localdate():
        raise ValueError("Gelecekteki işlem kaydedilemez.")
    if not save_payment(customer, user, {**data, "currency": "TRY", "description": desc}):
        raise ValueError("Bu kayıt anahtarı başka işlemde kullanıldı. Sayfayı yenileyin.")
    cash = CashEntry.objects.get(submission_key=data["submission_key"])
    RetailCollection.objects.create(record=row, cash_entry=cash, method=method)
    RetailActivity.objects.create(
        record=row, actor=user, action="cari_payment", amount=cash.amount, request_key=data["submission_key"]
    )
    return True


@transaction.atomic
def undo_retail_collection(record_id, user, data):
    row = RetailRecord.objects.select_for_update().get(pk=record_id)
    receipt = get_object_or_404(RetailCollection, pk=data["receipt_id"], record=row)
    entry = CashEntry.objects.select_for_update(of=("self",)).select_related("customer").get(pk=receipt.cash_entry_id)
    if not entry.customer_id or not customer_scope_allows(user, entry.customer):
        raise PermissionError
    if entry.voided_at:
        return False
    entry.voided_at = timezone.now()
    entry.voided_by = user
    entry.void_reason = data["reason"]
    entry.save(update_fields=["voided_at", "voided_by", "void_reason"])
    RetailActivity.objects.create(
        record=row, actor=user, action="cari_payment_undone", amount=entry.amount
    )
    return True


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def retail_collection_detail(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Cari işlem yetkiniz yok.")
    record = get_object_or_404(RetailRecord, pk=pk)
    try:
        linked_id = linked_customer_id(record)
    except ValueError as exc:
        return HttpResponseForbidden(str(exc))
    linked = Musteri.objects.filter(pk=linked_id).first() if linked_id else None
    if linked and not customer_scope_allows(request.user, linked):
        return HttpResponseForbidden("Bu müşteriyi görme yetkiniz yok.")
    target = "retail_collection_detail"
    is_new = request.POST.get("action") == "add" if request.method == "POST" else False
    form = RetailCashForm(request.POST if is_new else None, record=record, linked_id=linked_id)
    if request.method == "POST":
        if request.POST.get("action") == "undo":
            undo = RetailUndoForm(request.POST)
            if not undo.is_valid():
                messages.error(request, "Geri alma nedeni girin (en fazla 200 karakter).")
            else:
                try:
                    changed = undo_retail_collection(pk, request.user, undo.cleaned_data)
                except PermissionError:
                    return HttpResponseForbidden("Bu tahsilatı geri alma yetkiniz yok.")
                messages.success(request, "Tahsilat, cari ve kasa birlikte geri alındı." if changed else "Tahsilat zaten geri alınmış.")
            return redirect(target, pk=pk)
        if not is_new:
            return HttpResponseForbidden("Geçersiz işlem.")
        if form.is_valid():
            try:
                changed = save_retail_collection(pk, request.user, form.cleaned_data)
            except ValueError as exc:
                form.add_error(None, str(exc))
            except IntegrityError:
                form.add_error(None, "Bu kayıt anahtarı başka işlemde kullanıldı. Sayfayı yenileyin.")
            else:
                messages.success(request, "Tahsilat cariye ve kasaya kaydedildi." if changed else "Bu tahsilat zaten kayıtlı.")
                return redirect(target, pk=pk)
    receipts = list(record.cari_collections.select_related("cash_entry__customer", "cash_entry__voided_by").order_by("cash_entry__date", "pk"))
    active_total = sum((r.cash_entry.amount for r in receipts if not r.cash_entry.voided_at), Decimal(0))
    remaining = record.total - record.paid - active_total
    can_add = record.status != "cancelled" and remaining > 0 and (not linked or linked.aktif)
    return render(request, "core/retail_collection_detail.html", {
        "record": record, "linked_customer": linked, "form": form,
        "receipts": receipts, "active_total": active_total, "paid_total": record.paid + active_total,
        "remaining": remaining, "can_add": can_add,
    })
