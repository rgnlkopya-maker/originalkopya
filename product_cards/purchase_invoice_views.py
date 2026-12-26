from datetime import date
import json
from decimal import Decimal, ROUND_HALF_UP

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, OuterRef, Prefetch, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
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

    revision = forms.CharField(required=False, max_length=64, widget=forms.HiddenInput())

    def __init__(self, *args, invoice=None, **kwargs):
        super().__init__(*args, **kwargs)
        if invoice is not None:
            self.fields["revision"].required = True
            # Display an old inactive supplier faithfully; saving still requires an active supplier.
            self.fields["supplier"].queryset = Supplier.objects.filter(
                Q(aktif=True) | Q(pk=invoice.supplier_id)
            ).order_by("ad")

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
    line_id = forms.IntegerField(required=False, min_value=1, widget=forms.HiddenInput())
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

    def __init__(self, *args, existing_lines=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.existing_lines = existing_lines or {}
        # Do not trust a hidden identifier from another invoice. Only own lines
        # can expose a historical material or non-current VAT option.
        line_key = self.data.get(self.add_prefix("line_id")) if self.is_bound else self.initial.get("line_id")
        try:
            self.original_line = self.existing_lines.get(int(line_key))
        except (TypeError, ValueError):
            self.original_line = None
        if self.original_line:
            old = self.original_line
            if old.material_id:
                self.fields["material"].queryset = Material.objects.filter(
                    Q(aktif=True) | Q(pk=old.material_id)
                ).order_by("kod").only("kod", "ad", "birim")
            rate = _rate_value(old.vat_rate)
            if rate not in {"0", "10", "20"}:
                self.fields["vat_rate"].choices = [
                    *self.fields["vat_rate"].choices, (rate, f"%{rate} (eski kayıt)")
                ]

    def clean(self):
        data = super().clean()
        line_id = data.get("line_id")
        if line_id and line_id not in self.existing_lines:
            self.add_error("line_id", "Fatura kalemi bu faturaya ait değil.")
        material = data.get("material")
        old = self.original_line
        if "description" in self.errors:
            return data
        detail = data.get("description", "")
        if material:
            if old and old.material_id == material.pk and detail == _description_input(old):
                # Keep the original label snapshot even when its material card
                # was renamed since the invoice was entered.
                label = old.description
            else:
                label = str(material)
                if detail:
                    label += " – " + detail
            if len(label) > self.fields["description"].max_length:
                self.add_error("description", "Malzeme adıyla birlikte açıklama en fazla 245 karakter olabilir.")
            else:
                data["description"] = label
        elif not detail and "material" not in self.errors:
            self.add_error("description", "Malzeme seçin veya hizmet açıklaması yazın.")
        return data


PurchaseLines = forms.formset_factory(LineForm, extra=0, min_num=1, validate_min=True,
                                       max_num=100, validate_max=True, absolute_max=120)


def _money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _rate_value(value):
    return format(value.normalize(), "f")


def _description_input(line):
    if line.material_id:
        material_label = str(line.material)
        if line.description == material_label:
            return ""
        prefix = material_label + " – "
        if line.description.startswith(prefix):
            return line.description[len(prefix):]
    # Free-form service or old renamed material: show the exact old wording
    # rather than guessing the material name and silently modifying the invoice.
    return line.description


def _revision(invoice, records):
    """Include all editable fields, line IDs and last cari transition in the token."""
    invoice_state = [
        invoice.pk, invoice.supplier_id, invoice.currency, invoice.number,
        invoice.invoice_date, invoice.due_date, invoice.notes, invoice.subtotal, invoice.vat,
        invoice.cari_posted, invoice.deleted_at,
        invoice.cari_events.order_by("-pk").values_list("pk", flat=True).first(),
    ]
    line_state = [[
        row.pk, row.material_id, row.material_unit, row.description, row.quantity,
        row.unit_price, row.vat_rate, row.net, row.vat,
        # If a material was renamed, archived or changed unit mid-edit, a
        # stale optional-description field must not regenerate its old label.
        [row.material.kod, row.material.ad, row.material.birim, row.material.aktif] if row.material_id else None,
    ] for row in records]
    payload = json.dumps([invoice_state, line_state], default=str, ensure_ascii=False,
                         separators=(",", ":"))
    return salted_hmac("purchase-invoice-edit-v1", payload, algorithm="sha256").hexdigest()


def _line_initial(records):
    return [{
        "line_id": row.pk, "material": row.material_id,
        "description": _description_input(row), "quantity": row.quantity,
        "unit_price": row.unit_price, "vat_rate": _rate_value(row.vat_rate),
    } for row in records]


def _line_payloads(cleaned_rows, previous):
    # Validate again while the invoice and selected supplier are locked.
    entries = [dict(value) for value in cleaned_rows if value]
    if not entries:
        raise ValueError("En az bir fatura kalemi girin.")
    material_ids = {entry["material"].pk for entry in entries if entry.get("material")}
    locked_materials = {m.pk: m for m in Material.objects.select_for_update().filter(
        pk__in=material_ids).order_by("pk")}
    seen = set()
    payloads = []
    for entry in entries:
        line_id = entry.pop("line_id", None)
        if line_id is not None and (line_id not in previous or line_id in seen):
            raise ValueError("Fatura kalemleri değişti. Sayfayı yenileyip yeniden deneyin.")
        if line_id is not None:
            seen.add(line_id)
        old = previous.get(line_id)
        material = entry.get("material")
        same_material = bool(old and old.material_id and material and old.material_id == material.pk)
        if material:
            current = locked_materials.get(material.pk)
            if (current is None or current.birim != material.birim or str(current) != str(material)
                    or (not current.aktif and not same_material)):
                raise ValueError("Malzeme adı, birimi veya durumu değişti. Yeniden seçin.")
            entry["material"] = current
        if old and old.quantity == entry["quantity"] and old.unit_price == entry["unit_price"] and old.vat_rate == entry["vat_rate"]:
            # Existing amounts are snapshots: header-only edits do not rewrite them.
            net, vat = old.net, old.vat
        else:
            net = _money(entry["quantity"] * entry["unit_price"])
            vat = _money(net * entry["vat_rate"] / 100)
        entry.update(net=net, vat=vat, material_unit=(
            old.material_unit if same_material else material.get_birim_display() if material else
            old.material_unit if old and old.material_id is None else ""
        ))
        payloads.append((line_id, entry))
    return payloads, seen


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
    rows = rows.annotate(
        line_count=Count("lines", distinct=True),
        ever_posted=Exists(PurchaseInvoiceCariEvent.objects.filter(invoice_id=OuterRef("pk"), action="POST")),
    ).order_by("-invoice_date", "-pk")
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
    return _purchase_form(request)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def purchase_edit(request, pk):
    return _purchase_form(request, pk)


def _purchase_form(request, pk=None):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    data = request.POST if request.method == "POST" else None
    invoice = None
    prior = []
    initial = {"invoice_date": timezone.localdate()}
    if pk is not None:
        invoice = get_object_or_404(PurchaseInvoice.objects.filter(deleted_at__isnull=True)
                                    .select_related("supplier"), pk=pk)
        if invoice.cari_posted or invoice.cari_events.filter(action="POST").exists():
            messages.error(request, "Yalnızca daha önce cariye işlenmemiş faturalar düzenlenebilir.",
                           extra_tags="purchase_edit")
            return redirect("purchase_invoice_detail", pk=pk)
        prior = list(invoice.lines.select_related("material").order_by("pk"))
        initial = {
            "supplier": invoice.supplier_id, "number": invoice.number, "invoice_date": invoice.invoice_date,
            "due_date": invoice.due_date, "notes": invoice.notes, "currency_shown": invoice.currency,
            "revision": _revision(invoice, prior),
        }
    elif not data:
        # Preserve the existing optional supplier preselection for new invoices.
        sid = request.GET.get("supplier", "")
        if sid.isascii() and sid.isdecimal() and len(sid) < 19:
            initial["supplier"] = Supplier.objects.filter(pk=int(sid), aktif=True).first()
    form = PurchaseForm(data, initial=initial, invoice=invoice)
    lines = PurchaseLines(data, prefix="lines", initial=_line_initial(prior),
                          form_kwargs={"existing_lines": {row.pk: row for row in prior}})
    if request.method == "POST" and form.is_valid() and lines.is_valid():
        values = form.cleaned_data
        try:
            with transaction.atomic():
                locked = None
                previous = {}
                if invoice is not None:
                    # Posting, deleting and editing take the same invoice lock.
                    locked = get_object_or_404(PurchaseInvoice.objects.select_for_update()
                                               .filter(deleted_at__isnull=True), pk=pk)
                    if locked.cari_posted or locked.cari_events.filter(action="POST").exists():
                        messages.error(request, "Yalnızca daha önce cariye işlenmemiş faturalar düzenlenebilir.",
                                       extra_tags="purchase_edit")
                        return redirect("purchase_invoice_detail", pk=pk)
                    old_records = list(locked.lines.select_for_update(of=("self",))
                                       .select_related("material").order_by("pk"))
                    if not constant_time_compare(values["revision"], _revision(locked, old_records)):
                        raise ValueError("Fatura başka bir işlem sırasında değişti. Sayfayı yenileyip yeniden düzenleyin.")
                    previous = {row.pk: row for row in old_records}
                supplier = Supplier.objects.select_for_update().get(pk=values["supplier"].pk, aktif=True)
                currency = supplier_currency(supplier, values["currency_shown"])
                payloads, seen = _line_payloads(lines.cleaned_data, previous)
                header = dict(
                    supplier=supplier, currency=currency, number=values["number"], invoice_date=values["invoice_date"],
                    due_date=values["due_date"], notes=values["notes"], subtotal=sum(row["net"] for _, row in payloads),
                    vat=sum(row["vat"] for _, row in payloads),
                )
                if locked is None:
                    locked = PurchaseInvoice.objects.create(created_by=request.user, **header)
                else:
                    # Update this existing document, keeping the original ID, creator
                    # and cari posting/undo events. Audit middleware records changes.
                    changed_fields = []
                    for field, value in header.items():
                        if getattr(locked, field) != value:
                            setattr(locked, field, value)
                            changed_fields.append(field)
                    if changed_fields:
                        locked.save(update_fields=changed_fields)
                new_records = []
                for line_id, row in payloads:
                    if line_id is None:
                        new_records.append(PurchaseInvoiceLine(invoice=locked, **row))
                    else:
                        old = previous[line_id]
                        changed_fields = []
                        for field, value in row.items():
                            if getattr(old, field) != value:
                                setattr(old, field, value)
                                changed_fields.append(field)
                        if changed_fields:
                            old.save(update_fields=changed_fields)
                for line_id in previous.keys() - seen:
                    previous[line_id].delete()  # Only explicitly removed rows, audited before deletion.
                if new_records:
                    PurchaseInvoiceLine.objects.bulk_create(new_records)
                    from core.business_history import record_purchase_invoice_lines
                    record_purchase_invoice_lines(new_records)
        except Supplier.DoesNotExist:
            form.add_error("supplier", "Bu tedarikçi artık aktif değil.")
        except ValueError as exc:
            form.add_error(None, str(exc))
        except IntegrityError:
            duplicate = PurchaseInvoice.objects.filter(
                supplier=values["supplier"], number__iexact=values["number"], deleted_at__isnull=True)
            if invoice is not None:
                duplicate = duplicate.exclude(pk=invoice.pk)
            if not duplicate.exists():
                raise
            form.add_error("number", "Bu tedarikçide aynı numaralı fatura zaten kayıtlı.")
        else:
            if invoice is not None:
                messages.success(request, "Alış faturası güncellendi. Cari hesaba otomatik işlenmedi.",
                                 extra_tags="purchase_edit")
            return redirect("purchase_invoice_detail", pk=locked.pk)
    return render(request, "product_cards/purchase_invoice_form.html", {"form": form, "lines": lines, "invoice": invoice})


@login_required
@never_cache
@require_GET
def purchase_detail(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    invoice = get_object_or_404(
        PurchaseInvoice.objects.filter(deleted_at__isnull=True).select_related("supplier")
        .prefetch_related(Prefetch("lines", queryset=PurchaseInvoiceLine.objects.select_related("material")
                                   .order_by("pk"))), pk=pk,
    )
    return render(request, "product_cards/purchase_invoice_detail.html", {
        "invoice": invoice, "possible_duplicate": not invoice.cari_posted and _possible_manual_duplicate(invoice),
        "can_edit_purchase": not invoice.cari_posted and not invoice.cari_events.filter(action="POST").exists(),
        "purchase_revision": _revision(invoice, list(invoice.lines.all())),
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
            .select_related("supplier")
            .prefetch_related(Prefetch("lines", queryset=PurchaseInvoiceLine.objects.select_related("material")
                                       .order_by("pk"))), pk=pk,
        )
        supplier = Supplier.objects.select_for_update().get(pk=invoice.supplier_id)
        post = action == "post"
        if invoice.cari_posted == post:
            messages.info(request, "Fatura zaten cariye kayıtlı." if post else "Faturanın aktif cari kaydı yok.", extra_tags="purchase_cari")
            return destination
        if post:
            shown_revision = request.POST.get("revision", "")
            if shown_revision or not invoice.cari_events.filter(action="POST").exists():
                # A detail page opened before an edit must not post unseen
                # totals. Require fresh review for first posting; old historical
                # repost callers remain compatible when no token is supplied.
                if len(shown_revision) != 64 or not constant_time_compare(
                        shown_revision, _revision(invoice, list(invoice.lines.all()))):
                    messages.error(request, "Fatura değişmiş veya eski bir sayfa açık. Güncel faturayı kontrol edip yeniden onaylayın.",
                                   extra_tags="purchase_cari")
                    return destination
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
