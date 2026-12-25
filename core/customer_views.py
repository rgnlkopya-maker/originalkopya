from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from app_settings.access import has_full_access
from .customer_currency import choose_currency
from .party_balances import customer_balances
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET
from app_settings.access import data_scope_value, customer_scope_allows

from .customer_report_views import _can_view
from .customer_models import CustomerDetail
from .models import Musteri


DETAIL_FIELDS = (
    "resmi_unvan", "vergi_dairesi", "vergi_numarasi", "mersis_no", "ticaret_sicil_no", "posta_kodu",
    "yetkili_kisi", "telefon", "telefon_2", "email", "ulke", "adres",
    "teslimat_adresi", "fatura_adresi", "dis_ticaret_firmasi", "notlar",
)


def _find_customer_by_name(name):
    return Musteri.objects.filter(ad__iexact=name).order_by("id").first()


def _save_customer_detail(detail, post):
    for field in DETAIL_FIELDS:
        setattr(detail, field, (post.get(field) or "").strip())
    detail.save()


@login_required
@require_GET
def cari_hub(request):
    if not has_full_access(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    return render(request, "customers/cari_hub.html")


@login_required
@transaction.atomic
def customer_list(request):
    if not _can_view(request.user):
        return HttpResponseForbidden("Müşterileri görme yetkiniz yok.")

    if request.method == "POST":
        ad = (request.POST.get("ad") or "").strip()
        if not ad:
            messages.error(request, "Müşteri / firma adı boş olamaz.")
            return redirect("customer_list")

        customer = Musteri.objects.select_for_update().filter(ad__iexact=ad).order_by("id").first()
        try:
            currency = choose_currency(customer or Musteri(), request.POST.get("currency"))
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("customer_list")
        created = False
        reactivated = False

        if customer:
            if customer.aktif:
                messages.warning(
                    request,
                    f"{customer.ad} zaten kayıtlı. Yeni kayıt oluşturulmadı; mevcut müşteri kartı açıldı.",
                )
                return redirect("customer_detail_report", customer_id=customer.id)
            customer.aktif = True
            customer.ad = ad
            customer.currency = currency
            customer.save(update_fields=["aktif", "ad", "currency"])
            reactivated = True
        else:
            customer = Musteri.objects.create(ad=ad, aktif=True, currency=currency)
            created = True

        detail, _ = CustomerDetail.objects.get_or_create(customer=customer)
        _save_customer_detail(detail, request.POST)

        if reactivated:
            messages.success(request, "Pasif müşteri yeniden aktif edildi ve bilgileri güncellendi.")
        elif created:
            messages.success(request, "Yeni müşteri kaydedildi.")

        return redirect("customer_detail_report", customer_id=customer.id)

    q = (request.GET.get("q") or "").strip()
    status = (request.GET.get("durum") or "aktif").strip()

    customers = Musteri.objects.all().order_by("ad")
    if data_scope_value(request.user, "customers") == "active_only":
        customers = customers.filter(aktif=True)
        status = "aktif"
    if q:
        customers = customers.filter(ad__icontains=q)
    if status == "aktif":
        customers = customers.filter(aktif=True)
    elif status == "pasif":
        customers = customers.filter(aktif=False)

    customers = list(customers)
    show_balances = has_full_access(request.user)
    if show_balances:
        balances = customer_balances([r.pk for r in customers])
        for r in customers:
            r.directory_balances = balances.get(r.pk, [])
    return render(request, "customers/customer_list.html", {
        "show_balances": show_balances,
        "customers": customers,
        "q": q,
        "status": status,
        "active_count": Musteri.objects.filter(aktif=True).count(),
        "passive_count": Musteri.objects.filter(aktif=False).count(),
    })


@login_required
@transaction.atomic
def customer_edit(request, customer_id):
    if not _can_view(request.user):
        return HttpResponseForbidden("Müşteri bilgilerini düzenleme yetkiniz yok.")

    customer = get_object_or_404(Musteri.objects.select_for_update(), pk=customer_id)
    if not customer_scope_allows(request.user, customer):
        return HttpResponseForbidden("Bu müşteriyi görme yetkiniz yok.")
    detail, _ = CustomerDetail.objects.get_or_create(customer=customer)

    if request.method == "POST":
        new_name = (request.POST.get("ad") or "").strip() or customer.ad
        duplicate = Musteri.objects.filter(ad__iexact=new_name).exclude(pk=customer.pk).first()
        if duplicate:
            messages.error(request, "Bu isimde başka bir müşteri zaten kayıtlı.")
            return redirect("customer_edit", customer_id=customer.id)

        if has_full_access(request.user):
            try:
                customer.currency = choose_currency(customer, request.POST.get("currency")) if (request.POST.get("currency") or customer.currency) else ""
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("customer_edit", customer_id=customer.id)
        customer.ad = new_name
        customer.aktif = request.POST.get("aktif") == "on"
        customer.save(update_fields=["ad", "aktif", "currency"])

        _save_customer_detail(detail, request.POST)
        messages.success(request, "Müşteri bilgileri kaydedildi.")
        return redirect("customer_detail_report", customer_id=customer.id)

    return render(request, "customers/customer_edit.html", {
        "customer": customer,
        "detail": detail,
        "can_set_currency": has_full_access(request.user),
    })
