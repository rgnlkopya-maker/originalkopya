from datetime import date
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app_settings.access import has_full_access
from product_cards.models import Material
from suppliers.currency import supplier_currency
from suppliers.models import PurchaseInvoice, PurchaseInvoiceCariEvent, PurchaseInvoiceLine, Supplier, SupplierPurchase


class SupplierSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if hasattr(value, "instance"):
            option["attrs"]["data-currency"] = value.instance.currency
        return option


class PurchaseForm(forms.Form):
    supplier = forms.ModelChoiceField(
        label="Tedarikçi", queryset=Supplier.objects.filter(aktif=True).order_by("ad"),
        widget=SupplierSelect(),
    )
    number = forms.CharField(label="Resmî FT No", max_length=80)
    invoice_date = forms.DateField(label="Fatura tarihi", widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    due_date = forms.DateField(label="Vade", required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    notes = forms.CharField(label="Not", required=False, max_length=2000, widget=forms.Textarea(attrs={"rows": 2}))
    currency_shown = forms.CharField(required=False, max_length=3, widget=forms.HiddenInput())

    def clean(self):
        data = super().clean()
        supplier = data.get("supplier")
        if supplier:
            try:
                if not data.get("currency_shown"):
                    raise ValueError("Tedarikçiyi seçip gösterilen para birimini kontrol edin.")
                supplier_currency(supplier, data["currency_shown"])
            except ValueError as exc:
                self.add_error("supplier", str(exc))
        return data


class MaterialSelect(forms.Select):
    def create_option(self, name, value, label, selected, index, subindex=None, attrs=None):
        option = super().create_option(name, value, label, selected, index, subindex, attrs)
        if hasattr(value, "instance"):
            option["attrs"]["data-unit"] = value.instance.get_birim_display()
        return option


class LineForm(forms.Form):
    material = forms.ModelChoiceField(
        label="Malzeme", required=False, empty_label="Malzeme seçin",
        queryset=Material.objects.filter(aktif=True).order_by("kod").only("kod", "ad", "birim"),
        widget=MaterialSelect(),
    )
    description = forms.CharField(label="Açıklama", required=False, max_length=245,
                                  widget=forms.TextInput(attrs={"placeholder": "Hizmet / açıklama"}))
    quantity = forms.DecimalField(label="Miktar", max_digits=12, decimal_places=3, min_value=Decimal("0.001"))
    unit_price = forms.DecimalField(label="Birim fiyat", max_digits=12, decimal_places=4, min_value=0)
    vat_rate = forms.TypedChoiceField(
        label="KDV %", choices=(("0", "%0"), ("10", "%10"), ("20", "%20")),
        coerce=Decimal, initial="0",
    )


    def clean(self):
        data = super().clean()
        material = data.get("material")
        if material and "description" not in self.errors:
            extra = data.get("description", "")
            label = str(material)
            if extra:
                label = f"{label} – {extra}"
            if len(label) > PurchaseInvoiceLine._meta.get_field("description").max_length:
                self.add_error("description", "Malzeme adıyla birlikte açıklama en fazla 245 karakter olabilir.")
            else:
                data["description"] = label
        elif not material and not data.get("description") and "material" not in self.errors and "description" not in self.errors:
            self.add_error("description", "Malzeme seçin veya hizmet açıklaması yazın.")
        return data


PurchaseLines = forms.formset_factory(LineForm, extra=0, min_num=1, validate_min=True,
                                       max_num=100, validate_max=True, absolute_max=120)


def _money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@login_required
@require_GET
def invoice_hub(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    return render(request, "product_cards/invoice_hub.html")


def _parse_date(value):
    try:
        return parse_date(value)
    except ValueError:
        return None


@login_required
@require_GET
def purchase_list(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    rows = PurchaseInvoice.objects.filter(deleted_at__isnull=True).select_related("supplier")
    supplier_id = request.GET.get("supplier", "")
    start = _parse_date(request.GET.get("start", ""))
    end = _parse_date(request.GET.get("end", ""))
    query = request.GET.get("q", "").strip()[:120]
    if supplier_id.isascii() and supplier_id.isdecimal() and len(supplier_id) < 19:
        rows = rows.filter(supplier_id=int(supplier_id))
    if start:
        rows = rows.filter(invoice_date__gte=start)
    if end:
        rows = rows.filter(invoice_date__lte=end)
    if query:
        rows = rows.filter(Q(number__icontains=query) | Q(supplier__ad__icontains=query)
                           | Q(pk__in=PurchaseInvoiceLine.objects.filter(description__icontains=query).values("invoice_id")))
    rows = rows.annotate(line_count=Count("lines", distinct=True)).order_by("-invoice_date", "-pk")
    page = Paginator(rows, 50).get_page(request.GET.get("page"))
    filter_query = request.GET.copy()
    filter_query.pop("page", None)
    return render(request, "product_cards/purchase_invoice_list.html", {
        "delete_query": _purchase_list_query(request),
        "page_obj": page, "invoice_suppliers": Supplier.objects.filter(purchase_invoices__isnull=False, purchase_invoices__deleted_at__isnull=True).distinct().order_by("ad"),
        "query": query, "start": start, "end": end, "selected_supplier": supplier_id, "filter_query": filter_query.urlencode(),
    })


def _purchase_list_query(request):
    allowed = {"supplier", "start", "end", "q", "page"}
    params = request.GET.copy()
    for key in set(params).difference(allowed):
        params.pop(key, None)
    return params.urlencode()


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def purchase_delete(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    query = _purchase_list_query(request)
    list_url = reverse("purchase_invoice_list") + (f"?{query}" if query else "")
    invoices = PurchaseInvoice.objects.filter(deleted_at__isnull=True)
    if request.method == "GET":
        invoice = get_object_or_404(invoices.select_related("supplier"), pk=pk)
        if invoice.cari_posted:
            messages.error(request, "Faturayı silmek için önce cari kaydını geri alın.", extra_tags="purchase_delete")
            return redirect(list_url)
        return render(request, "product_cards/purchase_invoice_delete.html", {
            "invoice": invoice, "list_url": list_url,
        })
    if request.POST.get("confirm") != "1":
        messages.error(request, "Faturayı silmek için onay gerekli.", extra_tags="purchase_delete")
        return redirect(list_url)
    with transaction.atomic():
        invoice = get_object_or_404(invoices.select_for_update(), pk=pk)
        if invoice.cari_posted:
            messages.error(request, "Faturayı silmek için önce cari kaydını geri alın.", extra_tags="purchase_delete")
            return redirect(list_url)
        # Remove from use without erasing the original invoice or cari audit events.
        invoice.deleted_at = timezone.now()
        invoice.deleted_by = request.user
        invoice.save(update_fields=["deleted_at", "deleted_by"])
    messages.success(request, "Alış faturası listeden silindi.", extra_tags="purchase_delete")
    return redirect(list_url)


@login_required
@require_http_methods(["GET", "POST"])
def purchase_create(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    data = request.POST if request.method == "POST" else None
    initial = {"invoice_date": timezone.localdate()}
    sid = request.GET.get("supplier", "")
    if not data and sid.isascii() and sid.isdecimal() and len(sid) < 19:
        initial["supplier"] = Supplier.objects.filter(pk=int(sid), aktif=True).first()
    form = PurchaseForm(data, initial=initial)
    lines = PurchaseLines(data, prefix="lines")
    if request.method == "POST" and form.is_valid() and lines.is_valid():
        values = form.cleaned_data
        try:
            with transaction.atomic():
                supplier = Supplier.objects.select_for_update().get(pk=values["supplier"].pk, aktif=True)
                currency = supplier_currency(supplier, values["currency_shown"])
                records = []
                for line in lines.cleaned_data:
                    if not line:
                        continue
                    net = _money(line["quantity"] * line["unit_price"])
                    vat = _money(net * line["vat_rate"] / 100)
                    material = line.get("material")
                    if material and not Material.objects.filter(pk=material.pk, aktif=True, birim=material.birim).exists():
                        raise ValueError("Malzeme veya birimi değişti. Yeniden seçin.")
                    records.append(PurchaseInvoiceLine(
                        **line, net=net, vat=vat,
                        material_unit=material.get_birim_display() if material else "",
                    ))
                invoice = PurchaseInvoice.objects.create(
                    supplier=supplier, currency=currency, number=values["number"], invoice_date=values["invoice_date"],
                    due_date=values["due_date"], notes=values["notes"], created_by=request.user,
                    subtotal=sum(line.net for line in records), vat=sum(line.vat for line in records),
                )
                for record in records:
                    record.invoice = invoice
                PurchaseInvoiceLine.objects.bulk_create(records)
                from core.business_history import record_purchase_invoice_lines
                record_purchase_invoice_lines(records)
        except Supplier.DoesNotExist:
            form.add_error("supplier", "Bu tedarikçi artık aktif değil.")
        except ValueError as exc:
            form.add_error("supplier", str(exc))
        except IntegrityError:
            if not PurchaseInvoice.objects.filter(supplier=values["supplier"], number__iexact=values["number"], deleted_at__isnull=True).exists():
                raise
            form.add_error("number", "Bu tedarikçide aynı numaralı fatura zaten kayıtlı.")
        else:
            return redirect("purchase_invoice_detail", pk=invoice.pk)
    return render(request, "product_cards/purchase_invoice_form.html", {"form": form, "lines": lines})


@login_required
@require_GET
def purchase_detail(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    invoice = get_object_or_404(PurchaseInvoice.objects.filter(deleted_at__isnull=True).select_related("supplier").prefetch_related("lines"), pk=pk)
    return render(request, "product_cards/purchase_invoice_detail.html", {
        "invoice": invoice, "possible_duplicate": not invoice.cari_posted and _possible_manual_duplicate(invoice),
    })


def _possible_manual_duplicate(invoice):
    day = invoice.invoice_date
    earliest = max(date.min.toordinal(), day.toordinal() - 7)
    latest = min(date.max.toordinal(), day.toordinal() + 7)
    candidates = SupplierPurchase.objects.filter(
        supplier_id=invoice.supplier_id, currency=invoice.currency,
        date__range=(date.fromordinal(earliest), date.fromordinal(latest)),
    )
    if candidates.filter(date=invoice.invoice_date, total__in=[invoice.subtotal, invoice.total]).exists():
        return True
    keys = {(line.material_id, line.quantity) for line in invoice.lines.all() if line.material_id}
    if not keys:
        return False
    return any(pair in keys for pair in candidates.filter(
        material_id__in={key[0] for key in keys}
    ).values_list("material_id", "quantity"))


@login_required
@require_POST
def purchase_cari_action(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    destination = redirect("purchase_invoice_detail", pk=pk)
    action = request.POST.get("action")
    if action not in {"post", "unpost"} or request.POST.get("confirm") != "1":
        messages.error(request, "Cari işlem için onay gerekli.", extra_tags="purchase_cari")
        return destination
    with transaction.atomic():
        invoice = get_object_or_404(
            PurchaseInvoice.objects.select_for_update(of=("self",)).filter(deleted_at__isnull=True)
            .select_related("supplier").prefetch_related("lines"), pk=pk,
        )
        supplier = Supplier.objects.select_for_update().get(pk=invoice.supplier_id)
        post = action == "post"
        if invoice.cari_posted == post:
            messages.info(request, "Fatura zaten cariye kayıtlı." if post else "Faturanın aktif cari kaydı yok.", extra_tags="purchase_cari")
            return destination
        if post:
            try:
                supplier_currency(supplier, invoice.currency)
                if not supplier.aktif:
                    raise ValueError("Pasif tedarikçiye fatura kaydedilemez.")
                if not invoice.lines.all() or invoice.total <= 0:
                    raise ValueError("Cariye işlemek için fatura toplamı sıfırdan büyük olmalı.")
                if _possible_manual_duplicate(invoice) and request.POST.get("separate_purchase") != "1":
                    raise ValueError("Benzer bir Mal Alışı var. Aynı alışsa ikinci kez kaydetmeyin.")
            except ValueError as exc:
                messages.error(request, str(exc), extra_tags="purchase_cari")
                return destination
        invoice.cari_posted = post
        invoice.save(update_fields=["cari_posted"])
        PurchaseInvoiceCariEvent.objects.create(invoice=invoice, actor=request.user, action="POST" if post else "UNPOST")
    messages.success(
        request,
        "Alış faturası tedarikçi carisine borç olarak kaydedildi." if post else "Cari kaydı geri alındı. Alış faturası silinmedi.",
        extra_tags="purchase_cari",
    )
    return destination
