from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, Exists, OuterRef
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from app_settings.access import data_scope_value, has_feature_access, order_scope_allows
from app_settings.templatetags.access_tags import production_panel_sections

from .models import Order, ShippingBox, ShippingBoxItem


def can_use_shipping_boxes(user):
    return (
        has_feature_access(user, "orders.view_detail")
        and production_panel_sections(user)["ship"]
    )


def _boxes(user):
    boxes = ShippingBox.objects.all()
    if data_scope_value(user, "orders") == "active_only":
        boxes = boxes.filter(
            ~Exists(ShippingBoxItem.objects.filter(box=OuterRef("pk"), order__is_active=False))
        )
    return boxes


def _forbidden():
    return HttpResponseForbidden("Koli takibi için sevkiyat yetkiniz yok.")


@login_required
@require_GET
def box_list(request):
    if not can_use_shipping_boxes(request.user):
        return _forbidden()
    base = _boxes(request.user).annotate(order_count=Count("items"))
    show_closed = request.GET.get("durum") == "kapali"
    boxes = base.filter(closed_at__isnull=not show_closed)
    boxes = boxes.order_by("-closed_at", "-pk") if show_closed else boxes.order_by("-pk")
    return render(request, "core/shipping_boxes.html", {"boxes": boxes, "show_closed": show_closed})


@login_required
@require_GET
def box_detail(request, pk):
    if not can_use_shipping_boxes(request.user):
        return _forbidden()
    box = get_object_or_404(_boxes(request.user), pk=pk)
    items = list(box.items.select_related("order__musteri").order_by("pk"))
    if any(not order_scope_allows(request.user, item.order) for item in items):
        return _forbidden()
    return render(request, "core/shipping_boxes.html", {"box": box, "items": items})


@login_required
@require_POST
@transaction.atomic
def box_close(request, pk):
    if not can_use_shipping_boxes(request.user):
        return _forbidden()
    box = get_object_or_404(_boxes(request.user).select_for_update(), pk=pk)
    if box.closed_at is None:
        box.closed_at = timezone.now()
        box.save(update_fields=["closed_at"])
        messages.success(request, f"{box.display_name} kapatıldı.")
    return redirect("shipping_box_detail", pk=pk)


@login_required
@require_POST
@transaction.atomic
def box_remove_item(request, pk, item_pk):
    if not can_use_shipping_boxes(request.user):
        return _forbidden()

    # Match box_pick's Order -> ShippingBox lock order, then recheck membership.
    item = get_object_or_404(ShippingBoxItem, pk=item_pk, box_id=pk)
    order = get_object_or_404(Order.objects.select_for_update(), pk=item.order_id)
    if not order_scope_allows(request.user, order):
        return _forbidden()
    box = get_object_or_404(_boxes(request.user).select_for_update(), pk=pk)
    if box.closed_at:
        messages.error(request, "Kapalı kolinin içeriği değiştirilemez.")
    elif not order.is_active or order.production_locked:
        messages.error(request, "Bu sipariş şu anda koliden çıkarılamaz.")
    else:
        removed, _ = ShippingBoxItem.objects.filter(pk=item_pk, box=box, order=order).delete()
        if removed:
            messages.success(request, f"{order.siparis_numarasi} koliden çıkarıldı.")
        else:
            messages.info(request, "Bu sipariş artık bu kolide değil.")
    return redirect("shipping_box_detail", pk=box.pk)


@login_required
@require_http_methods(["GET", "POST"])
@transaction.atomic
def box_pick(request, pk):
    if not can_use_shipping_boxes(request.user):
        return _forbidden()
    orders = Order.objects.select_for_update() if request.method == "POST" else Order.objects.all()
    order = get_object_or_404(orders, pk=pk)
    if not order_scope_allows(request.user, order):
        return _forbidden()

    current = ShippingBoxItem.objects.filter(order=order).select_related("box").first()
    open_boxes = _boxes(request.user).filter(closed_at__isnull=True)
    number = ""
    error = ""
    if request.method == "POST":
        target = request.POST.get("box", "")
        number = request.POST.get("number", "").strip()
        expected = request.POST.get("previous", "")
        if expected != (str(current.box_id) if current else ""):
            error = "Siparişin kolisi değişti. Güncel durumdan tekrar seçin."
        elif not order.is_active or order.production_locked:
            error = "Bu sipariş şu anda koliye eklenemez."
        elif target == "new" and len(number) > 32:
            error = "Koli numarası en fazla 32 karakter olabilir."
        elif target != "new" and (not target.isascii() or not target.isdigit() or len(target) > 18):
            error = "Açık bir koli seçin."
        else:
            target_id = None if target == "new" else int(target)
            ids = {v for v in (current.box_id if current else None, target_id) if v is not None}
            locked = {b.pk: b for b in _boxes(request.user).select_for_update().filter(pk__in=ids).order_by("pk")}
            old = locked.get(current.box_id) if current else None
            chosen = locked.get(target_id)
            if current and (not old or old.closed_at):
                error = "Sipariş kapalı bir kolide. Kolinin içeriği değiştirilemez."
            elif target_id is not None and (not chosen or chosen.closed_at):
                error = "Bu koli artık açık değil. Başka bir koli seçin."
            else:
                if target_id is None:
                    chosen = ShippingBox.objects.create(number=number)
                if current and current.box_id != chosen.pk:
                    current.box = chosen
                    current.save(update_fields=["box", "packed_at"])
                elif not current:
                    ShippingBoxItem.objects.create(box=chosen, order=order)
                messages.success(request, f"Sipariş {chosen.display_name} içinde.")
                return redirect("order_detail", pk=order.pk)

    if (current and current.box.closed_at) or not order.is_active or order.production_locked:
        if request.method == "GET":
            return redirect("order_detail", pk=order.pk)
    boxes = list(open_boxes.prefetch_related("items__order__musteri").order_by("-pk"))
    for box in boxes:
        box.customer_names = ", ".join(sorted({
            item.order.musteri.ad if item.order.musteri else "Müşteri yok"
            for item in box.items.all() if order_scope_allows(request.user, item.order)
        }))
    return render(request, "core/shipping_boxes.html", {
        "packing_order": order, "boxes": boxes, "current": current, "number": number, "error": error,
    }, status=409 if error else 200)
