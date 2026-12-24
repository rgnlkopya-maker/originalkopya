from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, transaction
from django.core.paginator import Paginator
from django.views.decorators.cache import never_cache
from django.db.models.deletion import ProtectedError
from django.http import HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_http_methods

from app_settings.access import has_full_access
from core.party_balances import supplier_balances

from .card_summary import supplier_card_summary
from .models import Supplier


GROUPS = [
    ("Temel Bilgiler", ("ad", "currency", "resmi_unvan", "vergi_dairesi", "vergi_numarasi", "mersis_no", "ticaret_sicil_no",
                        "posta_kodu", "yetkili_kisi", "telefon", "telefon_2", "email", "ulke", "dis_ticaret_firmasi")),
    ("Adresler", ("adres", "teslimat_adresi", "fatura_adresi")),
    ("Tedarikçi Notları", ("notlar",)),
]


class SupplierForm(forms.ModelForm):
    aktif = forms.TypedChoiceField(label="Durum", choices=(("1", "Aktif"), ("0", "Pasif")),
                                  coerce=lambda value: value == "1", initial="1")

    class Meta:
        model = Supplier
        fields = tuple(name for _, fields in GROUPS for name in fields) + ("aktif",)
        labels = {
            "ad": "Tedarikçi / Firma Adı", "resmi_unvan": "Resmî Fatura Unvanı",
            "vergi_dairesi": "Vergi Dairesi", "vergi_numarasi": "VKN / TCKN",
            "mersis_no": "MERSİS No", "ticaret_sicil_no": "Ticaret Sicil No", "posta_kodu": "Posta Kodu",
            "yetkili_kisi": "Yetkili Kişi", "telefon": "Telefon", "telefon_2": "İkinci Telefon",
            "email": "E-posta", "ulke": "Ülke", "adres": "Adres", "teslimat_adresi": "Teslimat Adresi",
            "fatura_adresi": "Fatura Adresi", "dis_ticaret_firmasi": "Çalıştığı Dış Ticaret Firması",
            "notlar": "Notlar",
        }
        widgets = {name: forms.Textarea(attrs={"rows": 3}) for name in ("adres", "teslimat_adresi", "fatura_adresi", "notlar")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["currency"].required = not self.instance.pk
        if self.instance.pk and self.instance.currency:
            self.fields["currency"].required = True
            if (self.instance.purchases.exists() or self.instance.purchase_invoices.exists()):
                self.fields["currency"].disabled = True
                self.fields["currency"].help_text = "Bağlı kayıtlar nedeniyle para birimi sabit."
        for name in ("telefon", "telefon_2"):
            self.fields[name].widget.attrs["inputmode"] = "tel"
        if self.instance.pk:
            self.initial["aktif"] = "1" if self.instance.aktif else "0"
            if self.is_bound:
                self.data = self.data.copy()
                for name, field in self.fields.items():
                    if not field.required and self.add_prefix(name) not in self.data:
                        self.data[self.add_prefix(name)] = getattr(self.instance, name)
        else:
            self.fields.pop("aktif")

    def clean_ad(self):
        name = self.cleaned_data["ad"]
        if Supplier.objects.filter(name_key=name.casefold()).exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Bu isimde bir tedarikçi zaten kayıtlı. Mevcut kartı düzenleyin.")
        return name

    def sections(self):
        for title, fields in GROUPS:
            names = (*fields, "aktif") if title == "Temel Bilgiler" and "aktif" in self.fields else fields
            yield title, [self[name] for name in names]


def _persist_supplier(form):
    try:
        with transaction.atomic():
            return form.save()
    except IntegrityError:
        name_key = form.cleaned_data["ad"].casefold()
        if not Supplier.objects.filter(name_key=name_key).exclude(pk=form.instance.pk).exists():
            raise
        form.add_error("ad", "Bu isimde bir tedarikçi zaten kayıtlı.")
        return None


def _save(form, request):
    supplier = _persist_supplier(form)
    if supplier is None:
        return None
    messages.success(request, "Tedarikçi bilgileri kaydedildi.")
    return redirect("supplier_detail", pk=supplier.pk)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def supplier_list(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçileri görme yetkiniz yok.")
    form = SupplierForm(request.POST if request.method == "POST" else None, auto_id="supplier_add_%s")
    if request.method == "POST" and form.is_valid():
        response = _save(form, request)
        if response:
            return response
    q = (request.GET.get("q") or "").strip()[:250]
    status = request.GET.get("durum", "aktif")
    if status not in ("aktif", "pasif", "tumu"):
        status = "aktif"
    suppliers = Supplier.objects.order_by("ad", "pk")
    if q:
        suppliers = suppliers.filter(name_key__contains=q.casefold())
    if status != "tumu":
        suppliers = suppliers.filter(aktif=status == "aktif")
    page = Paginator(suppliers, 50).get_page(request.GET.get("sayfa"))
    records = list(page)
    balances = supplier_balances([record.pk for record in records])
    for record in records:
        record.directory_balances = balances.get(record.pk, ())
    return render(request, "suppliers/list.html", {
        "page": page, "directory_records": records, "show_balances": True,
        "q": q, "status": status, "form": form,
        "active_count": Supplier.objects.filter(aktif=True).count(),
        "passive_count": Supplier.objects.filter(aktif=False).count(),
    })


@login_required
@require_GET
def supplier_detail(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçileri görme yetkiniz yok.")
    supplier = get_object_or_404(Supplier, pk=pk)
    form = SupplierForm(instance=supplier)
    return render(request, "suppliers/detail.html", {
        "supplier": supplier,
        **supplier_card_summary(supplier, request.GET),
        "can_delete_supplier": not _supplier_has_links(supplier),
        "sections": [(title, [(field.label, getattr(supplier, field.name)) for field in fields if field.name != "aktif"])
                     for title, fields in form.sections()],
    })


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def supplier_edit(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçileri düzenleme yetkiniz yok.")
    supplier = get_object_or_404(Supplier.objects.select_for_update() if request.method == "POST" else Supplier, pk=pk)
    form = SupplierForm(request.POST if request.method == "POST" else None, instance=supplier)
    if request.method == "POST" and form.is_valid():
        response = _save(form, request)
        if response:
            return response
    return render(request, "suppliers/edit.html", {"supplier": supplier, "form": form})



@login_required
@require_http_methods(["GET", "POST"])
def supplier_quick_add(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçi ekleme yetkiniz yok.")
    form = SupplierForm(request.POST if request.method == "POST" else None, auto_id="supplier_quick_%s")
    if request.method == "POST" and form.is_valid():
        supplier = _persist_supplier(form)
        if supplier is not None:
            return JsonResponse({"id": supplier.pk, "name": supplier.ad, "currency": supplier.currency}, status=201)
    return render(request, "suppliers/_quick_add_form.html", {"form": form}, status=422 if request.method == "POST" else 200)



def _supplier_has_links(supplier):
    return any(getattr(supplier, name).exists() for name in (
        "purchases", "purchase_invoices",
    ))


@login_required
@require_http_methods(["GET", "POST"])
def supplier_delete(request, pk):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Tedarikçi silme yetkiniz yok.")
    if request.method == "GET":
        supplier = get_object_or_404(Supplier, pk=pk)
        if _supplier_has_links(supplier):
            messages.error(request, "Bağlı malzeme veya hareketi olan tedarikçi silinemez.")
            return redirect("supplier_detail", pk=pk)
        return render(request, "suppliers/delete_confirm.html", {"supplier": supplier})
    if request.POST.get("confirm") != "1":
        messages.error(request, "Silme işlemi onaylanmadı.")
        return redirect("supplier_detail", pk=pk)
    try:
        with transaction.atomic():
            supplier = get_object_or_404(Supplier.objects.select_for_update(), pk=pk)
            if _supplier_has_links(supplier):
                messages.error(request, "Bağlı malzeme veya hareketi olan tedarikçi silinemez.")
                return redirect("supplier_detail", pk=pk)
            supplier.delete()
    except (ProtectedError, IntegrityError):
        messages.error(request, "Tedarikçi, bağlı kayıtları olduğu için silinmedi.")
        return redirect("supplier_detail", pk=pk)
    messages.success(request, "Tedarikçi silindi.")
    return redirect("supplier_list")
