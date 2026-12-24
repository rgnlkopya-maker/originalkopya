import calendar
from datetime import date, timedelta

from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.db import transaction
from django.http import HttpResponseForbidden
from app_settings.access import has_full_access, has_feature_access
from product_cards.invoice_models import InvoiceLine, BizimHesapInvoiceTransfer, ParasutInvoiceTransfer, StandaloneInvoiceLine
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_POST

from core.models import Order
from app_settings.access import order_scope_allows
from core.services.order_status import latest_status_event, status_label
from .models import PlanningEntry, ShipmentPlan


SECTIONS = [
    ("kesim", "Kesim Planlaması"),
    ("dikim", "Dikim Planlaması"),
    ("susleme", "Süsleme Planlaması"),
]


def _month_value(request):
    today = date.today()
    try:
        year = int(request.GET.get("year", today.year))
        month = int(request.GET.get("month", today.month))
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        year, month = today.year, today.month
    return year, month


@login_required
def planning_page(request):
    year, month = _month_value(request)
    first_weekday, day_count = calendar.monthrange(year, month)
    cells = [None] * first_weekday + list(range(1, day_count + 1))
    while len(cells) % 7:
        cells.append(None)
    weeks = [cells[i:i + 7] for i in range(0, len(cells), 7)]
    entries = PlanningEntry.objects.filter(date__year=year, date__month=month).exclude(section="sevkiyat")
    entry_map = {f"{entry.section}-{entry.date.day}": {"note": entry.note, "text_color": entry.text_color, "background_color": entry.background_color} for entry in entries}
    if month == 1: prev_year, prev_month = year - 1, 12
    else: prev_year, prev_month = year, month - 1
    if month == 12: next_year, next_month = year + 1, 1
    else: next_year, next_month = year, month + 1
    return render(request, "planning/planning.html", {"year": year, "month": month, "month_label": f"{month:02d}/{year}", "weeks": weeks, "sections": SECTIONS, "entry_map": entry_map, "can_edit_calendar": has_feature_access(request.user, "planning.edit_calendar"), "prev_year": prev_year, "prev_month": prev_month, "next_year": next_year, "next_month": next_month})


@login_required
def shipment_planning_page(request):
    today = date.today()
    raw_date = request.GET.get("date")
    try: selected = date.fromisoformat(raw_date) if raw_date else today
    except ValueError: selected = today
    monday = selected - timedelta(days=selected.weekday())
    weekdays = [monday + timedelta(days=i) for i in range(5)]
    friday = weekdays[-1]
    shipment_entries = PlanningEntry.objects.filter(section="sevkiyat", date__range=(monday, friday)).order_by("date", "id")
    shipment_notes = {day.isoformat(): [] for day in weekdays}
    for entry in shipment_entries: shipment_notes.setdefault(entry.date.isoformat(), []).append({"id": entry.id, "note": entry.note})
    plans = ShipmentPlan.objects.filter(planned_date__range=(monday, friday)).select_related("order", "order__musteri")
    shipment_plans = {day.isoformat(): [] for day in weekdays}
    for plan in plans:
        order = plan.order
        shipment_plans.setdefault(plan.planned_date.isoformat(), []).append({"id": plan.id, "order": order, "status": status_label(latest_status_event(order)), "invoiced": plan.invoiced})
    month_names = {1:"Ocak",2:"Şubat",3:"Mart",4:"Nisan",5:"Mayıs",6:"Haziran",7:"Temmuz",8:"Ağustos",9:"Eylül",10:"Ekim",11:"Kasım",12:"Aralık"}
    week_label = f"{monday.day}–{friday.day} {month_names[monday.month]} {monday.year}" if monday.month == friday.month else f"{monday.day} {month_names[monday.month]} – {friday.day} {month_names[friday.month]} {friday.year}"
    return render(request, "planning/shipment_planning.html", {"weekdays": weekdays, "week_label": week_label, "prev_date": (monday-timedelta(days=7)).isoformat(), "next_date": (monday+timedelta(days=7)).isoformat(), "today": today, "shipment_notes": shipment_notes, "shipment_plans": shipment_plans})


@login_required
@require_POST
def toggle_shipment_invoice(request, plan_id):
    plan = get_object_or_404(ShipmentPlan, pk=plan_id)
    if not plan.invoiced and plan.order.invoice_shipment_locked:
        from product_cards.folio_release import release_notice
        return JsonResponse({"ok": False, "message": release_notice(plan.order.invoice_shipment_release_on)}, status=409)
    plan.invoiced = not plan.invoiced
    plan.save(update_fields=["invoiced", "updated_at"])
    return JsonResponse({"ok": True, "invoiced": plan.invoiced})


@login_required
@require_POST
def plan_order_shipment(request, order_id):
    order = get_object_or_404(Order, pk=order_id)
    if not order_scope_allows(request.user, order):
        from django.http import HttpResponseForbidden
        return HttpResponseForbidden("Bu siparişi planlama yetkiniz yok.")
    try: planned_date = date.fromisoformat(request.POST.get("planned_date", ""))
    except ValueError: return redirect("order_detail", pk=order.pk)
    if order.invoice_shipment_release_on and planned_date < order.invoice_shipment_release_on:
        from django.http import HttpResponseBadRequest
        from product_cards.folio_release import release_notice
        return HttpResponseBadRequest(release_notice(order.invoice_shipment_release_on))
    ShipmentPlan.objects.update_or_create(order=order, defaults={"planned_date": planned_date, "created_by": request.user})
    return redirect(f"{reverse('shipment_planning_page')}?date={planned_date.isoformat()}")


@login_required
@require_POST
def remove_shipment_plan(request, plan_id):
    if not has_feature_access(request.user, "planning.edit_calendar"):
        return HttpResponseForbidden("Planlama işlem yetkiniz yok.")
    with transaction.atomic():
        plan = get_object_or_404(ShipmentPlan.objects.select_for_update(), pk=plan_id)
        planned_date = plan.planned_date
        line = InvoiceLine.objects.select_related("invoice").filter(order_id=plan.order_id).first()
        if line and (getattr(getattr(line.invoice, "customer_debit", None), "active", False) or line.invoice.status != "DRAFT" or BizimHesapInvoiceTransfer.objects.filter(invoice=line.invoice, status__in=("SENDING", "SENT", "UNKNOWN")).exists() or ParasutInvoiceTransfer.objects.filter(invoice=line.invoice, status__in=("SENDING", "UNKNOWN")).exists()):
            messages.error(request, "Tamamlanmış veya muhasebe aktarımı kilitli faturaya bağlı sipariş kaldırılamaz.")
            return redirect(f"{reverse('shipment_planning_page')}?date={planned_date.isoformat()}")
        manual_line = StandaloneInvoiceLine.objects.select_related("invoice").filter(order_id=plan.order_id).first()
        if manual_line:
            inv = manual_line.invoice
            if getattr(getattr(inv, "customer_debit", None), "active", False) or inv.transfers.filter(status__in=("SENDING", "SENT", "UNKNOWN")).exists():
                messages.error(request, "Muhasebeye aktarılmış manuel faturadan sipariş çıkarılamaz.")
                return redirect(f"{reverse('shipment_planning_page')}?date={planned_date.isoformat()}")
        if line:
            line.delete()
        if manual_line:
            manual_line.delete()
        plan.delete()
    messages.success(request, "Sipariş sevkiyat planından ve fatura taslağından çıkarıldı.")
    return redirect(f"{reverse('shipment_planning_page')}?date={planned_date.isoformat()}")


@login_required
@require_POST
def delete_entry(request, entry_id):
    if not has_feature_access(request.user, "planning.edit_calendar"):
        return HttpResponseForbidden("Planlama sayfasında işlem yapma yetkiniz yok.")
    entry = get_object_or_404(PlanningEntry, pk=entry_id, section="sevkiyat"); entry.delete(); return JsonResponse({"ok": True})


@login_required
@require_POST
def save_entry(request):
    if not has_feature_access(request.user, "planning.edit_calendar"):
        return HttpResponseForbidden("Planlama sayfasında işlem yapma yetkiniz yok.")
    try: section=request.POST["section"]; entry_date=date.fromisoformat(request.POST["date"])
    except (KeyError,ValueError): return JsonResponse({"ok":False,"error":"Geçersiz kayıt."},status=400)
    valid_sections={item[0] for item in SECTIONS}|{"sevkiyat"}
    if section not in valid_sections:return JsonResponse({"ok":False,"error":"Geçersiz planlama bölümü."},status=400)
    note=request.POST.get("note","").strip(); text_color=request.POST.get("text_color","#182033")[:7]; background_color=request.POST.get("background_color","#ffffff")[:7]
    if section=="sevkiyat":
        if not note:return JsonResponse({"ok":False,"error":"Boş not eklenemez."},status=400)
        entry=PlanningEntry.objects.create(section=section,date=entry_date,note=note,text_color=text_color,background_color=background_color,updated_by=request.user)
        return JsonResponse({"ok":True,"id":entry.id,"note":entry.note})
    if not note and background_color.lower()=="#ffffff":PlanningEntry.objects.filter(section=section,date=entry_date).delete();return JsonResponse({"ok":True,"deleted":True})
    entry=PlanningEntry.objects.filter(section=section,date=entry_date).first()
    if entry:
        entry.note=note;entry.text_color=text_color;entry.background_color=background_color;entry.updated_by=request.user;entry.save()
    else:PlanningEntry.objects.create(section=section,date=entry_date,note=note,text_color=text_color,background_color=background_color,updated_by=request.user)
    return JsonResponse({"ok":True})
