from copy import copy
from urllib.parse import parse_qsl, urlencode

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.db.models import F, Q, Value
from django.db.models.functions import Lower, Replace
from django.http import HttpResponseBadRequest, HttpResponseForbidden, HttpResponseRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from suppliers.models import Supplier
from .cari_instruments import validate_new_customer, validate_supplier, before_create, link_supplier
from .instrument_cari_corrections import correction_hint, correction_url, guard_ordinary_edit, log_new_supplier_credit
from django.views.decorators.http import require_POST

from core.models import Musteri
from .instrument_models import NegotiableInstrument, InstrumentEndorser, InstrumentMovement
from .instrument_accounting import (
    LABELS as BOOKKEEPING_LABELS, annotate_bookkeeping, applicable, latest_action, log_mark,
    mark_action, pending_bookkeeping, recheck_edited_movements, snapshot,
)
from .instrument_drive_oauth import connected as drive_is_connected
from product_cards.invoice_models import BizimHesapCustomerMapping


def _manager(user):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=["patron", "mudur"]).exists())

BANK_NAMES = [
    "Akbank",
    "Alternatif Bank",
    "Anadolubank",
    "Arap Türk Bankası",
    "Bank of China Turkey",
    "Burgan Bank",
    "Citibank",
    "Colendi Bank",
    "DenizBank",
    "Deutsche Bank",
    "Enpara Bank",
    "Fibabanka",
    "Freedom Bank",
    "FUPS Bank",
    "Hepsi Bank",
    "HSBC",
    "ICBC Turkey Bank",
    "ING Bank",
    "Intesa Sanpaolo",
    "JPMorgan Chase Bank",
    "MUFG Bank Turkey",
    "Odeabank",
    "QNB Bank",
    "Société Générale",
    "Şekerbank",
    "Ziraat Bankası",
    "Turkland Bank",
    "Türk Ekonomi Bankası (TEB)",
    "Türk Ticaret Bankası",
    "Garanti BBVA",
    "Halkbank",
    "İş Bankası",
    "VakıfBank",
    "Yapı Kredi",
    "Ziraat Dinamik Banka",
    "Aktif Yatırım Bankası",
    "Aytemiz Yatırım Bankası",
    "Bank of America Yatırım Bank",
    "Bankpozitif",
    "D Yatırım Bankası",
    "Destek Yatırım Bankası",
    "Diler Yatırım Bankası",
    "Golden Global Yatırım Bankası",
    "GSD Yatırım Bankası",
    "Hedef Yatırım Bankası",
    "İller Bankası",
    "Takasbank",
    "Misyon Yatırım Bankası",
    "Nurol Yatırım Bankası",
    "Pasha Yatırım Bankası",
    "Q Yatırım Bankası",
    "Standard Chartered Yatırım Bankası",
    "Tera Yatırım Bankası",
    "Türk Eximbank",
    "Türkiye Kalkınma ve Yatırım Bankası",
    "Türkiye Sınai Kalkınma Bankası",
    "Adil Katılım Bankası",
    "Albaraka Türk Katılım Bankası",
    "Dünya Katılım Bankası",
    "Hayat Finans Katılım Bankası",
    "Kuveyt Türk Katılım Bankası",
    "T.O.M. Katılım Bankası",
    "Türkiye Emlak Katılım Bankası",
    "Türkiye Finans Katılım Bankası",
    "Vakıf Katılım Bankası",
    "Ziraat Katılım Bankası",
    "Birleşik Fon Bankası"
]

def bank_caps(name):
    return (name or "").strip().replace("i", "İ").replace("ı", "I").upper()

BANK_CHOICES = sorted({bank_caps(name) for name in BANK_NAMES})

class InstrumentForm(forms.ModelForm):
    class Meta:
        model = NegotiableInstrument
        fields = ["kind", "direction", "customer", "supplier", "issuer_name", "given_to", "bank", "branch", "document_number", "amount", "currency", "issue_date", "transaction_date", "given_date", "paid_date", "due_date", "status", "note"]
        labels = {
            "kind": "Belge Türü", "direction": "Alınan / Verilen", "customer": "Müşteri",
            "supplier": "Tedarikçi", "paid_date": "Ödendiği Tarih", "issuer_name": "Çek Sahibi / Senet Borçlusu",
            "given_to": "Kime Verildi", "bank": "Banka", "branch": "Şube",
            "document_number": "Çek / Senet Numarası", "amount": "Tutar",
            "currency": "Para Birimi", "issue_date": "Düzenleme Tarihi", "transaction_date": "İşlem Tarihi", "given_date": "Verilen Tarih",
            "due_date": "Vade Tarihi", "status": "Durum", "note": "Açıklama",
        }
        widgets = {"given_to":forms.HiddenInput(), "issue_date":forms.DateInput(attrs={"type":"date"}), "transaction_date":forms.DateInput(attrs={"type":"date"}), "given_date":forms.DateInput(attrs={"type":"date"}), "paid_date":forms.DateInput(attrs={"type":"date"}), "due_date":forms.DateInput(attrs={"type":"date"}), "note":forms.Textarea(attrs={"rows":3})}

    def clean_bank(self):
        submitted = bank_caps(self.cleaned_data.get("bank"))
        previous = bank_caps(self.instance.bank) if self.instance.pk else ""
        if submitted and submitted not in BANK_CHOICES and submitted != previous:
            raise forms.ValidationError("Bankayı listeden seçmelisiniz.")
        return submitted

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("kind") in ("CK_OWN", "NT_OWN"):
            cleaned["direction"] = "OUT"
            cleaned["customer"] = None
        elif cleaned.get("kind") in ("CK_CUST","CK_END","NT_CUST","NT_END"):
            cleaned["direction"] = "IN"
        try:
            if not self.instance.pk and cleaned.get("direction")=="IN":
                validate_new_customer(cleaned)
            elif self.instance.credited_to_customer:
                if any(f in self.changed_data for f in ("customer","direction","kind","amount","currency","transaction_date","document_number")):
                    raise ValueError("Müşteri carisine işlenmiş evrakın ana bilgileri değiştirilemez.")
            if self.instance.pk and not self.instance.credited_to_customer and "customer" in self.changed_data and cleaned.get("direction") == "IN":
                from .customer_currency import card_currency
                card_currency(cleaned.get("customer"), cleaned.get("currency"))
            validate_supplier(cleaned, self.instance if self.instance.pk else None)
            if self.instance.supplier_id and self.instance.status in ("ENDORSED","PAID") and any(f in self.changed_data for f in ("supplier","direction","kind","amount","currency","given_date","document_number")):
                raise ValueError("Tedarikçi carisine işlenmiş evrakın ana bilgileri değiştirilemez.")
        except ValueError as exc:
            self.add_error(None,str(exc))
        # No free-text recipient can create a new supplier endorsement.
        # Only a recipient already stored on this historical record may be retained.
        if not cleaned.get("supplier"):
            cleaned["given_to"] = self.instance.given_to if self.instance.pk and not self.instance.supplier_id else ""
        if cleaned.get("status") == "ENDORSED":
            if not cleaned.get("supplier") and (
                not self.instance.pk or self.instance.supplier_id
                or not (self.instance.given_to or "").strip()
            ):
                self.add_error("supplier", "Ciro edildiğinde tedarikçiyi listeden seçin.")
            if not cleaned.get("given_date"):
                self.add_error("given_date", "Ciro edildiğinde verilen tarih zorunludur.")
        if cleaned.get("status")=="PAID" and cleaned.get("direction")=="OUT":
            paid=cleaned.get("paid_date")
            if paid and paid>timezone.localdate():
                self.add_error("paid_date","Ödeme tarihi gelecekte olamaz.")
            elif not paid and "paid_date" not in self.errors:
                cleaned["paid_date"]= self.instance.paid_date if self.instance.pk and self.instance.status=="PAID" else timezone.localdate()
                if cleaned.get("supplier") and not cleaned["paid_date"]:
                    self.add_error("paid_date","Eski ödeme için gerçekleşen ödeme tarihini girin.")
        else:
            cleaned["paid_date"] = self.instance.paid_date if self.instance.pk and self.instance.status in ("CANCELLED", "RETURNED", "BOUNCED") else None
        return cleaned

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["customer"].queryset = Musteri.objects.all().order_by("ad")
        self.fields["customer"].required = False
        self.fields["customer"].empty_label = "Cari seçilmedi"
        self.fields["supplier"].queryset = Supplier.objects.filter(Q(aktif=True)|Q(pk=self.instance.supplier_id)).order_by("ad")
        self.fields["supplier"].empty_label = "Tedarikçi seçilmedi"
        self.fields["supplier"].widget.attrs["data-supplier-select"] = ""



_SEARCH_FOLD = str.maketrans("ÇçĞğİıÖöŞşÜü", "ccggiioossuu")


def _search_instruments(records, term):
    words = term.translate(_SEARCH_FOLD).lower().split()
    if not words:
        return records
    fields = ("issuer_name", "given_to", "document_number", "customer__ad", "supplier__ad", "bank")
    # Fold Turkish letters consistently across database collations.
    aliases = {}
    for i, field in enumerate(fields):
        expression = F(field)
        for original, replacement in _SEARCH_FOLD.items():
            expression = Replace(expression, Value(chr(original)), Value(chr(replacement)))
        aliases[f"instrument_search_{i}"] = Lower(expression)
    records = records.alias(**aliases)
    for word in words:
        match = Q()
        for alias in aliases:
            match |= Q(**{f"{alias}__contains": word})
        if word.isascii() and word.isdecimal() and len(word) <= 18:
            match |= Q(pk=int(word))
        records = records.filter(match)
    return records


@login_required
def instrument_list(request):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    records = NegotiableInstrument.objects.select_related("customer", "customer__bizimhesap_mapping", "supplier").prefetch_related("attachments")
    directions = [v for v in request.GET.getlist("direction") if v in ("IN", "OUT")]
    kinds = [v for v in request.GET.getlist("kind") if v in dict(NegotiableInstrument.KIND)]
    statuses = [v for v in request.GET.getlist("status") if v in dict(NegotiableInstrument.STATUS)]
    banks = [v for v in request.GET.getlist("bank") if v in BANK_CHOICES]
    customers = [v for v in request.GET.getlist("customer") if v.isdigit()]
    supplier_ids = [int(v) for v in request.GET.getlist("supplier") if v.isascii() and v.isdecimal() and len(v) <= 18]
    currencies = [v for v in request.GET.getlist("currency") if v in ("TRY", "USD", "EUR", "GBP")]
    if directions: records = records.filter(direction__in=directions)
    if kinds: records = records.filter(kind__in=kinds)
    if statuses: records = records.filter(status__in=statuses)
    if banks: records = records.filter(bank__in=banks)
    if customers: records = records.filter(customer_id__in=customers)
    if supplier_ids: records = records.filter(supplier_id__in=supplier_ids)
    if currencies: records = records.filter(currency__in=currencies)
    for field, param in (("transaction_date", "received"), ("due_date", "due"), ("given_date", "given")):
        for suffix, lookup in (("from", "gte"), ("to", "lte")):
            value = request.GET.get(param + "_" + suffix, "")
            if value:
                from datetime import date
                try:
                    date.fromisoformat(value)
                except ValueError:
                    continue
                records = records.filter(**{field + "__" + lookup: value})
    records = annotate_bookkeeping(records)
    pending = request.GET.get("bh_pending") == "1"
    if pending:
        records = records.filter(pending_bookkeeping())
    toggle_query = request.GET.copy()
    if pending:
        toggle_query.pop("bh_pending", None)
    else:
        toggle_query["bh_pending"] = "1"
    term = request.GET.get("q", "")[:120].strip()
    records = _search_instruments(records, term)
    graph = request.GET.get("graph_view") == "1"
    list_query = request.GET.copy()
    list_query.pop("graph_view", None)
    graph_query = list_query.copy()
    graph_query["graph_view"] = "1"
    graph_rows, graph_total = [], 0
    if graph:
        from django.db.models import Count

        grouped = list(records.order_by().values("status").annotate(count=Count("pk")))
        counts = {row["status"]: row["count"] for row in grouped}
        graph_total = sum(counts.values())
        labels = dict(NegotiableInstrument.STATUS)
        for status in [*labels, *(key for key in counts if key not in labels)]:
            count = counts.get(status, 0)
            if count:
                status_query = list_query.copy()
                status_query.setlist("status", [status])
                graph_rows.append({
                    "label": labels.get(status, status), "count": count,
                    "percent": round(100 * count / graph_total, 1),
                    "query": status_query.urlencode(),
                })
    return render(request, "core/instrument_list.html", {
        "records": [] if graph else records.order_by("pk")[:300],
        "graph_view": graph, "graph_rows": graph_rows, "graph_total": graph_total,
        "list_query": list_query.urlencode(), "graph_query": graph_query.urlencode(),
        "search_form_values": [(key, value) for key, values in request.GET.lists()
                               if key != "q" for value in values],
        "search_term": term,
        "has_filters": bool(list_query),
        "bh_pending": pending, "bh_toggle_query": toggle_query.urlencode(),
        "kinds": NegotiableInstrument.KIND_OPTIONS, "statuses": NegotiableInstrument.STATUS,
        "customers": Musteri.objects.all().order_by("ad"), "suppliers": Supplier.objects.filter(aktif=True).order_by("ad"),
        "filter_suppliers": Supplier.objects.filter(Q(aktif=True)|Q(cari_instruments__isnull=False)).distinct().order_by("ad"),
        "selected_supplier_ids": supplier_ids,
        "currencies": NegotiableInstrument._meta.get_field("currency").choices,
        "drive_connected": drive_is_connected(), "banks": BANK_CHOICES,
        "filter_count": len(directions)+len(kinds)+len(statuses)+len(banks)+len(customers)+len(supplier_ids)+len(currencies)+sum(bool(request.GET.get(k)) for k in ("received_from","received_to","due_from","due_to","given_from","given_to")),
    })



def _return_to_instrument_list(request, pk=None):
    """Keep list filters and let the browser return to the saved row."""
    allowed = {
        "q", "direction", "kind", "status", "bank", "customer", "supplier", "currency",
        "received_from", "received_to", "due_from", "due_to", "given_from", "given_to", "bh_pending",
    }
    try:
        filters = parse_qsl(request.POST.get("filters", "")[:2000], max_num_fields=100)
    except ValueError:
        filters = []
    query = urlencode([(key, value) for key, value in filters if key in allowed])
    fragment = f"#instrument-row-{int(pk)}" if pk is not None else ""
    return HttpResponseRedirect(reverse("instrument_list") + ("?" + query if query else "") + fragment)


@login_required
@require_POST
def instrument_inline_add(request):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    data = request.POST.copy()
    # The inline table uses the same validated model fields as the detail form.
    if data.get("kind") in ("CK_OWN", "NT_OWN"):
        data["direction"] = "OUT"
    elif data.get("kind") in ("CK_CUST", "CK_END", "NT_CUST", "NT_END"):
        data["direction"] = "IN"
    elif data.get("direction") not in ("IN", "OUT"):
        data["direction"] = "IN"
    if not data.get("status"):
        data["status"] = "PORTFOLIO" if data.get("direction") == "IN" else "ISSUED"
    if data["status"] != "ENDORSED":
        for field in ("given_date", "given_to", "supplier"):
            data.pop(field, None)
    elif not data.get("supplier"):
        data["given_to"] = ""
    customer_id = data.get("customer", "")
    customer = Musteri.objects.filter(pk=customer_id, aktif=True).first() if customer_id.isdigit() else None
    own = data.get("kind") in ("CK_OWN", "NT_OWN")
    if own:
        data["customer"] = ""
        data["issuer_name"] = "Kendi Çekimiz" if data.get("kind") == "CK_OWN" else "Kendi Senedimiz"
    elif customer:
        data["issuer_name"] = customer.ad
    form = InstrumentForm(data)
    if not own and not customer:
        form.add_error("customer", "Müşteri seçilmelidir.")
    if not form.is_valid():
        messages.error(request, "Satır kaydedilemedi: " + "; ".join(
            f"{field}: {', '.join(str(e) for e in errors)}"
            for field, errors in form.errors.items()
        ), extra_tags="instrument_notice")
        return _return_to_instrument_list(request)
    try:
        with transaction.atomic():
            record = form.save(commit=False)
            record.created_by = request.user
            if record.customer_id:
                record.received_from = record.customer.ad
                record.issuer_name = record.customer.ad
            before_create(record)
            link_supplier(record)
            record.save()
            InstrumentMovement.objects.create(
                instrument=record, actor=request.user, action="CREATED",
                description="Çek/senet liste üzerinden kaydedildi."
            )
    except ValueError as exc:
        messages.error(request,str(exc),extra_tags="instrument_notice")
        return _return_to_instrument_list(request)
    messages.success(request, "Yeni çek/senet satırı kaydedildi.", extra_tags="instrument_notice")
    return _return_to_instrument_list(request, record.pk)


@login_required
@require_POST
def instrument_inline_status_update(request, pk):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    data = request.POST.copy()
    with transaction.atomic():
        record = get_object_or_404(NegotiableInstrument.objects.select_for_update(), pk=pk)
        prior_record = copy(record)
        hint = correction_hint(prior_record, data.get("status"))
        if hint:
            return redirect(correction_url(record, hint))
        # Disabled endorsement-only fields must not erase historical values.
        if data.get("status") != "ENDORSED":
            data["given_date"] = record.given_date.isoformat() if record.given_date else ""
            data["given_to"] = record.given_to or ""
            data["supplier"] = record.supplier_id or ""
        if "supplier" not in data:
            data["supplier"] = record.supplier_id or ""
        if not data.get("supplier"):
            data["given_to"] = record.given_to if not record.supplier_id else ""
        before = snapshot(record)
        own = data.get("kind") in ("CK_OWN", "NT_OWN")
        customer_id = data.get("customer")
        customer = Musteri.objects.filter(pk=customer_id).first() if customer_id and customer_id.isdigit() else None
        if not own and not customer:
            messages.error(request, "Müşteri listeden seçilmelidir; kayıtlı olmayan müşteri kaydedilemez.", extra_tags="instrument_notice")
            return _return_to_instrument_list(request, pk)
        if not own and not customer.aktif and record.customer_id != customer.pk:
            messages.error(request, "Pasif müşteri yeni kayıt olarak seçilemez.", extra_tags="instrument_notice")
            return _return_to_instrument_list(request, pk)
        if own:
            data["customer"] = ""
            data["issuer_name"] = record.issuer_name if record.kind in ("CK_OWN", "NT_OWN") else ("Kendi Çekimiz" if data.get("kind") == "CK_OWN" else "Kendi Senedimiz")
            data["received_from"] = ""
        else:
            data["issuer_name"] = customer.ad
            data["received_from"] = customer.ad
        # Direction is not editable in the inline list: preserve the existing value.
        data["direction"] = "OUT" if own else ("IN" if data.get("kind") in ("CK_CUST", "CK_END", "NT_CUST", "NT_END") else record.direction)
        # Keep detail-only fields unchanged when saving a table row.
        for key in ("bank", "branch", "document_number", "issue_date", "paid_date", "note"):
            if key not in data:
                val = getattr(record, key)
                data[key] = val.isoformat() if hasattr(val, "isoformat") else (val or "")
        form = InstrumentForm(data, instance=record)
        if not form.is_valid():
            messages.error(request, "Satır kaydedilemedi: " + "; ".join(
                f"{field}: {', '.join(str(e) for e in errors)}"
                for field, errors in form.errors.items()
            ), extra_tags="instrument_notice")
            return _return_to_instrument_list(request, pk)
        updated = form.save(commit=False)
        changed = list(form.changed_data)
        updated.received_from = "" if own else customer.ad
        if changed or record.received_from != updated.received_from:
            try:
                guard_ordinary_edit(prior_record, updated)
                link_supplier(updated)
            except ValueError as exc:
                messages.error(request,str(exc),extra_tags="instrument_notice")
                return _return_to_instrument_list(request,pk)
            updated.save()
            log_new_supplier_credit(prior_record, updated, request.user)
            recheck_edited_movements(updated, before, request.user)
            InstrumentMovement.objects.create(
                instrument=updated, actor=request.user, action="UPDATED",
                description="Liste üzerinden güncellendi: " + ", ".join(changed or ["müşteri"])
            )
    messages.success(request, "Çek/senet satırı kaydedildi.", extra_tags="instrument_notice")
    return _return_to_instrument_list(request, pk)


@login_required
def instrument_edit(request, pk=None):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    if request.method == "POST":
        with transaction.atomic():
            instrument = get_object_or_404(NegotiableInstrument.objects.select_for_update(), pk=pk) if pk else None
            before = snapshot(instrument)
            prior_record = copy(instrument) if instrument is not None else None
            data = request.POST.copy()
            if prior_record:
                hint = correction_hint(prior_record, data.get("status"))
                if hint:
                    return redirect(correction_url(instrument, hint))
            # Endorsement-only fields are disabled outside Ciro edildi. Preserve
            # historical fields on edits rather than silently wiping them.
            if data.get("status") != "ENDORSED":
                data["supplier"] = instrument.supplier_id or "" if instrument else ""
                data["given_to"] = instrument.given_to or "" if instrument else ""
                data["given_date"] = instrument.given_date.isoformat() if instrument and instrument.given_date else ""
            elif instrument and "supplier" not in data:
                data["supplier"] = instrument.supplier_id or ""
            if not data.get("supplier"):
                data["given_to"] = instrument.given_to if instrument and not instrument.supplier_id else ""
            if instrument and "paid_date" not in data:
                data["paid_date"]=instrument.paid_date.isoformat() if instrument.paid_date else ""
            form = InstrumentForm(data, instance=instrument)
            if form.is_valid():
                record = form.save(commit=False)
                if not record.pk:
                    record.created_by = request.user
                was_new = not bool(record.pk)
                if record.direction == "IN" and not record.customer_id:
                    form.add_error("customer", "Alınan çek/senet için müşteri seçilmelidir.")
                else:
                    record.received_from = record.customer.ad if record.customer_id else ""
                    try:
                        if was_new:
                            before_create(record)
                        else:
                            guard_ordinary_edit(prior_record, record)
                        link_supplier(record)
                    except ValueError as exc:
                        form.add_error(None,str(exc))
                    else:
                        record.save()
                        if not was_new:
                            log_new_supplier_credit(prior_record, record, request.user)
                            recheck_edited_movements(record, before, request.user)
                        InstrumentMovement.objects.create(instrument=record, actor=request.user, action="CREATED" if was_new else "UPDATED", description="Çek/senet kaydı oluşturuldu." if was_new else "Çek/senet bilgileri güncellendi.")
                        messages.success(request, "Çek/senet kaydedildi.", extra_tags="instrument_notice")
                        return redirect("instrument_detail", pk=record.pk)
    else:
        instrument = get_object_or_404(NegotiableInstrument, pk=pk) if pk else None
        target=request.GET.get("musteri","")
        customer=Musteri.objects.filter(pk=target,aktif=True).first() if not instrument and target.isdecimal() and len(target)<=18 else None
        initial={"customer":customer.pk,"direction":"IN","currency":customer.currency,"issuer_name":customer.ad,"transaction_date":timezone.localdate()} if customer else {}
        form = InstrumentForm(instance=instrument,initial=initial)
    return render(request, "core/instrument_form.html", {
        "form": form, "instrument": instrument,
        "customer_currencies": dict(Musteri.objects.values_list("pk", "currency")),
        "currency_locked": bool(instrument and (
            instrument.credited_to_customer or (instrument.supplier_id and instrument.status in ("ENDORSED", "PAID"))
        )),
    })


@login_required
def instrument_detail(request, pk):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    record = get_object_or_404(annotate_bookkeeping(NegotiableInstrument.objects.select_related("customer")), pk=pk)
    mapping = BizimHesapCustomerMapping.objects.filter(customer=record.customer).first() if record.customer_id else None
    return render(request, "core/instrument_detail.html", {"record":record,"mapping":mapping})


@login_required
@require_POST
def instrument_bookkeeping_mark(request, pk):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    direction = request.POST.get("direction")
    intent = request.POST.get("intent")
    if direction not in BOOKKEEPING_LABELS or intent not in {"mark", "undo"}:
        return HttpResponseBadRequest("Geçersiz işaretleme.")
    with transaction.atomic():
        record = get_object_or_404(NegotiableInstrument.objects.select_for_update(), pk=pk)
        if not applicable(record, direction):
            return HttpResponseBadRequest("Bu çek/senet için bu hareket henüz yok.")
        was_marked = latest_action(record, direction) == mark_action(direction)
        marked = intent == "mark"
        if marked != was_marked:
            log_mark(record, direction, request.user, marked=marked)
            messages.success(request, "BizimHesap işareti kaydedildi." if marked else "BizimHesap işareti geri alındı.", extra_tags="instrument_notice")
    if request.POST.get("return_to") == "list":
        return _return_to_instrument_list(request, pk)
    return redirect("instrument_detail", pk=pk)


@login_required
@require_POST
def instrument_endorser_add(request, pk):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    record = get_object_or_404(NegotiableInstrument, pk=pk)
    name = request.POST.get("name", "").strip()
    if not name or len(name)>250:
        messages.error(request, "Geçerli ciranta adı girin.", extra_tags="instrument_notice")
    else:
        with transaction.atomic():
            from django.db.models import Max
            seq = (InstrumentEndorser.objects.filter(instrument=record).aggregate(n=Max("sequence"))["n"] or 0)+1
            InstrumentEndorser.objects.create(instrument=record, sequence=seq, name=name, note=request.POST.get("note","")[:300])
            InstrumentMovement.objects.create(instrument=record,actor=request.user,action="ENDORSEMENT_ADDED",description=f"{seq}. ciranta: {name}")
        messages.success(request, "Ciranta kaydedildi.", extra_tags="instrument_notice")
    return redirect("instrument_detail", pk=pk)


@login_required
@require_POST
def instrument_mapping_save(request, pk):
    if not _manager(request.user):
        return HttpResponseForbidden("Muhasebe yetkiniz yok.")
    record = get_object_or_404(NegotiableInstrument, pk=pk)
    if not record.customer_id:
        messages.error(request, "Önce cari hesabına işlenecek müşteriyi seçin.", extra_tags="instrument_notice")
        return redirect("instrument_detail", pk=pk)
    code = request.POST.get("external_customer_id", "").strip()
    if not code or len(code)>100 or any(ord(ch)<32 for ch in code):
        messages.error(request, "Geçerli BizimHesap cari kodu girin.", extra_tags="instrument_notice")
        return redirect("instrument_detail", pk=pk)
    try:
        with transaction.atomic():
            BizimHesapCustomerMapping.objects.update_or_create(customer_id=record.customer_id,defaults={"external_customer_id":code,"confirmed_by":request.user})
    except IntegrityError:
        messages.error(request, "Cari eşleştirmesi çakıştı.", extra_tags="instrument_notice")
    else:
        messages.success(request, "Ortak cari eşleştirmesi kaydedildi. Faturalar da aynı kaydı kullanacak.", extra_tags="instrument_notice")
    return redirect("instrument_detail", pk=pk)
