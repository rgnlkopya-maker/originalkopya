from base64 import b64encode
from datetime import date, timedelta
from io import BytesIO
import json
from urllib.parse import urlencode
from uuid import UUID

import qrcode

from django import forms
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_full_access
from .retail_models import RetailActivity, RetailDress, RetailRecord


def amount(**kw):
    return forms.DecimalField(max_digits=14, decimal_places=2, min_value=0, **kw)


class EntryForm(forms.Form):
    customer = forms.CharField(label="Müşteri adı", max_length=80)
    kind = forms.ChoiceField(label="İşlem", choices=[("sale", "Satış"), ("rent", "Kiralama")])
    piece = forms.CharField(label="Gelinlik", max_length=40, required=False)
    model = forms.CharField(label="Model", max_length=80, required=False)
    fitting = forms.DateField(label="Prova", required=False)
    start = forms.DateField(label="Teslim tarihi")
    end = forms.DateField(label="İade tarihi", required=False)
    total = amount(label="Tutar")
    paid = amount(label="Kapora", required=False)
    deposit = amount(label="Depozito", required=False)
    note = forms.CharField(label="Not", max_length=500, required=False)

    def clean(self):
        d = super().clean()
        kind, start, end, fitting = (d.get(k) for k in ("kind","start","end","fitting"))
        if kind == "rent" and (not d.get("piece") or not end):
            raise forms.ValidationError("Kiralama için gelinlik ve iade tarihi seçin.")
        if kind == "sale" and not (d.get("piece") or d.get("model")):
            raise forms.ValidationError("Gelinlik veya özel dikim modelini girin.")
        if start and end and end < start:
            raise forms.ValidationError("İade tarihi teslimden önce olamaz.")
        if start and fitting and fitting > start:
            raise forms.ValidationError("Prova tarihi teslimden sonra olamaz.")
        if d.get("total") is not None and (d.get("paid") or 0) > d["total"]:
            raise forms.ValidationError("Kapora toplam tutarı aşamaz.")
        if any(x and x.year > 9998 for x in (start, end, fitting)):
            raise forms.ValidationError("Geçerli bir tarih seçin.")
        return d


class DressForm(forms.Form):
    tag = forms.CharField(label="Etiket", max_length=40)
    model = forms.CharField(label="Model", max_length=80)
    size = forms.CharField(label="Beden", max_length=20, required=False)


class PaymentForm(forms.Form):
    amount = amount(label="Ödeme")


STEPS = {
    "sale":{"reserved":{"fitting","alteration","ready"},"fitting":{"alteration","ready"},
            "alteration":{"ready"},"ready":{"delivered"}},
    "rent":{"reserved":{"fitting","alteration","out"},"fitting":{"alteration","out"},
            "alteration":{"out"},"out":{"cleaning"},"cleaning":{"closed"}},
}
ONE = timedelta(days=1)


def error(message, status=400):
    return JsonResponse({"error": str(message)}, status=status)


def form_error(f):
    field, errors = next(iter(f.errors.items()))
    return error((f.fields[field].label + ": " if field in f.fields else "") + str(errors[0]))


def bounds(row, today):
    if row.kind == "sale":
        return row.stock_from or row.start, date.max
    if row.status == "closed" and row.ready_on:
        end = row.ready_on - ONE
    elif row.status == "cleaning" or (row.status == "out" and row.end < today):
        end = date.max
    else:
        end = row.end + ONE
    return row.start, end


def conflicts(dress, start, end, today, exclude=None):
    related = RetailRecord.objects.filter(dress=dress).exclude(status="cancelled")
    if exclude is not None:
        related = related.exclude(pk=exclude)
    return any(low <= high and low <= end and high >= start
               for low, high in (bounds(row, today) for row in related))


def iso(value):
    return value.isoformat() if value else ""


def data():
    # Legacy paid amounts remain unchanged; only active new cash entries
    # augment the retail total. A cari or cash undo immediately reopens it.
    retail_records = RetailRecord.objects.select_related("dress").annotate(
        posted_collections=Sum("cari_collections__cash_entry__amount", filter=Q(
            cari_collections__cash_entry__voided_at__isnull=True))
    )
    pieces = [{"id": x.tag, "model": x.model, "size": x.size} for x in RetailDress.objects.all()]
    records = [{
        "id": f"M-{x.pk}", "pk": x.pk, "type": x.kind, "customer": x.customer,
        "model": x.custom_model, "piece": x.dress.tag if x.dress_id else "",
        "start": iso(x.start), "end": iso(x.end), "stockFrom": iso(x.stock_from),
        "fitting": iso(x.fitting), "returnedOn": iso(x.returned_on), "readyOn": iso(x.ready_on),
        "total": float(x.total), "paid": float(x.paid + (x.posted_collections or 0)), "deposit": float(x.deposit),
        "legacyPaid": float(x.paid),
        "collectionUrl": reverse("retail_collection_detail", kwargs={"pk": x.pk}),
        "depositRefunded": x.deposit_refunded, "status": x.status, "note": x.note,
    } for x in retail_records]
    return JsonResponse({"pieces": pieces, "rows": records, "today": iso(timezone.localdate())})


@login_required
@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
def retail_preview(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    if request.method != "POST":
        if request.GET.get("data") == "1":
            return data()
        if "qr" in request.GET:
            dress = get_object_or_404(RetailDress, tag=request.GET["qr"])
            path = reverse("retail_preview") + "?" + urlencode({"urun": dress.tag})
            url = request.build_absolute_uri(path)
            png = BytesIO()
            qrcode.make(url).save(png, format="PNG")
            return render(request, "core/retail_qr_label.html", {
                "dress": dress, "calendar_path": path,
                "qr_image": b64encode(png.getvalue()).decode("ascii"),
            })
        return render(request, "core/retail_preview.html")
    if request.content_type != "application/json":
        return error("Geçersiz istek.")
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeError):
        return error("Geçersiz istek.")
    if not isinstance(payload, dict):
        return error("Geçersiz istek.")
    if payload.get("action") == "payment":
        return error("Yeni tahsilatlar için sipariş detayındaki Tahsilat bölümünü açın ve cari müşteri ile ödeme şeklini seçin.", 409)
    raw_key = payload.get("requestKey")
    try:
        request_key = UUID(raw_key) if raw_key else None
    except (ValueError, AttributeError, TypeError):
        return error("Geçersiz kayıt anahtarı.")
    # A retry after a lost response must not repeat an entry or payment.
    def replay():
        if not request_key:
            return None
        prior = RetailActivity.objects.filter(request_key=request_key).values("actor_id").first()
        if prior:
            return data() if prior["actor_id"] == request.user.pk else error("Geçersiz kayıt anahtarı.", 409)
        return None

    try:
        with transaction.atomic():
            return replay() or mutate(request, payload, request_key)
    except IntegrityError:
        return replay() or error("Kayıt tamamlanamadı. Sayfayı yenileyin.", 409)


def mutate(request, payload, request_key):
    action = payload.get("action")
    today = timezone.localdate()
    if action == "dress":
        f = DressForm(payload)
        if not f.is_valid():
            return form_error(f)
        try:
            with transaction.atomic():
                RetailDress.objects.create(**{**f.cleaned_data, "tag": f.cleaned_data["tag"].upper()}, created_by=request.user)
        except IntegrityError:
            return error("Bu etiket zaten kayıtlı.", 409)
    elif action == "entry":
        f = EntryForm(payload)
        if not f.is_valid():
            return form_error(f)
        d = f.cleaned_data
        with transaction.atomic():
            # Serialize booking and later status changes on the same physical dress.
            dress = RetailDress.objects.select_for_update().filter(tag=d["piece"]).first() if d["piece"] else None
            if request_key and RetailActivity.objects.filter(request_key=request_key, actor=request.user).exists():
                return data()
            if d["piece"] and not dress:
                return error("Bu gelinlik bulunamadı.")
            row = RetailRecord(
                dress=dress, customer=d["customer"], custom_model=d["model"] if not dress else "",
                kind=d["kind"], fitting=d["fitting"], start=d["start"],
                end=d["end"] if d["kind"] == "rent" else None,
                stock_from=min(today, d["start"]) if d["kind"] == "sale" and dress else None,
                total=d["total"], paid=d["paid"] or 0, deposit=(d["deposit"] or 0) if d["kind"] == "rent" else 0,
                note=d["note"], created_by=request.user,
            )
            if dress and conflicts(dress, *bounds(row, today), today):
                return error("Bu gelinlik seçilen tarihte müsait değil.", 409)
            row.save()
            RetailActivity.objects.create(record=row, actor=request.user, action="created", request_key=request_key)
    elif action in ("status","refund"):
        pk = payload.get("pk")
        if type(pk) is not int or not 1 <= pk <= 2**63-1:
            return error("Kayıt bulunamadı.", 404)
        with transaction.atomic():
            record = RetailRecord.objects.filter(pk=pk).values("dress_id").first()
            if not record:
                return error("Kayıt bulunamadı.", 404)
            dress = RetailDress.objects.select_for_update().get(pk=record["dress_id"]) if record["dress_id"] else None
            row = RetailRecord.objects.select_for_update().get(pk=pk)
            if request_key and RetailActivity.objects.filter(request_key=request_key, actor=request.user).exists():
                return data()
            event_amount = None
            if action == "status":
                status = payload.get("status")
                if not isinstance(status,str) or status not in STEPS[row.kind].get(row.status, set()):
                    return error("İşlem durumu değişti. Listeyi yenileyin.", 409)
                if status == "out" and (today < row.start or today > row.end):
                    return error("Teslim bugün planlanan kiralama aralığında değil.", 409)
                if status in ("out","delivered") and dress and conflicts(dress,today,today,today,exclude=row.pk):
                    return error("Bu gelinlik bugün başka bir işlemde.", 409)
                row.status = status
                if status == "cleaning":
                    row.returned_on = today
                if status == "closed":
                    row.ready_on = today
                row.save(update_fields=["status","returned_on","ready_on"])
            elif action == "refund":
                if not row.returned_on or not row.deposit or row.deposit_refunded:
                    return error("İade edilebilir depozito bulunamadı.", 409)
                row.deposit_refunded = True
                row.save(update_fields=["deposit_refunded"])
                event_amount = row.deposit
            RetailActivity.objects.create(record=row, actor=request.user,
                                          action=row.status if action == "status" else action, amount=event_amount, request_key=request_key)
    else:
        return error("Geçersiz işlem.")
    return data()
