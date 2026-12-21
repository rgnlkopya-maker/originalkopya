from decimal import Decimal
import re
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods

from app_settings.access import has_access, has_feature_access
from core.models import UrunKod

from .models import ManualListPrice


CURRENCIES = (("try_amount", "TL"), ("usd_amount", "USD"), ("eur_amount", "EUR"))


def _display(value):
    return "" if value is None else f"{value:.2f}".replace(".", ",")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def manual_price_list(request):
    if not (has_access(request.user, "can_view_costs") and has_feature_access(request.user, "products.price_list")):
        return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    can_edit = has_feature_access(request.user, "products.price_list_manage")
    query = request.GET.get("q", "").strip()[:100]
    products = UrunKod.objects.filter(aktif=True)
    error = None
    product_id = None

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Fiyat düzenleme yetkiniz yok.")
        raw_id = request.POST.get("product_id", "")
        if not re.fullmatch(r"[0-9]{1,18}", raw_id):
            return HttpResponseForbidden("Geçersiz ürün.")
        product_id = get_object_or_404(products, pk=int(raw_id)).pk
        amounts = {}
        for field, label in CURRENCIES:
            raw = request.POST.get(field)
            if raw is None or (raw.strip() and not re.fullmatch(r"[0-9]{1,10}(?:[,.][0-9]{1,2})?", raw.strip())):
                error = f"{label} için örneğin 1250,50 yazın. Binlik ayırıcı kullanmayın."
                break
            amounts[field] = Decimal(raw.strip().replace(",", ".")) if raw.strip() else None
        if not error:
            ManualListPrice.objects.update_or_create(product_id=product_id, defaults=amounts)
            messages.success(request, "Fiyat kaydedildi.")
            target = reverse("manual_price_list")
            if query:
                target += "?" + urlencode({"q": query})
            return redirect(f"{target}#fiyat-{product_id}")
        if query and not products.filter(pk=product_id, kod__icontains=query).exists():
            query = ""
        attempted = {field: (request.POST.get(field) or "").strip()[:32] for field, _ in CURRENCIES}

    listed = products.filter(kod__icontains=query) if query else products
    rows = []
    for product in listed.select_related("manual_list_price").order_by("kod"):
        price = getattr(product, "manual_list_price", None)
        values = attempted if error and product.pk == product_id else {
            field: _display(getattr(price, field, None)) for field, _ in CURRENCIES
        }
        rows.append({
            "product": product,
            "fields": [(field, label, values[field]) for field, label in CURRENCIES],
            "error": error if product.pk == product_id else None,
        })
    return render(request, "product_cards/manual_price_list.html", {
        "rows": rows, "query": query, "can_edit": can_edit, "manual_tab": True,
    }, status=400 if error else 200)
