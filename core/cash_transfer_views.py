"""Post same-currency transfers between existing books, with an atomic paired undo."""
from decimal import Decimal
from urllib.parse import urlencode
from uuid import uuid4, uuid5

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access
from .models import CashEntry, CashOpeningBalance, CashTransfer


CASHBOOK_CHOICES = [(code, label) for code, label in CashEntry.CASHBOOKS if code != "TOTAL"]


class CashTransferForm(forms.Form):
    source = forms.ChoiceField(label="Gönderen kasa", choices=[("", "Kasa seçin"), *CASHBOOK_CHOICES])
    destination = forms.ChoiceField(label="Alan kasa", choices=[("", "Kasa seçin"), *CASHBOOK_CHOICES])
    currency = forms.ChoiceField(label="Para birimi", choices=CashEntry.CURRENCIES)
    date = forms.DateField(
        label="İşlem tarihi", input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    amount = forms.DecimalField(
        label="Tutar", min_value=Decimal("0.01"), max_digits=16, decimal_places=2,
        widget=forms.NumberInput(attrs={"min": "0.01", "step": "0.01", "inputmode": "decimal"}),
    )
    description = forms.CharField(label="Açıklama / aktarım nedeni", max_length=200, strip=True)
    submission_key = forms.UUIDField(widget=forms.HiddenInput)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["date"].widget.attrs["max"] = timezone.localdate().isoformat()
        for field in self.visible_fields():
            field.field.widget.attrs["class"] = (
                "form-select" if isinstance(field.field.widget, forms.Select) else "form-control"
            )

    def clean(self):
        values = super().clean()
        if values.get("source") and values.get("source") == values.get("destination"):
            self.add_error("destination", "Gönderen ve alan kasa farklı olmalıdır.")
        if values.get("date") and values["date"] > timezone.localdate():
            self.add_error("date", "Gelecekteki hareket kaydedilemez.")
        return values


class CashTransferUndoForm(forms.Form):
    transfer_id = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    reason = forms.CharField(max_length=200, strip=True)
    confirm = forms.BooleanField(required=True)


def transfer_for_entry(entry):
    """Use prefetched reverse one-to-ones in the daily ledgers."""
    return getattr(entry, "cash_transfer_out", None) or getattr(entry, "cash_transfer_in", None)


def without_transfer_legs(queryset):
    return queryset.filter(~Exists(CashTransfer.objects.filter(
        Q(source_entry_id=OuterRef("pk")) | Q(destination_entry_id=OuterRef("pk"))
    )))


def _matches_pair(source, destination, values, user):
    expected = {key: values[key] for key in ("currency", "date", "amount", "description")}
    return (
        source.cashbook == values["source"] and destination.cashbook == values["destination"]
        and source.direction == "OUT" and destination.direction == "IN"
        and source.recorded_by_id == destination.recorded_by_id == user.pk
        and all(getattr(leg, key) == value for leg in (source, destination) for key, value in expected.items())
        and all(not leg.supplier_id and not getattr(leg, "customer_id", None) for leg in (source, destination))
    )


def _existing(key, values, user):
    row = CashTransfer.objects.select_related("source_entry", "destination_entry").filter(submission_key=key).first()
    if row is not None:
        if not _matches_pair(row.source_entry, row.destination_entry, values, user):
            raise ValueError("Bu form başka bir aktarımda kullanıldı. Sayfayı yenileyip tekrar deneyin.")
        if row.source_entry.voided_at or row.destination_entry.voided_at:
            raise ValueError("Bu virman geri alınmış. Yeni işlem için sayfayı yenileyin.")
    return row


def create_cash_transfer(user, values):
    """Never touch a customer/supplier or post a single leg by itself."""
    # The public entry point validates every field. Repeat the invariants here.
    books = dict(CASHBOOK_CHOICES)
    source, destination = values["source"], values["destination"]
    if source not in books or destination not in books or source == destination:
        raise ValueError("Farklı iki geçerli kasa seçin.")
    if values["currency"] not in dict(CashEntry.CURRENCIES):
        raise ValueError("Geçerli bir para birimi seçin.")
    if values["date"] > timezone.localdate() or values["amount"] <= 0:
        raise ValueError("Geçerli tarih ve tutar girin.")
    key = values["submission_key"]
    try:
        with transaction.atomic():
            existing = _existing(key, values, user)
            if existing:
                return existing, False
            openings = CashOpeningBalance.objects.select_for_update().filter(
                cashbook__in=(source, destination), currency=values["currency"],
            ).order_by("pk")
            if any(values["date"] < seed.date for seed in openings):
                raise ValueError("Virman tarihi seçili kasalardan birinin açılış tarihinden önce olamaz.")
            common = {key: values[key] for key in ("currency", "date", "amount", "description")}
            common["recorded_by"] = user
            outgoing = CashEntry.objects.create(
                **common, cashbook=source, direction="OUT", submission_key=uuid5(key, "virman-out"),
            )
            incoming = CashEntry.objects.create(
                **common, cashbook=destination, direction="IN", submission_key=uuid5(key, "virman-in"),
            )
            row = CashTransfer.objects.create(
                source_entry=outgoing, destination_entry=incoming, submission_key=key,
            )
            return row, True
    except IntegrityError:
        # Unique deterministic leg keys and the master key make simultaneous
        # submissions idempotent; rollback before rereading a committed pair.
        existing = _existing(key, values, user)
        if existing:
            return existing, False
        raise


@transaction.atomic
def undo_cash_transfer(transfer_id, user, reason):
    row = CashTransfer.objects.select_for_update().filter(pk=transfer_id).first()
    if row is None:
        raise ValueError("Virman kaydı bulunamadı.")
    entries = {
        leg.pk: leg for leg in CashEntry.objects.select_for_update()
        .filter(pk__in=(row.source_entry_id, row.destination_entry_id)).order_by("pk")
    }
    source = entries[row.source_entry_id]
    destination = entries[row.destination_entry_id]
    values = {key: getattr(source, key) for key in ("currency", "date", "amount", "description")}
    values.update(source=source.cashbook, destination=destination.cashbook)
    # An unexpected partial or altered historical pair requires review, not
    # an automatic repair that might change a different financial record.
    if (source.cashbook == destination.cashbook or source.cashbook not in dict(CASHBOOK_CHOICES)
            or destination.cashbook not in dict(CASHBOOK_CHOICES)
            or not _matches_pair(source, destination, values, source.recorded_by)
            or bool(source.voided_at) != bool(destination.voided_at)):
        raise ValueError("Virmanın iki kasa hareketi uyumlu değil. Kayıtlar değiştirilmedi.")
    if source.voided_at:
        return False
    if not reason or len(reason) > 200:
        raise ValueError("Geri alma nedenini girin (en fazla 200 karakter).")
    now = timezone.now()
    for entry in entries.values():
        entry.voided_at = now
        entry.voided_by = user
        entry.void_reason = reason
        # Normal save signals preserve the existing operation-grouped audit.
        entry.save(update_fields=["voided_at", "voided_by", "void_reason"])
    return True


def _destination(pk):
    return reverse("cash_transfer") + "?" + urlencode({"virman": pk})


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def cash_transfer(request):
    if not has_full_access(request.user):
        raise PermissionDenied

    today = timezone.localdate()
    initial = {"date": today, "currency": "TRY", "submission_key": uuid4()}
    if request.GET.get("source") in dict(CASHBOOK_CHOICES):
        initial["source"] = request.GET["source"]
    if request.GET.get("currency") in dict(CashEntry.CURRENCIES):
        initial["currency"] = request.GET["currency"]
    action = request.POST.get("action")
    if request.method == "POST" and action == "undo":
        undo = CashTransferUndoForm(request.POST)
        if not undo.is_valid():
            messages.error(request, "Virmanın iki tarafını geri almak için neden yazın ve onaylayın.")
        else:
            pk = undo.cleaned_data["transfer_id"]
            try:
                changed = undo_cash_transfer(pk, request.user, undo.cleaned_data["reason"])
            except ValueError as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, "Virmanın her iki kasa hareketi birlikte geri alındı." if changed
                                 else "Bu virman daha önce geri alınmış.")
                return redirect(_destination(pk))
        return redirect("cash_transfer")

    form = CashTransferForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST" and form.is_valid():
        if action != "create":
            form.add_error(None, "Geçersiz işlem.")
        else:
            try:
                row, created = create_cash_transfer(request.user, form.cleaned_data)
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                messages.success(request, "Virman iki kasaya kaydedildi." if created else "Bu virman zaten kaydedildi.")
                return redirect(_destination(row.pk))

    history = CashTransfer.objects.select_related(
        "source_entry__recorded_by", "source_entry__voided_by", "destination_entry",
    ).order_by("-source_entry__date", "-pk")
    selected = request.GET.get("virman", "")
    if selected.isascii() and selected.isdecimal() and len(selected) <= 18:
        history = history.filter(pk=selected)
    else:
        selected = ""
    page = Paginator(history, 30).get_page(request.GET.get("sayfa"))
    return render(request, "core/cash_transfer.html", {
        "form": form, "page": page, "selected_transfer": selected,
    }, status=400 if request.method == "POST" else 200)
