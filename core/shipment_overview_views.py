from datetime import date
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Case, DecimalField, F, OuterRef, Q, Subquery, Sum, Value, When
from django.db.models.functions import Coalesce
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app_settings.access import has_access
from .models import Order, OrderEvent


SHIPPED = ("gonderildi", "tekrar_gonderildi", "tekrar_sevk")
RETURNED = ("iade_geldi", "tadilata_geldi")


def _date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _summary(orders):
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
    unpriced = 0
    for row in rows:
        group = sent if row["bucket"] == "sent" else pending
        group["units"] += row["units"]
        if row["revenue"] is not None:
            group["amounts"].append((row["para_birimi"], row["revenue"]))
        unpriced += row["unpriced"] or 0
    total = sent["units"] + pending["units"]
    for group in (sent, pending):
        share = Decimal(group["units"]) * 100 / total if total else Decimal(0)
        group["share"] = share
        group["show_inside"] = share >= 33
        group["is_full"] = share == 100
    return {
        "sent": sent,
        "pending": pending,
        "groups": (sent, pending),
        "total": total,
        "unpriced": unpriced,
        "sent_extent": format(sent["share"], ".8f"),
        "start_angle": format(90 - sent["share"] * Decimal("1.8"), ".8f"),
    }


@login_required
@never_cache
@require_safe
def shipment_overview(request):
    if not (has_access(request.user, "can_view_reports") and has_access(request.user, "can_view_shipping_finance")):
        return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")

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
    return render(request, "reports/shipment_overview.html", {
        **_summary(orders), "start": start, "end": end, "error": error,
    })
