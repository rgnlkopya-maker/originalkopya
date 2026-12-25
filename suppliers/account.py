from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Max
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import formats, timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods

from app_settings.access import has_full_access
from product_cards.models import Material
from core.party_account import account_query, render_account
from core.party_payment_views import PartyPaymentForm, save_payment, settlement_rows
from core.cari_instruments import instrument_rows
from .models import Supplier, SupplierPurchase, PurchaseInvoice
from .currency import supplier_currency


class MaterialChoice(forms.ModelChoiceField):
    def label_from_instance(self, material):
        return f"{material.kod} – {material.ad} ({material.get_birim_display()})"


class SupplierPurchaseForm(forms.Form):
    material = MaterialChoice(queryset=Material.objects.none(), label="Malzeme")
    date = forms.DateField(label="Alış tarihi", widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}))
    quantity = forms.DecimalField(label="Miktar / Metraj", min_value=Decimal("0.001"), max_digits=14, decimal_places=3, localize=True)
    unit_price = forms.DecimalField(label="Birim fiyat", min_value=Decimal("0.0001"), max_digits=14, decimal_places=4, localize=True)
    currency = forms.ChoiceField(label="Para birimi", choices=SupplierPurchase.CURRENCIES, initial="TRY")
    description = forms.CharField(label="Açıklama", required=False, max_length=1000, widget=forms.Textarea(attrs={"rows": 2}))
    submission_key = forms.UUIDField(widget=forms.HiddenInput())
    currency_shown = forms.CharField(widget=forms.HiddenInput(), max_length=3)
    separate_purchase = forms.BooleanField(required=False, label="Benzer fatura varsa bu alışın ayrı bir işlem olduğunu onaylıyorum.")


    def __init__(self, *args, supplier=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.supplier = supplier
        if supplier is not None:
            self.fields["currency"].disabled = True
            self.fields["currency"].required = False
            self.initial["currency"] = supplier.currency
            self.initial["currency_shown"] = supplier.currency
        self.fields["material"].queryset = Material.objects.filter(aktif=True).order_by("ad", "kod")
        for key in ("quantity", "unit_price"):
            self.fields[key].widget.attrs["inputmode"] = "decimal"
        self.initial.update(date=timezone.localdate(), submission_key=uuid4())

    def clean(self):
        data = super().clean()
        if self.supplier is not None:
            try:
                data["currency"] = supplier_currency(self.supplier, data.get("currency_shown"))
            except ValueError as exc:
                self.add_error("currency", str(exc))
        if "quantity" in data and "unit_price" in data:
            data["total"] = (data["quantity"] * data["unit_price"]).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            if data["total"] <= 0:
                self.add_error("unit_price", "Toplam, para biriminin en küçük değerinden az olamaz.")
        return data


def _write_purchase(supplier, user, data):
    material = data["material"]
    fields = dict(supplier=supplier, material=material, material_code=material.kod,
                  material_name=material.ad, unit=material.get_birim_display(),
                  created_by=user, **{key: data[key] for key in ("date", "quantity", "unit_price", "currency", "total", "description", "submission_key")})
    try:
        with transaction.atomic():
            locked = Supplier.objects.select_for_update().get(pk=supplier.pk)
            if not locked.aktif:
                raise ValueError("Tedarikçi artık aktif değil.")
            supplier_currency(locked, data["currency"])
            # Idempotent retry wins before checking whether the invoice ledger changed.
            existing = SupplierPurchase.objects.filter(submission_key=data["submission_key"]).first()
            if existing:
                return "duplicate" if all(getattr(existing, key) == fields[key] for key in (
                    "supplier", "material", "created_by", "date", "quantity", "unit_price", "currency", "description")) else "conflict"
            if not Material.objects.filter(pk=material.pk, aktif=True, birim=material.birim).exists():
                raise ValueError("Malzeme veya birimi değişti; formu yenileyin.")
            from datetime import timedelta
            candidate = PurchaseInvoice.objects.filter(supplier=locked, currency=data["currency"], cari_posted=True,
                deleted_at__isnull=True, invoice_date__range=(data["date"]-timedelta(days=min(7,data["date"].toordinal()-1)),
                    data["date"]+timedelta(days=min(7,date.max.toordinal()-data["date"].toordinal()))))
            similar = candidate.filter(lines__material=material, lines__quantity=data["quantity"]).exists() or candidate.filter(
                Q(subtotal=data["total"]) | Q(subtotal=data["total"] - F("vat")), invoice_date=data["date"]).exists()
            if similar and not data.get("separate_purchase"):
                raise ValueError("Benzer kayıtlı alış faturası var. Aynı alışsa tekrar kaydetmeyin; ayrı bir işlemse onay kutusunu işaretleyin.")
            SupplierPurchase.objects.create(**fields)
        return "created"
    except IntegrityError:
        existing = SupplierPurchase.objects.filter(submission_key=data["submission_key"]).first()
        if existing is None:
            raise
        if all(getattr(existing, key) == fields[key] for key in (
                "supplier", "material", "created_by", "date", "quantity", "unit_price", "currency", "description")):
            return "duplicate"
        return "conflict"


def _account_rows(supplier):
    rows = []
    for purchase in supplier.purchases.all():
        rows.append({"date": purchase.date, "sequence_at": purchase.created_at, "kind": "Mal alışı", "reference": f"{purchase.material_code} – {purchase.material_name}",
                     "quantity": purchase.quantity, "unit": purchase.unit, "unit_price": purchase.unit_price, "description": purchase.description,
                     "currency": purchase.currency, "debt": purchase.total, "key": (purchase.date, purchase.pk, 0)})
    for invoice in supplier.purchase_invoices.filter(cari_posted=True, deleted_at__isnull=True).annotate(cari_sequence_at=Max("cari_events__created_at", filter=Q(cari_events__action="POST"))).prefetch_related("lines"):
        parts = [
            f"{line.description} · {_localized_decimal(line.quantity)} {line.material_unit}".strip()
            + f" × {_localized_decimal(line.unit_price)} {invoice.get_currency_display()}"
            for line in invoice.lines.all()
        ]
        rows.append({
            "date": invoice.invoice_date, "sequence_at": invoice.cari_sequence_at or invoice.created_at, "kind": "Alış faturası", "reference": invoice.number,
            "invoice_link": reverse("purchase_invoice_detail", kwargs={"pk": invoice.pk}),
            "description": "\n".join(parts), "currency": invoice.currency, "debt": invoice.total,
            "key": (invoice.invoice_date, invoice.pk, 3),
        })
    rows.extend(settlement_rows(supplier))
    rows.extend(instrument_rows(supplier))
    rows.sort(key=lambda row: row["key"], reverse=True)
    return rows


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def supplier_account(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçi cari hesabını görme yetkiniz yok.")
    supplier = get_object_or_404(Supplier, pk=pk)
    is_post = request.method == "POST"
    payment_post = is_post and request.POST.get("action") == "party_payment"
    payment_form = PartyPaymentForm(request.POST if payment_post else None, party=supplier)
    form = SupplierPurchaseForm(request.POST if is_post and not payment_post else None, supplier=supplier)
    if payment_post:
        if payment_form.is_valid():
            try:
                created = save_payment(supplier, request.user, payment_form.cleaned_data)
            except ValueError as exc:
                payment_form.add_error(None,str(exc))
            else:
                messages.success(request,"Ödeme cari hesaba ve kasaya kaydedildi." if created else "Bu ödeme zaten kayıtlı.")
                return redirect("supplier_account",pk=pk)
    elif is_post:
        if not supplier.aktif:
            return HttpResponseForbidden("Pasif tedarikçiye mal alışı kaydedilemez.")
        if form.is_valid():
            try:
                saved = _write_purchase(supplier, request.user, form.cleaned_data)
            except ValueError as exc:
                form.add_error(None, str(exc))
            else:
                if saved in ("created", "duplicate"):
                    messages.success(request, "Mal alışı cari hesaba kaydedildi." if saved == "created" else "Bu mal alışı zaten kayıtlı.")
                    url = reverse("supplier_account", kwargs={"pk": pk})
                    query = account_query(request.GET, is_supplier=True)
                    return redirect(f"{url}?{query}" if query else url)
                form.add_error(None, "Bu form daha önce kullanıldı. Sayfayı yenileyip yeniden deneyin.")
    rows = _account_rows(supplier)
    from collections import defaultdict
    current = defaultdict(Decimal)
    if supplier.currency:
        current[supplier.currency] = Decimal(0)
    for row in rows:
        current[row["currency"]] += row.get("debt",Decimal(0)) - row.get("paid",Decimal(0))
    return render_account(request, rows, template="suppliers/account.html",
                          name=supplier.ad, is_supplier=True, supplier=supplier, form=form,
                          payment_form=payment_form if supplier.aktif and supplier.currency else None,
                          current_balances=[{"currency":"TL" if key=="TRY" else key,"amount":value} for key,value in sorted(current.items())])


def _localized_decimal(value):
    return format(value.normalize(), "f").replace(".", formats.get_format("DECIMAL_SEPARATOR"))


@login_required
@never_cache
@require_GET
def supplier_last_price(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçi alış fiyatlarını görme yetkiniz yok.")
    supplier = get_object_or_404(Supplier, pk=pk)
    material_id = request.GET.get("material", "")
    if not material_id.isdecimal() or len(material_id) > 18:
        return JsonResponse({"detail": "Geçerli bir malzeme seçin."}, status=400)
    material = get_object_or_404(Material, pk=int(material_id), aktif=True)
    history = SupplierPurchase.objects.filter(supplier=supplier, material=material)
    if supplier.currency:
        history = history.filter(currency=supplier.currency)
    try:
        through = request.GET.get("through", "")
        if through:
            history = history.filter(date__lte=date.fromisoformat(through))
    except ValueError:
        return JsonResponse({"detail": "Alış tarihi geçersiz."}, status=400)
    previous = history.order_by("-date", "-pk").first()
    if previous is None:
        return JsonResponse({"found": False})
    return JsonResponse({
        "found": True,
        "date": previous.date.strftime("%d.%m.%Y"),
        "quantity": _localized_decimal(previous.quantity),
        "unit": previous.unit,
        "unit_price": _localized_decimal(previous.unit_price),
        "currency": previous.currency,
        "currency_label": previous.get_currency_display(),
        "same_unit": previous.unit == material.get_birim_display(),
    })


