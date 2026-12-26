from datetime import date
from decimal import Decimal
from urllib.parse import urlencode

from django.contrib.auth.decorators import login_required
from django.db.models import Case, DecimalField, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app_settings.access import has_access, has_full_access
from .models import Order, OrderEvent


SHIPPED = ("gonderildi", "tekrar_gonderildi", "tekrar_sevk")
RETURNED = ("iade_geldi", "tadilata_geldi")


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _summary(orders, requested_currency=None):
    last_dispatch = (
        OrderEvent.objects.filter(
            order_id=OuterRef("pk"), stage="sevkiyat_durum", value__in=SHIPPED + RETURNED
        ).order_by("-timestamp", "-pk").values("value")[:1]
    )
    amount_type = DecimalField(max_digits=24, decimal_places=2)
    rows = (
        orders.order_by()
        .annotate(
            dispatch=Coalesce(Subquery(last_dispatch), F("sevkiyat_durum")),
            report_quantity=Case(When(adet__gt=0, then=F("adet")), default=Value(1), output_field=Order._meta.get_field("adet")),
        )
        .annotate(bucket=Case(When(dispatch__in=SHIPPED, then=Value("sent")), default=Value("pending")))
        .values("bucket", "para_birimi")
        .annotate(
            units=Sum("report_quantity"),
            revenue=Sum(F("satis_fiyati") * F("report_quantity"), output_field=amount_type),
            unpriced=Sum("report_quantity", filter=Q(satis_fiyati__isnull=True) | Q(satis_fiyati=0)),
        )
        .order_by("bucket", "para_birimi")
    )
    sent = {"key": "sent", "label": "Sevk Edilen", "units": 0, "amounts": []}
    pending = {"key": "pending", "label": "Henüz Sevk Edilmemiş", "units": 0, "amounts": []}
    total_amounts = {}
    currency_units = {"sent": {}, "pending": {}}
    unpriced = 0
    for row in rows:
        group = sent if row["bucket"] == "sent" else pending
        group["units"] += row["units"]
        currency = row["para_birimi"]
        currency_units[group["key"]][currency] = row["units"]
        if row["revenue"] is not None:
            revenue = row["revenue"]
            group["amounts"].append((currency, revenue))
            total_amounts[currency] = total_amounts.get(currency, Decimal(0)) + revenue
        unpriced += row["unpriced"] or 0
    total = sent["units"] + pending["units"]
    for group in (sent, pending):
        share = Decimal(group["units"]) * 100 / total if total else Decimal(0)
        group["share"] = share
        group["show_inside"] = share >= 33
        group["is_full"] = share == 100
    available = sorted(
        (currency for currency in set(currency_units["sent"]) | set(currency_units["pending"]) if currency),
        key=lambda currency: (currency != "TRY", currency),
    )
    chart_currency = requested_currency if requested_currency in available else (available[0] if available else None)
    chart_groups = []
    chart_values = []
    for group in (sent, pending):
        amounts = dict(group["amounts"])
        value = amounts.get(chart_currency, Decimal(0))
        chart_values.append(value)
        chart_groups.append({
            "key": group["key"],
            "label": group["label"],
            "units": currency_units[group["key"]].get(chart_currency, 0),
            "amounts": [(chart_currency, value)] if chart_currency in amounts else [],
        })
    chart_total = sum(chart_values, Decimal(0))
    chart_has_negative = any(value < 0 for value in chart_values)
    chart_has_data = bool(chart_currency and chart_total > 0 and not chart_has_negative)
    for group, value in zip(chart_groups, chart_values):
        share = value * 100 / chart_total if chart_has_data else Decimal(0)
        group["share"] = share
        group["is_full"] = share == 100
        group["is_empty_slice"] = value == 0
    chart_sent, chart_pending = chart_groups
    return {
        "chart_sent": chart_sent,
        "chart_pending": chart_pending,
        "chart_groups": chart_groups,
        "chart_currency": chart_currency,
        "chart_currencies": available,
        "chart_has_data": chart_has_data,
        "chart_has_negative": chart_has_negative,
        "groups": (sent, pending),
        "total": total,
        "total_amounts": sorted(total_amounts.items(), key=lambda item: (item[0] != "TRY", item[0] or "")),
        "unpriced": unpriced,
        "sent_extent": format(chart_sent["share"], ".8f"),
        "start_angle": format(90 - chart_sent["share"] * Decimal("1.8"), ".8f"),
    }


def shipment_overview_context(request):
    start = _date(request.GET.get("start"))
    end = _date(request.GET.get("end"))
    error = ""
    if (request.GET.get("start") and not start) or (request.GET.get("end") and not end):
        error = "Geçerli bir tarih aralığı seçin."
    elif start and end and start > end:
        error = "Başlangıç tarihi bitiş tarihinden sonra olamaz."

    orders = Order.objects.filter(is_active=True).exclude(siparis_tipi="MALZEME")
    if error:
        orders = orders.none()
    else:
        if start:
            orders = orders.filter(siparis_tarihi__gte=start)
        if end:
            orders = orders.filter(siparis_tarihi__lte=end)
    return {
        **_summary(orders, request.GET.get("currency")), "start": start, "end": end, "error": error,
    }


@login_required
@never_cache
@require_safe
def shipment_overview(request):
    if not (has_access(request.user, "can_view_reports") and has_access(request.user, "can_view_shipping_finance")):
        return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    # Finance remains protected by its existing management and password gates.
    # Existing report-only users retain their current access, without finance data.
    if has_full_access(request.user):
        filters = urlencode([(key, request.GET[key]) for key in ("start", "end", "currency") if key in request.GET])
        return redirect(reverse("financial_position") + (("?" + filters) if filters else "") + "#ciro-ozeti")
    return render(request, "reports/shipment_overview.html", shipment_overview_context(request))
