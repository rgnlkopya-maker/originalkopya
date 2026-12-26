"""Dated internal cari corrections. Never writes cash or external accounts."""
from django import forms
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.http import HttpResponseForbidden
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from .instrument_models import NegotiableInstrument, InstrumentCariCorrection, InstrumentMovement

CUSTOMER_STATES = ("PORTFOLIO", "BANK", "ENDORSED", "COLLECTED")
INVALID_STATES = ("CANCELLED", "RETURNED", "BOUNCED")
# Moli's supplier balances only credit dated endorsements/own payments.
SUPPLIER_DATE_REQUIRED = True


def with_supplier_credit_sequence(queryset):
    latest = InstrumentMovement.objects.filter(instrument_id=OuterRef("pk"), action="CARI_SUPPLIER_CREDIT")
    return queryset.annotate(cari_supplier_sequence_at=Subquery(latest.order_by("-created_at", "-pk").values("created_at")[:1]))


def supplier_sequence_at(record):
    # Existing receipts have always used creation time; after a returned
    # endorsement, a fresh endorsement gets its actual recording sequence.
    if hasattr(record, "cari_supplier_sequence_at"):
        return record.cari_supplier_sequence_at or record.created_at
    return (record.movements.filter(action="CARI_SUPPLIER_CREDIT")
            .values_list("created_at", flat=True).first()) or record.created_at


def active_legs(record):
    """Only legs the app currently counts in a party balance."""
    legs = {}
    if (record.credited_to_customer and record.customer_id and record.direction == "IN"
            and record.status in CUSTOMER_STATES):
        legs["customer"] = (record.customer_id, record.transaction_date)
    if record.supplier_id:
        if record.status == "ENDORSED":
            day = record.given_date
            if day or not SUPPLIER_DATE_REQUIRED:
                legs["supplier"] = (record.supplier_id, day)
        elif record.direction == "OUT" and record.status == "PAID":
            day = (record.given_date or record.paid_date) if SUPPLIER_DATE_REQUIRED else record.paid_date
            if record.paid_date or not SUPPLIER_DATE_REQUIRED:
                legs["supplier"] = (record.supplier_id, day)
    return legs


def available_actions(record):
    if record.status in INVALID_STATES:
        return []
    actions = list(InstrumentCariCorrection.ACTIONS[:3])
    legs = active_legs(record)
    if record.direction == "IN" and record.status == "ENDORSED" and "supplier" in legs:
        actions.append(InstrumentCariCorrection.ACTIONS[3])
    return actions


def guard_ordinary_edit(before, after):
    """Protect prior credit from edits that bypass the explicit operation."""
    if before is None or not before.pk:
        return
    old, new = active_legs(before), active_legs(after)
    if before.status in INVALID_STATES and after.status != before.status and (
            before.credited_to_customer or before.supplier_id or before.cari_corrections.exists()
            or before.movements.filter(action="CARI_CORRECTION").exists()):
        raise ValueError("İade, karşılıksız veya iptal edilen cari evrak yeniden açılamaz.")
    if old.keys() - new.keys():
        raise ValueError("Cari hareketini değiştirmek için tarih ve açıklama içeren Cari Düzeltme işlemini kullanın.")
    if "supplier" not in old and "supplier" in new:
        last_return = before.cari_corrections.filter(supplier__isnull=False).order_by("-correction_date").values_list("correction_date", flat=True).first()
        if last_return and (new["supplier"][1] is None or new["supplier"][1] < last_return):
            raise ValueError("Yeni ciro tarihi önceki tedarikçi iadesinden önce olamaz.")
    for side in old:
        old_id, old_day = old[side]
        new_id, new_day = new[side]
        if (old_id != new_id or before.amount != after.amount or before.currency != after.currency
                or before.kind != after.kind or before.direction != after.direction
                or before.document_number != after.document_number
                or (old_day != new_day and before.status == after.status)):
            raise ValueError("Cari hesabına işlenmiş evrakın ana bilgileri değiştirilemez.")


def log_new_supplier_credit(before, record, actor):
    # Preserve original baseline rows for records created at endorsement. For
    # existing records, store the actual sequence of the new posting.
    if before is not None and "supplier" not in active_legs(before) and "supplier" in active_legs(record):
        InstrumentMovement.objects.create(
            instrument=record, actor=actor, action="CARI_SUPPLIER_CREDIT",
            description="Tedarikçi carisine yeni evrak ödemesi işlendi.",
        )


def correction_hint(record, target):
    """Redirect status changes that should collect accounting context first."""
    if not active_legs(record):
        return ""
    if target in INVALID_STATES and target != record.status:
        return target
    if target == "PORTFOLIO" and record.status == "ENDORSED" and record.direction == "IN" and "supplier" in active_legs(record):
        return "SUPPLIER_RETURN"
    return ""


def correction_url(record, action):
    return reverse("instrument_cari_correction", args=[record.pk]) + "?islem=" + action


@transaction.atomic
def correct_instrument(pk, actor, action, correction_date, reason, *, expected_version):
    record = get_object_or_404(NegotiableInstrument.objects.select_for_update(), pk=pk)
    if expected_version != record.updated_at.isoformat():
        raise ValueError("Evrak değişmiş. Sayfayı yenileyip tekrar kontrol edin.")
    if action not in dict(available_actions(record)):
        raise ValueError("Bu evrak için düzeltme yapılamaz veya işlem zaten yapılmış.")
    if not reason.strip() or len(reason.strip()) > 200:
        raise ValueError("Düzeltme nedenini yazın.")
    if not correction_date or correction_date > timezone.localdate():
        raise ValueError("Düzeltme tarihi bugün veya geçmişte olmalıdır.")
    last_correction = record.cari_corrections.order_by("-correction_date").values_list("correction_date", flat=True).first()
    if last_correction and correction_date < last_correction:
        raise ValueError("Düzeltme tarihi bu evrakın önceki cari düzeltmesinden önce olamaz.")
    legs = active_legs(record)
    if action == "SUPPLIER_RETURN":
        legs = {side: val for side, val in legs.items() if side == "supplier"}
    # Legacy uncredited paper may still change custody/status, but never gets
    # a new accounting credit. Do not invent a missing original posting date.
    for party_id, day in legs.values():
        if day is None or correction_date < day:
            raise ValueError("Düzeltme tarihi mevcut cari hareketinin tarihinden önce olamaz; asıl tarih doğrulanmalıdır.")
    if legs and record.amount <= 0:
        raise ValueError("Cari hareketinin tutarı doğrulanmalıdır.")
    old_status = record.status
    reference = record.document_number or f"Evrak #{record.pk}"
    for side, (party_id, day) in legs.items():
        InstrumentCariCorrection.objects.create(
            instrument=record, **{side + "_id": party_id},
            amount=record.amount, currency=record.currency,
            original_date=day, original_sequence_at=(
                supplier_sequence_at(record) if side == "supplier" else record.created_at),
            original_status=old_status, original_kind=record.kind, reference=reference,
            correction_type=action, correction_date=correction_date, reason=reason.strip(), actor=actor,
        )
    fields = ["status", "updated_at"]
    if action == "SUPPLIER_RETURN":
        # The paper is in our custody again. Retain the original supplier
        # payment in the immutable snapshot, but clear the current recipient
        # so it may legitimately be endorsed to a new supplier later.
        from .instrument_accounting import snapshot, recheck_edited_movements
        before = snapshot(record)
        record.status = "PORTFOLIO"
        record.supplier = None
        record.given_date = None
        record.given_to = ""
        fields += ["supplier", "given_date", "given_to"]
    else:
        record.status = action
    record.save(update_fields=fields)
    if action == "SUPPLIER_RETURN":
        recheck_edited_movements(record, before, actor)
    labels = dict(InstrumentCariCorrection.ACTIONS)
    InstrumentMovement.objects.create(
        instrument=record, actor=actor, action="CARI_CORRECTION",
        description=f"{labels[action]} · {correction_date:%d.%m.%Y} · {reason.strip()}",
    )
    return record


def correction_rows(party, *, is_supplier):
    """The immutable original and equal opposite correction, net zero."""
    filters = {"supplier" if is_supplier else "customer": party}
    for item in InstrumentCariCorrection.objects.filter(**filters):
        original = {
            "date": item.original_date, "sequence_at": item.original_sequence_at,
            "kind": ("Ciro" if item.original_status == "ENDORSED" else "Evrak ödemesi") if is_supplier else "Çek / Senet tahsilatı",
            "reference": item.reference, "invoice_link": reverse("instrument_detail", args=[item.instrument_id]),
            "method": dict(NegotiableInstrument.KIND).get(item.original_kind, item.original_kind),
            "description": dict(NegotiableInstrument.KIND).get(item.original_kind, item.original_kind) + " · Asıl hareket",
            "currency": item.currency, "status": "Düzeltme kaydı mevcut",
            "key": (item.original_date, item.instrument_id, 4),
            "sort": (True, item.original_date, item.instrument_id),
        }
        correction = {
            "date": item.correction_date, "sequence_at": item.created_at,
            "kind": "Çek / Senet · " + item.get_correction_type_display(),
            "reference": item.reference, "invoice_link": original["invoice_link"],
            "description": item.reason, "currency": item.currency, "status": "Cari düzeltme",
            "key": (item.correction_date, item.instrument_id, 5),
            "sort": (True, item.correction_date, item.instrument_id),
        }
        if is_supplier:
            original["paid"] = item.amount
            correction["debt"] = item.amount
        else:
            # Both account implementations consume one of these keys.
            original.update(amount=-item.amount, cari_effect=-item.amount)
            correction.update(amount=item.amount, cari_effect=item.amount)
        yield original
        yield correction


class CorrectionForm(forms.Form):
    action = forms.ChoiceField(label="İşlem")
    correction_date = forms.DateField(label="Düzeltme tarihi", widget=forms.DateInput(attrs={"type":"date"}, format="%Y-%m-%d"), input_formats=["%Y-%m-%d"])
    reason = forms.CharField(label="Düzeltme nedeni", max_length=200, strip=True, widget=forms.Textarea(attrs={"rows":2}))
    expected_version = forms.CharField(widget=forms.HiddenInput)
    confirm = forms.BooleanField(label="Seçilen işlemin gösterilen cari etkisini onaylıyorum.")

    def __init__(self, *args, record, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["action"].choices = [("", "İşlem seçin")] + available_actions(record)
        for field in ("action", "correction_date", "reason"):
            self.fields[field].widget.attrs["class"] = "form-select" if field == "action" else "form-control"
        self.fields["confirm"].widget.attrs["class"] = "form-check-input"


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def instrument_cari_correction(request, pk):
    from .instrument_views import _manager
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    record = get_object_or_404(NegotiableInstrument.objects.select_related("customer", "supplier"), pk=pk)
    choices = available_actions(record)
    if not choices:
        messages.error(request, "Bu evrak zaten iade, karşılıksız veya iptal durumunda.", extra_tags="instrument_notice")
        return redirect("instrument_detail", pk=pk)
    initial = {"action": request.GET.get("islem", ""), "correction_date": timezone.localdate(),
               "expected_version": record.updated_at.isoformat()}
    form = CorrectionForm(request.POST if request.method == "POST" else None, record=record, initial=initial)
    if request.method == "POST" and form.is_valid():
        data = form.cleaned_data
        try:
            correct_instrument(pk, request.user, data["action"], data["correction_date"], data["reason"],
                               expected_version=data["expected_version"])
        except ValueError as exc:
            form.add_error(None, str(exc))
        else:
            messages.success(request, "Cari düzeltmesi kaydedildi.", extra_tags="instrument_notice")
            return redirect("instrument_detail", pk=pk)
    return render(request, "core/instrument_cari_correction.html", {
        "record": record, "form": form, "customer_reversal": "customer" in active_legs(record),
        "supplier_reversal": "supplier" in active_legs(record),
        "supplier_return": "SUPPLIER_RETURN" in dict(choices),
    })
