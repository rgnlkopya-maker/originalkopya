from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
import re
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app_settings.access import has_access, has_feature_access
from core.models import UrunKod

from .models import ExchangeRate, ManualListPrice, PriceListSettings


CURRENCIES = (("try_amount", "TL"), ("usd_amount", "USD"), ("eur_amount", "EUR"))


def _can_read(user):
    return has_access(user, "can_view_costs") and has_feature_access(user, "products.price_list")


def _display(value):
    return "" if value is None else f"{value:.2f}".replace(".", ",")


def _saved_rates():
    current = PriceListSettings.objects.filter(pk=1).first()
    fallback = None
    if not current or current.usd_try <= 1 or current.eur_try <= 1:
        fallback = ExchangeRate.objects.order_by("-rate_date", "-fetched_at").first()
    rates = {}
    for field in ("usd", "eur"):
        rate = getattr(current, field + "_try", 0)
        if rate <= 1:
            rate = getattr(fallback, field + "_try", 0)
        rates[field] = rate if rate > 1 else None
    return rates


def _convert(amount, rate):
    if amount is None or rate is None:
        return None
    return (amount / rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _amounts(product, rates):
    price = getattr(product, "manual_list_price", None)
    tl = getattr(price, "try_amount", None)
    return {
        "try_amount": tl,
        **{f"{code}_amount": _convert(tl, rate) if tl is not None else getattr(price, f"{code}_amount", None)
           for code, rate in rates.items()},
    }


def _products(query):
    products = UrunKod.objects.filter(aktif=True)
    if query:
        products = products.filter(kod__icontains=query)
    return products.select_related("manual_list_price").order_by("kod")


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def manual_price_list(request):
    if not _can_read(request.user):
        return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    can_edit = has_feature_access(request.user, "products.price_list_manage")
    query = request.GET.get("q", "").strip()[:100]
    rates = _saved_rates()
    error = None
    product_id = None

    if request.method == "POST":
        if not can_edit:
            return HttpResponseForbidden("Fiyat düzenleme yetkiniz yok.")
        raw_id = request.POST.get("product_id", "")
        if not re.fullmatch(r"[0-9]{1,18}", raw_id):
            return HttpResponseForbidden("Geçersiz ürün.")
        product_id = get_object_or_404(UrunKod.objects.filter(aktif=True), pk=int(raw_id)).pk
        raw = request.POST.get("try_amount")
        if raw is None or (raw.strip() and not re.fullmatch(r"[0-9]{1,10}(?:[,.][0-9]{1,2})?", raw.strip())):
            error = "TL için örneğin 1250,50 yazın. Binlik ayırıcı kullanmayın."
        else:
            tl = Decimal(raw.strip().replace(",", ".")) if raw.strip() else None
            price = ManualListPrice.objects.filter(product_id=product_id).first()
            # Keep older foreign-currency-only entries unless replaced by a TL price.
            if tl is not None or not price or price.try_amount is not None:
                ManualListPrice.objects.update_or_create(product_id=product_id, defaults={
                    "try_amount": tl,
                    **{f"{code}_amount": _convert(tl, rate) for code, rate in rates.items()},
                })
            messages.success(request, "Fiyat kaydedildi.")
            target = reverse("manual_price_list") + ("?" + urlencode({"q": query}) if query else "")
            return redirect(f"{target}#fiyat-{product_id}")
        if query and not _products(query).filter(pk=product_id).exists():
            query = ""

    rows = []
    for product in _products(query):
        values = {field: _display(value) for field, value in _amounts(product, rates).items()}
        if error and product.pk == product_id:
            values = {"try_amount": (raw or "").strip()[:32], "usd_amount": "", "eur_amount": ""}
        rows.append({
            "product": product,
            "fields": [(field, label, values[field]) for field, label in CURRENCIES],
            "error": error if product.pk == product_id else None,
        })
    return render(request, "product_cards/manual_price_list.html", {
        "rows": rows, "query": query, "can_edit": can_edit, "manual_tab": True, "rates": rates,
        "can_export": has_feature_access(request.user, "critical.export_prices"),
    }, status=400 if error else 200)


@login_required
@never_cache
@require_safe
def export_manual_price_list_excel(request):
    if not (_can_read(request.user) and has_feature_access(request.user, "critical.export_prices")):
        return HttpResponseForbidden("Bu işlem için yetkiniz yok.")
    query = request.GET.get("q", "").strip()[:100]
    rates = _saved_rates()
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Manuel Fiyat Listesi"
    sheet.append(["Ürün Kodu", "TL", "USD", "EUR"])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4A63FF")
        cell.alignment = Alignment(horizontal="center")
    for product in _products(query):
        amounts = _amounts(product, rates)
        sheet.append([product.kod, *(amounts[field] for field, _ in CURRENCIES)])
        sheet.cell(sheet.max_row, 1).data_type = "s"
    for column, width in {"A": 22, "B": 16, "C": 14, "D": 14}.items():
        sheet.column_dimensions[column].width = width
    if sheet.max_row > 1:
        for cells in sheet.iter_rows(min_row=2, min_col=2, max_col=4):
            for cell in cells:
                cell.number_format = "#,##0.00"
    sheet.freeze_panes = "A2"
    output = BytesIO()
    workbook.save(output)
    response = HttpResponse(output.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response["Content-Disposition"] = 'attachment; filename="manuel-fiyat-listesi.xlsx"'
    return response
