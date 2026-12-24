"""Explicitly saved new receipts; old payment-plan rows remain historical."""
from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access, customer_scope_allows
from core.cari_instruments import CUSTOMER_STATES, before_create, validate_new_customer
from core.customer_currency import card_currency
from core.instrument_models import NegotiableInstrument, InstrumentMovement
from core.instrument_views import BANK_CHOICES
from core.models import CashEntry
from core.party_payment_views import PartyPaymentForm, save_payment
from .models import ShowroomDraft
from .payment_models import FolioReceipt


def active_receipts(draft):
    return draft.cari_receipts.select_related("cash_entry", "instrument").filter(
        forms_q_active()
    )


def forms_q_active():
    from django.db.models import Q
    return Q(cash_entry__isnull=False, cash_entry__voided_at__isnull=True) | Q(
        instrument__isnull=False, instrument__credited_to_customer=True,
        instrument__direction="IN", instrument__status__in=CUSTOMER_STATES)


def receipt_rows(draft):
    """Adapt only active references to the existing folio display/print format."""
    rows = []
    for receipt in active_receipts(draft):
        cash, instrument = receipt.cash_entry, receipt.instrument
        rows.append({
            "id": receipt.pk, "entry_type": "COLLECTION", "get_entry_type_display": "Tahsilat",
            "get_method_display": receipt.get_method_display(),
            "amount": cash.amount if cash else instrument.amount,
            "payment_date": cash.date if cash else instrument.transaction_date,
            "due_date": None if cash else instrument.due_date,
            "note": cash.description if cash else instrument.document_number,
            "posted": True,
        })
    return rows


def receipt_total(draft):
    return sum((row["amount"] for row in receipt_rows(draft)), Decimal(0))


class FolioCashForm(PartyPaymentForm):
    method = forms.ChoiceField(label="Ödeme şekli", choices=[
        ("CASH","Nakit"), ("TRANSFER","Havale / EFT"), ("CARD","Kredi Kartı")
    ])
    field_order = ["method","cashbook","date","amount","description","currency","submission_key"]

    def clean(self):
        data = super().clean()
        if data.get("method") in ("TRANSFER","CARD") and data.get("cashbook") != "BANK":
            self.add_error("cashbook", "Havale veya kart tahsilatı için Banka Kasası seçin.")
        if data.get("method") == "CASH" and data.get("cashbook") == "BANK":
            self.add_error("cashbook", "Nakit tahsilatı için perakende veya toptan kasasını seçin.")
        return data


class FolioInstrumentForm(forms.Form):
    method = forms.ChoiceField(label="Evrak türü", choices=[("CHECK","Çek"),("NOTE","Senet")])
    date = forms.DateField(label="Alındığı tarih", widget=forms.DateInput(attrs={"type":"date"}))
    amount = forms.DecimalField(label="Tutar", min_value=Decimal("0.01"), max_digits=16, decimal_places=2)
    due_date = forms.DateField(label="Vade tarihi", widget=forms.DateInput(attrs={"type":"date"}))
    document_number = forms.CharField(label="Evrak numarası", max_length=120)
    bank = forms.ChoiceField(label="Banka", required=False, choices=[("","Seçin")] + [(b,b) for b in BANK_CHOICES])
    description = forms.CharField(label="Açıklama", max_length=200, required=False)
    currency = forms.CharField(widget=forms.HiddenInput)
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, party, **kwargs):
        super().__init__(*args, **kwargs)
        self.party = party
        self.initial.update(date=timezone.localdate().isoformat(), currency=party.currency, submission_key=uuid4())
        for field in self.visible_fields():
            field.field.widget.attrs["class"] = "form-select" if field.name in ("method","bank") else "form-control"

    def clean(self):
        data = super().clean()
        if data.get("date") and data["date"] > timezone.localdate():
            self.add_error("date","Alındığı tarih gelecekte olamaz.")
        try:
            card_currency(self.party,data.get("currency"))
        except ValueError as exc:
            self.add_error("currency",str(exc))
        return data


def _source_description(draft, value):
    return f"Föy #{draft.pk} · {value}"[:200]


def save_folio_receipt(draft, user, data):
    """Draft row + existing accounting primitives + unique link in one transaction."""
    with transaction.atomic():
        draft = ShowroomDraft.objects.select_for_update(of=("self",)).select_related("customer").get(pk=draft.pk)
        if draft.status not in ("PENDING","APPROVED","TRANSFERRED") or not draft.customer_id:
            raise ValueError("Tahsilat yalnızca kaydedilmiş müşteri föyüne eklenebilir.")
        if not draft.customer.aktif:
            raise ValueError("Pasif müşteri için tahsilat eklenemez.")
        card_currency(draft.customer, draft.currency)
        card_currency(draft.customer, data["currency"])
        existing = FolioReceipt.objects.filter(submission_key=data["submission_key"]).select_related("cash_entry","instrument").first()
        method = data["method"]
        desc = _source_description(draft,data.get("description",""))
        if existing:
            source = existing.cash_entry or existing.instrument
            same = (existing.draft_id == draft.pk and existing.method == method and source.amount == data["amount"]
                    and source.currency == data["currency"])
            if existing.cash_entry:
                same = same and source.date == data["date"] and source.cashbook == data.get("cashbook") and source.description == desc
            else:
                same = same and source.transaction_date == data["date"] and source.due_date == data.get("due_date") and source.document_number == data.get("document_number") and source.bank == data.get("bank","") and source.note == desc
            if not same:
                raise ValueError("Bu tahsilat formu daha önce kullanıldı. Sayfayı yenileyin.")
            return False
        if method in ("CASH","CARD","TRANSFER"):
            if CashEntry.objects.filter(submission_key=data["submission_key"]).exists():
                raise ValueError("Bu tahsilat formu başka bir işlemde kullanıldı.")
            save_payment(draft.customer,user,{**data,"description":desc})
            cash = CashEntry.objects.get(submission_key=data["submission_key"])
            FolioReceipt.objects.create(draft=draft,submission_key=data["submission_key"],method=method,cash_entry=cash)
        else:
            record = NegotiableInstrument(
                kind="CK_CUST" if method=="CHECK" else "NT_CUST", direction="IN",
                customer=draft.customer, issuer_name=draft.customer.ad, received_from=draft.customer.ad,
                bank=data.get("bank",""), document_number=data["document_number"], amount=data["amount"],
                currency=data["currency"], transaction_date=data["date"], due_date=data["due_date"],
                status="PORTFOLIO", note=desc, created_by=user,
            )
            validate_new_customer({"customer":draft.customer,"currency":record.currency,"transaction_date":record.transaction_date,
                                   "document_number":record.document_number,"amount":record.amount,"status":record.status})
            before_create(record)
            record.save()
            InstrumentMovement.objects.create(instrument=record,actor=user,action="CREATED",description=f"Föy #{draft.pk} tahsilatı")
            FolioReceipt.objects.create(draft=draft,submission_key=data["submission_key"],method=method,instrument=record)
        return True


@login_required
@never_cache
@require_http_methods(["GET","POST"])
def folio_receipt(request,draft_id,instrument=False):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Cari işlem yetkiniz yok.")
    draft = get_object_or_404(ShowroomDraft.objects.select_related("customer"),pk=draft_id,status__in=["PENDING","APPROVED","TRANSFERRED"])
    if not draft.customer_id or not customer_scope_allows(request.user,draft.customer):
        return HttpResponseForbidden("Müşteri seçimi gerekli.")
    try:
        card_currency(draft.customer,draft.currency)
    except ValueError as exc:
        messages.error(request,str(exc))
        return redirect("showroom_detail_page",draft_id=draft.pk)
    form = (FolioInstrumentForm if instrument else FolioCashForm)(request.POST or None,party=draft.customer)
    if request.method=="POST" and form.is_valid():
        try:
            created = save_folio_receipt(draft,request.user,form.cleaned_data)
        except ValueError as exc:
            form.add_error(None,str(exc))
        else:
            messages.success(request,"Tahsilat föye ve cariye işlendi." if created else "Tahsilat zaten kaydedilmiş.")
            return redirect("showroom_detail_page",draft_id=draft.pk)
    return render(request,"product_cards/folio_receipt.html",{"draft":draft,"form":form,"instrument":instrument},status=400 if request.method=="POST" else 200)
