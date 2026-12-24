import json
import logging
from collections import Counter
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import date

from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count, DecimalField, Exists, ExpressionWrapper, F, OuterRef, Q, Sum
from core.operation_guard import json_ok, replay_operation
from django.http import HttpResponseBadRequest, HttpResponseForbidden, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from app_settings.access import has_access, has_full_access
from core.models import Beden, CustomerPricingRule, Musteri, Order, OrderEvent, Renk, URUN_TIPI_CHOICES, UrunKod
from core.order_list_enhanced import STAGE_TRANSLATIONS
from .price_list_views import _ensure_price_rates
from .models import PriceListSettings, ProductCard, ShowroomDraft, ShowroomDraftItem, ShowroomOrderLink
from .payment_models import ShowroomPayment
from .folio_receipts import receipt_rows, receipt_total
from .price_list_views import _can_manage, _ensure_price_rates, _price_rows, _real_profit_rate
from .drive_folio_backup import queue_folio_drive_sync


logger = logging.getLogger(__name__)

CUSTOMER_BASE_PRICE_SIZE = "BAZ FİYAT (BEDENSİZ)"


def _normalize_pricing_operations(raw):
    ops=[]
    if not isinstance(raw,list):
        return ops
    for item in raw:
        if not isinstance(item,dict):
            continue
        op_type=str(item.get("type") or "").upper()
        mode=str(item.get("mode") or "").upper()
        value=max(Decimal("0"),_decimal(item.get("value"),"0"))
        if op_type=="DISCOUNT":
            if mode not in {"PERCENT","AMOUNT"}: mode="AMOUNT"
            if mode=="PERCENT": value=min(Decimal("100"),value)
        elif op_type=="VAT":
            mode="PERCENT"; value=min(Decimal("100"),value)
        else:
            continue
        ops.append({"type":op_type,"mode":mode,"value":str(value)})
    return ops


def _apply_pricing_operations(subtotal, operations, target=None):
    current=max(Decimal("0"),Decimal(subtotal or 0))
    steps=[]
    for op in _normalize_pricing_operations(operations):
        value=Decimal(op["value"])
        before=current
        if op["type"]=="DISCOUNT":
            change=(current*value/Decimal("100")) if op["mode"]=="PERCENT" else value
            change=min(current,max(Decimal("0"),change)); current-=change
            signed=-change
        else:
            change=current*value/Decimal("100"); current+=change; signed=change
        steps.append({**op,"before":before,"change":signed,"after":current})
    operations_total=current
    adjustment=Decimal("0")
    if target is not None:
        target=max(Decimal("0"),Decimal(target)); adjustment=target-current; current=target
    return {"operations_total":operations_total,"adjustment":adjustment,"folio_total":current,"steps":steps}


def _pricing_customer_ids():
    return list(
        CustomerPricingRule.objects.filter(active=True).values_list("customer_id", flat=True)
    )


def _validate_customer_base_price_rows(customer, raw_items):
    has_pricing_rule = bool(
        customer
        and CustomerPricingRule.objects.filter(customer=customer, active=True).exists()
    )
    for item in raw_items:
        for row in item.get("satirlar") or []:
            sizes = row.get("bedenler") or []
            if CUSTOMER_BASE_PRICE_SIZE not in sizes:
                continue
            if not has_pricing_rule:
                return "Baz fiyat (bedensiz) yalnızca özel fiyat kuralı bulunan müşterilerde kullanılabilir."
            if len(sizes) != 1:
                return "Baz fiyat (bedensiz) ile gerçek beden aynı satırda seçilemez."
    return None



def _smart_import_issues(raw_items, customer):
    """OCR satırları eksik de olsa saklanır; bu kontrol yalnızca kesinleşme içindir."""
    errors = []
    if customer is None:
        errors.append("Müşteri seçilmedi.")
    if not isinstance(raw_items, list) or not raw_items:
        return errors + ["En az bir ürün gerekli."]
    valid_colors = {str(x).strip().casefold() for x in Renk.objects.values_list("ad", flat=True)}
    valid_sizes = {str(x).strip().casefold() for x in Beden.objects.values_list("ad", flat=True)}
    if customer and CustomerPricingRule.objects.filter(customer=customer, active=True).exists():
        valid_sizes.add(CUSTOMER_BASE_PRICE_SIZE.casefold())
    valid_codes = {str(x).strip().casefold() for x in ProductCard.objects.values_list("urun__kod", flat=True)}
    for i, item in enumerate(raw_items, 1):
        if not isinstance(item, dict):
            errors.append(f"{i}. ürün okunamadı.")
            continue
        raw_code = str(item.get("urun_kodu") or "").strip()
        code = raw_code.casefold()
        label = raw_code or f"{i}. ürün"
        if not code or code not in valid_codes:
            errors.append(f"{label}: ürün kodunun ürün kartıyla eşleştiğini kontrol edin.")
        # Price is commercial information, not a prerequisite for production.
        # Blank/zero means price agreement is pending and must not block transfer.
        rows = item.get("satirlar") or []
        if not isinstance(rows, list) or not rows:
            errors.append(f"{label}: renk/beden satırı eksik.")
            continue
        for j, row in enumerate(rows, 1):
            if not isinstance(row, dict):
                errors.append(f"{label}, {j}. satır okunamadı.")
                continue
            if str(row.get("renk") or "").strip().casefold() not in valid_colors:
                errors.append(f"{label}, {j}. satır: renk eksik veya listede bulunamadı.")
            sizes = row.get("bedenler") or []
            if not isinstance(sizes, list) or not sizes or any(str(size).strip().casefold() not in valid_sizes for size in sizes):
                errors.append(f"{label}, {j}. satır: beden eksik veya listede bulunamadı.")
            try:
                qty = int(str(row.get("adet")))
            except (ValueError, TypeError):
                qty = 0
            if qty <= 0:
                errors.append(f"{label}, {j}. satır: adet pozitif tam sayı olmalı.")
    return errors


def _active_draft(user):
    return ShowroomDraft.objects.filter(created_by=user, status="DRAFT").order_by("-updated_at", "-id").first()


def _lock_showroom_user(user):
    user.__class__.objects.select_for_update().get(pk=user.pk)


def _decimal(value, default="0"):
    try:
        return Decimal(str(value if value not in (None, "") else default))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _create_draft(user, customer=None):
    settings = PriceListSettings.get_solo()
    _ensure_price_rates(settings)
    return ShowroomDraft.objects.create(created_by=user, customer=customer, status="DRAFT", currency="TRY", profit_rate=settings.profit_rate, discount_rate=Decimal("0"), monthly_term_rate=settings.monthly_term_rate, usd_try=settings.usd_try, eur_try=settings.eur_try, gbp_try=settings.gbp_try, overall_discount_amount=Decimal("0"), vat_rate=Decimal("0"))


def _payment_data(draft):
    if not draft: return []
    return [{"entry_type":p.entry_type,"method":p.method,"amount":str(p.amount),"payment_date":p.payment_date.isoformat() if p.payment_date else "","due_date":p.due_date.isoformat() if p.due_date else "","note":p.note} for p in draft.payments.all().order_by("due_date","payment_date","id")]


def _serialize_draft(draft):
    if not draft:
        return {"ok": True, "draft": None, "customer_id": "", "currency": "TRY", "usd_try": "", "eur_try": "", "gbp_try": "", "order_taken_by": "", "delivery_date": "", "invoice_shipment_release_on": "", "order_type": "SERI", "items": [], "payments": [], "smart_import_active": False, "pricing_operations": [], "folio_adjustment_target": "", "discount_rate": "0", "discount_amount": "0", "vat_rate": "0", "previous_balance": "0"}
    groups=[]; group_map={}; row_maps={}
    for db_item in draft.items.select_related("product_card__urun").order_by("created_at", "id"):
        code=db_item.product_card.urun.kod; unit_price=str(db_item.unit_price); group_key=(db_item.product_card_id,unit_price)
        if group_key not in group_map:
            group_map[group_key]=len(groups); groups.append({"urun_kodu":code,"anlasilan_fiyat":unit_price,"satirlar":[]}); row_maps[group_key]={}
        group=groups[group_map[group_key]]; row_key=(db_item.color,db_item.quantity,db_item.description)
        if row_key not in row_maps[group_key]:
            row_maps[group_key][row_key]=len(group["satirlar"]); group["satirlar"].append({"renk":db_item.color,"bedenler":[],"adet":db_item.quantity,"aciklama":db_item.description})
        group["satirlar"][row_maps[group_key][row_key]]["bedenler"].append(db_item.size)
    if draft.import_pending_items:
        groups = draft.import_pending_items
    return {"ok":True,"draft":draft.id,"customer_id":str(draft.customer_id or ""),"currency":draft.currency,"usd_try":str(draft.usd_try),"eur_try":str(draft.eur_try),"gbp_try":str(draft.gbp_try),"order_taken_by":draft.order_taken_by or "","delivery_date":draft.delivery_date.isoformat() if draft.delivery_date else "","invoice_shipment_release_on":draft.invoice_shipment_release_on.isoformat() if draft.invoice_shipment_release_on else "","order_type":draft.order_type or "SERI","items":groups,"smart_import_active":bool(draft.import_pending_items),"payments":_payment_data(draft),"posted_collected":str(receipt_total(draft)),"pricing_operations":draft.pricing_operations or [],"folio_adjustment_target":str(draft.folio_adjustment_target) if draft.folio_adjustment_target is not None else "","discount_rate":str(draft.discount_rate or 0),"discount_amount":str(draft.overall_discount_amount or 0),"vat_rate":str(draft.vat_rate or 0),"previous_balance":str(draft.previous_balance or 0),"updated_at":draft.updated_at.isoformat() if draft.updated_at else None}


def _draft_summary(draft):
    line_total=ExpressionWrapper(F("quantity")*F("unit_price"),output_field=DecimalField(max_digits=20,decimal_places=2))
    items=draft.items.aggregate(product_count=Count("product_card",distinct=True),total_qty=Sum("quantity"),subtotal=Sum(line_total)); subtotal=items["subtotal"] or Decimal("0")
    if draft.import_pending_items:
        provisional_subtotal = Decimal("0")
        provisional_quantity = 0
        for group in draft.import_pending_items:
            if not isinstance(group, dict):
                continue
            price = _decimal(group.get("anlasilan_fiyat"), "0")
            if not price.is_finite() or price < 0:
                price = Decimal("0")
            for row in group.get("satirlar") or []:
                if not isinstance(row, dict):
                    continue
                try:
                    qty = max(0, int(str(row.get("adet") or 0)))
                except (ValueError, TypeError):
                    qty = 0
                sizes = row.get("bedenler") or []
                count = max(1, len(sizes)) if isinstance(sizes, list) else 1
                provisional_quantity += qty * count
                provisional_subtotal += price * qty * count
        items = {"product_count":len(draft.import_pending_items),"total_qty":provisional_quantity}
        subtotal = provisional_subtotal
    pricing_ops=draft.pricing_operations or []
    pricing_steps=[]
    if pricing_ops:
        pricing=_apply_pricing_operations(subtotal,pricing_ops)
        discount=sum((-step["change"] for step in pricing["steps"] if step["change"]<0),Decimal("0"))
        vat=sum((step["change"] for step in pricing["steps"] if step["type"]=="VAT"),Decimal("0"))
        vat_rate=Decimal("0"); folio_total=pricing["folio_total"]
        for step in pricing["steps"]:
            pricing_steps.append({
                "type": step["type"],
                "mode": step["mode"],
                "value": str(Decimal(str(step["value"])).quantize(Decimal("0.01"))),
                "change": str(Decimal(step["change"]).quantize(Decimal("0.01"))),
                "after": str(Decimal(step["after"]).quantize(Decimal("0.01"))),
            })
    else:
        discount=subtotal*draft.discount_rate/Decimal("100") if draft.discount_rate and draft.discount_rate>0 else draft.overall_discount_amount or Decimal("0")
        discount=min(subtotal,max(Decimal("0"),discount)); taxable=max(Decimal("0"),subtotal-discount); vat_rate=max(Decimal("0"),min(Decimal("100"),draft.vat_rate or Decimal("0"))); vat=taxable*vat_rate/Decimal("100"); folio_total=taxable+vat
    folio_adjustment = Decimal("0")
    folio_adjustment_applied = draft.folio_adjustment_target is not None
    if folio_adjustment_applied:
        target = max(Decimal("0"), draft.folio_adjustment_target)
        folio_adjustment = target - folio_total
        folio_total = target
    previous_balance=max(Decimal("0"),draft.previous_balance or Decimal("0")); total=folio_total+previous_balance
    collected=draft.payments.filter(entry_type="COLLECTION").aggregate(v=Sum("amount"))["v"] or Decimal("0"); collected+=receipt_total(draft); promised=draft.payments.filter(entry_type="PROMISE").aggregate(v=Sum("amount"))["v"] or Decimal("0"); remaining=max(Decimal("0"),total-collected)
    return {"currency":draft.currency or "TRY","id":draft.id,"customer":draft.customer.ad if draft.customer else "Müşteri seçilmedi","product_count":items["product_count"] or 0,"total_qty":items["total_qty"] or 0,"subtotal":str(subtotal.quantize(Decimal("0.01"))),"discount":str(discount.quantize(Decimal("0.01"))),"vat_rate":str(vat_rate.quantize(Decimal("0.01"))),"vat":str(vat.quantize(Decimal("0.01"))),"pricing_steps":pricing_steps,"folio_adjustment":str(folio_adjustment.quantize(Decimal("0.01"))),"folio_adjustment_applied":folio_adjustment_applied,"folio_total":str(folio_total.quantize(Decimal("0.01"))),"previous_balance":str(previous_balance.quantize(Decimal("0.01"))),"total":str(total.quantize(Decimal("0.01"))),"collected":str(collected.quantize(Decimal("0.01"))),"promised":str(promised.quantize(Decimal("0.01"))),"remaining":str(remaining.quantize(Decimal("0.01"))),"updated_at":timezone.localtime(draft.updated_at).strftime("%d.%m.%Y %H:%M"),"status":draft.status,"requires_review":bool(draft.import_pending_items),"review_issues":(_smart_import_issues(draft.import_pending_items,draft.customer) if draft.import_pending_items else [])}


def _effective_price_factor(draft):
    """Föydeki fiyat işlemlerini ürün birim fiyatlarına oransal olarak yansıtır."""
    subtotal = sum(
        (Decimal(item.unit_price or 0) * Decimal(max(1, int(item.quantity or 1))) for item in draft.items.all()),
        Decimal("0"),
    )
    if subtotal <= 0:
        return Decimal("0")

    if draft.pricing_operations or draft.folio_adjustment_target is not None:
        result = _apply_pricing_operations(subtotal, draft.pricing_operations or [], draft.folio_adjustment_target)
        return result["folio_total"] / subtotal

    discount = (
        subtotal * Decimal(draft.discount_rate or 0) / Decimal("100")
        if draft.discount_rate and draft.discount_rate > 0
        else Decimal(draft.overall_discount_amount or 0)
    )
    discount = min(subtotal, max(Decimal("0"), discount))
    taxable = max(Decimal("0"), subtotal - discount)
    vat_rate = max(Decimal("0"), min(Decimal("100"), Decimal(draft.vat_rate or 0)))
    folio_total = taxable + (taxable * vat_rate / Decimal("100"))
    return folio_total / subtotal


def _effective_serialized_items(draft):
    data = _serialize_draft(draft)
    if draft.import_pending_items:
        for item in data["items"]:
            item["price_pending"] = _decimal(item.get("anlasilan_fiyat"), "0") <= 0
        return data["items"]
    factor = _effective_price_factor(draft)
    vat_multiplier = Decimal("1")
    if draft.pricing_operations:
        pricing = _apply_pricing_operations(
            Decimal("100"), draft.pricing_operations or [], None
        )
        for step in pricing["steps"]:
            if step["type"] == "VAT":
                vat_multiplier *= Decimal("1") + (Decimal(str(step["value"])) / Decimal("100"))
    elif draft.vat_rate:
        vat_multiplier = Decimal("1") + (Decimal(draft.vat_rate) / Decimal("100"))
    for item in data["items"]:
        base_price = _decimal(item.get("anlasilan_fiyat"), "0")
        item["price_pending"] = base_price <= 0
        gross_price = base_price * factor
        net_price = gross_price / vat_multiplier if vat_multiplier > 0 else gross_price
        item["anlasilan_fiyat"] = str(net_price.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))
    return data["items"]


def _live_order_label(order):
    if order is None:
        return "Silindi"
    if not order.is_active:
        return "Pasife Alındı"
    latest = (
        order.events
        .exclude(event_type="order_update")
        .exclude(stage__in=["satis_fiyati", "ekstra_maliyet", "maliyet_override", "maliyet_uygulanan"])
        .order_by("-timestamp", "-id")
        .first()
    )
    if latest:
        return STAGE_TRANSLATIONS.get((latest.stage, latest.value), order.son_durum)
    return order.son_durum


def _attach_live_order_statuses(draft, serialized_items):
    links_by_item = {}
    for link in (
        ShowroomOrderLink.objects
        .filter(draft=draft)
        .select_related("order")
        .prefetch_related("order__events")
        .order_by("id")
    ):
        links_by_item.setdefault(link.draft_item_id, []).append(link)

    item_queues = {}
    for db_item in draft.items.select_related("product_card__urun").order_by("created_at", "id"):
        key = (
            db_item.product_card.urun.kod,
            db_item.color or "",
            db_item.size or "",
            int(db_item.quantity or 1),
            db_item.description or "",
        )
        item_queues.setdefault(key, []).append(db_item)

    for group in serialized_items:
        code = group.get("urun_kodu") or ""
        for row in group.get("satirlar") or []:
            enriched_sizes = []
            for size in row.get("bedenler") or []:
                key = (
                    code,
                    row.get("renk") or "",
                    size or "",
                    int(row.get("adet") or 1),
                    row.get("aciklama") or "",
                )
                queue = item_queues.get(key) or []
                db_item = queue.pop(0) if queue else None
                links = links_by_item.get(db_item.id, []) if db_item else []
                if not links:
                    order_statuses = [{
                        "label": "Sipariş Oluşturulmadı" if draft.status != "TRANSFERRED" else "Bağlantı Yok",
                        "order_id": None,
                        "order_number": "",
                    }]
                else:
                    order_statuses = [{
                        "label": _live_order_label(link.order),
                        "order_id": link.order_id,
                        "order_number": link.order_number or (link.order.siparis_numarasi if link.order else ""),
                    } for link in links]
                enriched_sizes.append({
                    "beden": size,
                    "durumlar": order_statuses,
                })
            row["beden_durumlari"] = enriched_sizes
    return serialized_items


def _payment_rows(draft): return list(draft.payments.all().order_by("due_date","payment_date","id")) + receipt_rows(draft)


def _customer_folios(user, customer):
    return (
        ShowroomDraft.objects.filter(
            created_by=user,
            customer=customer,
            status__in=["PENDING", "APPROVED", "TRANSFERRED"],
        )
        .select_related("customer")
        .prefetch_related("items__product_card__urun", "payments")
        .order_by("-updated_at", "-id")
    )

def _build_payment_rows(draft, raw_payments):
    rows=[]
    if not isinstance(raw_payments,list): return rows
    for p in raw_payments:
        entry_type=str(p.get("entry_type") or "").upper()
        if entry_type not in {"COLLECTION","PROMISE"}: continue
        value=max(Decimal("0"),_decimal(p.get("amount"),"0"))
        if value<=0: continue
        method=str(p.get("method") or "").upper()
        if method not in {"CASH","CARD","CHECK","NOTE"}: method=""
        rows.append(ShowroomPayment(draft=draft,entry_type=entry_type,method=method,amount=value,payment_date=p.get("payment_date") or None,due_date=p.get("due_date") or None,note=str(p.get("note") or "")[:300]))
    return rows


def _validate_historical_payments(draft, rows):
    def key(p):
        return (p.method, p.amount, str(p.payment_date or ""), str(p.due_date or ""), p.note)
    old = Counter(key(p) for p in draft.payments.filter(entry_type="COLLECTION"))
    submitted = Counter(key(p) for p in rows if p.entry_type=="COLLECTION")
    if old != submitted:
        return "Eski tahsilat satırları korunur. Yeni tahsilat için föyü kaydedip Tahsilat Ekle butonunu kullanın."
    return None


def _replace_promises(draft, rows):
    draft.payments.filter(entry_type="PROMISE").delete()
    promises = [row for row in rows if row.entry_type=="PROMISE"]
    if promises:
        ShowroomPayment.objects.bulk_create(promises)


def _delete_draft_safely(draft, *, explicit=False):
    if draft.cari_receipts.exists():
        raise ValueError("Cari tahsilatı bulunan föy silinemez. Tahsilat geçmişi korunmalıdır.")
    from core.business_history_operations import folio_snapshot, record_folio_snapshot
    audit_before = folio_snapshot(draft) if explicit else None
    ShowroomPayment.objects.filter(draft=draft).delete()
    ShowroomDraftItem.objects.filter(draft=draft).delete()
    _, deleted = ShowroomDraft.objects.filter(pk=draft.pk).delete()
    if explicit and deleted.get(ShowroomDraft._meta.label, 0):
        from core.business_history import record_deleted_folio
        record_deleted_folio(draft)
        record_folio_snapshot(draft, audit_before, deleted=True)

def _showroom_page_context(request):
    settings=PriceListSettings.get_solo()
    _ensure_price_rates(settings)
    if settings.profit_rate<=0 and settings.discount_rate>0: settings.discount_rate=Decimal("0"); settings.save(update_fields=["discount_rate","updated_at"])
    rate_error=_ensure_price_rates(settings); show_inactive=request.GET.get("durum")=="pasif"; musteriler=Musteri.objects.filter(aktif=True).order_by("ad"); renkler=Renk.objects.filter(aktif=True).order_by("ad"); bedenler=Beden.objects.filter(aktif=True).order_by("ad"); urun_kodlari=UrunKod.objects.filter(aktif=True).order_by("kod")
    return {"settings":settings,"rows":_price_rows(settings,active=not show_inactive),"show_inactive":show_inactive,"inactive_count":ProductCard.objects.filter(price_list_active=False).count(),"rate_error":rate_error,"real_profit_rate":_real_profit_rate(settings.profit_rate,settings.discount_rate),"showroom_mode":True,"musteriler":musteriler,"renkler":renkler,"bedenler":bedenler,"urun_kodlari":urun_kodlari,"aktif_musteriler":musteriler,"aktif_renkler":renkler,"aktif_bedenler":bedenler,"aktif_urun_kodlari":urun_kodlari,"urun_tipi_secenekleri":URUN_TIPI_CHOICES,"pricing_customer_ids":_pricing_customer_ids(),"customer_base_price_size":CUSTOMER_BASE_PRICE_SIZE}



@login_required
def showroom_page(request):
    if not _can_manage(request.user): return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    return render(request,"product_cards/showroom_page.html",_showroom_page_context(request))

@login_required
@require_GET
def showroom_draft_load(request):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    return JsonResponse(_serialize_draft(_active_draft(request.user)))

@login_required
@require_POST
def showroom_draft_autosave(request):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    try: payload=json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError,UnicodeDecodeError): return JsonResponse({"ok":False,"message":"Geçersiz veri."},status=400)
    raw_release_on = str(payload.get("invoice_shipment_release_on") or "").strip()
    try:
        release_on = date.fromisoformat(raw_release_on) if raw_release_on else None
    except ValueError:
        return JsonResponse({"ok": False, "message": "Fatura ve sevkiyat kilidi tarihi geçersiz."}, status=400)
    raw_delivery_date = str(payload.get("delivery_date") or "").strip()
    try:
        delivery_date = date.fromisoformat(raw_delivery_date) if raw_delivery_date else None
    except ValueError:
        return JsonResponse({"ok":False,"message":"Teslimat tarihi geçersiz."},status=400)
    customer_id=payload.get("customer_id") or None; order_taken_by=str(payload.get("order_taken_by") or "").strip()[:120]; order_type=str(payload.get("order_type") or "SERI").strip().upper(); raw_items=payload.get("items") or []; raw_payments=payload.get("payments") or []; pricing_operations=_normalize_pricing_operations(payload.get("pricing_operations") or []); raw_target=payload.get("folio_adjustment_target"); folio_adjustment_target=None if raw_target in (None,"") else max(Decimal("0"),_decimal(raw_target,"0")); pricing_operations=_normalize_pricing_operations(payload.get("pricing_operations") or []); raw_target=payload.get("folio_adjustment_target"); folio_adjustment_target=None if raw_target in (None,"") else max(Decimal("0"),_decimal(raw_target,"0")); vat_rate=max(Decimal("0"),min(Decimal("100"),_decimal(payload.get("vat_rate"),"0"))); previous_balance=max(Decimal("0"),_decimal(payload.get("previous_balance"),"0"))
    if not isinstance(raw_items,list) or not isinstance(raw_payments,list): return JsonResponse({"ok":False,"message":"Föy verisi geçersiz."},status=400)
    customer=Musteri.objects.filter(pk=customer_id).first() if customer_id else None
    pending_issues = _smart_import_issues(raw_items, customer) if payload.get("smart_import_active") else []
    validation_error = _validate_customer_base_price_rows(customer, raw_items)
    if validation_error and not pending_issues:
        return JsonResponse({"ok":False,"message":validation_error},status=400)
    currency = str(payload.get("currency") or "TRY").upper()
    if currency not in {"TRY", "USD", "EUR", "GBP"}:
        return JsonResponse({"ok": False, "message": "Geçersiz para birimi."}, status=400)
    with transaction.atomic():
        _lock_showroom_user(request.user)
        prior=_active_draft(request.user)
        if customer and (not prior or prior.customer_id != customer.pk or prior.currency != currency):
            from core.customer_currency import card_currency
            try:
                card_currency(customer, currency)
            except ValueError as exc:
                return JsonResponse({"ok":False,"message":str(exc)},status=400)
        draft=prior or _create_draft(request.user,customer)
        payment_rows=_build_payment_rows(draft,raw_payments)
        payment_error=_validate_historical_payments(draft,payment_rows)
        if payment_error: return JsonResponse({"ok":False,"message":payment_error},status=400)
        if draft.cari_receipts.exists() and (draft.customer_id != getattr(customer,"pk",None) or draft.currency != currency):
            return JsonResponse({"ok":False,"message":"Cari tahsilat bulunan föyün müşterisi veya para birimi değiştirilemez."},status=400)
        rates = {}
        for code, field in (("USD", "usd_try"), ("EUR", "eur_try"), ("GBP", "gbp_try")):
            raw_rate = payload.get(field)
            if raw_rate in (None, ""):
                rates[field] = getattr(draft, field)
                continue
            try:
                rate = Decimal(str(raw_rate).replace(",", "."))
            except (InvalidOperation, ValueError, TypeError):
                return JsonResponse({"ok": False, "message": f"{code} kuru geçersiz."}, status=400)
            if not rate.is_finite() or rate <= 0 or rate > Decimal("999999"):
                return JsonResponse({"ok": False, "message": f"{code} kuru pozitif olmalıdır."}, status=400)
            rates[field] = rate
        from core.business_history_operations import folio_snapshot, record_folio_snapshot
        audit_before = folio_snapshot(draft)
        draft.currency = currency
        draft.usd_try, draft.eur_try, draft.gbp_try = rates["usd_try"], rates["eur_try"], rates["gbp_try"]
        if "invoice_shipment_release_on" in payload:
            draft.invoice_shipment_release_on = release_on
        draft.customer=customer; draft.order_taken_by=order_taken_by; draft.delivery_date=delivery_date; draft.order_type=order_type if order_type in dict(Order.SIPARIS_TIPLERI) else "SERI"; draft.pricing_operations=pricing_operations; draft.folio_adjustment_target=folio_adjustment_target; draft.vat_rate=vat_rate; draft.previous_balance=previous_balance; draft.import_pending_items=raw_items if pending_issues else []; draft.save(update_fields=["currency","usd_try","eur_try","gbp_try","customer","order_taken_by","delivery_date","invoice_shipment_release_on","order_type","pricing_operations","folio_adjustment_target","vat_rate","previous_balance","import_pending_items","updated_at"]); draft.items.all().delete(); create_rows=[]
        for item in ([] if pending_issues else raw_items):
            code=str(item.get("urun_kodu") or "").strip(); product_card=ProductCard.objects.select_related("urun").filter(urun__kod__iexact=code).first() if code else None
            if not product_card: continue
            unit_price=max(Decimal("0"),_decimal(item.get("anlasilan_fiyat"),"0")); satirlar=item.get("satirlar") or []
            if not isinstance(satirlar,list): continue
            for row in satirlar:
                color=str(row.get("renk") or "")[:120]; description=str(row.get("aciklama") or "")[:500]
                try: quantity=max(1,int(row.get("adet") or 1))
                except (TypeError,ValueError): quantity=1
                sizes=row.get("bedenler") or []
                if not isinstance(sizes,list): sizes=[]
                for size in sizes: create_rows.append(ShowroomDraftItem(draft=draft,product_card=product_card,color=color,size=str(size or "")[:120],description=description,quantity=quantity,unit_price=unit_price))
        if create_rows: ShowroomDraftItem.objects.bulk_create(create_rows)
        _replace_promises(draft,payment_rows)
        record_folio_snapshot(draft, audit_before)
    return JsonResponse({"ok":True,"draft":draft.id,"requires_review":bool(pending_issues),"review_count":len(pending_issues),"updated_at":draft.updated_at.isoformat() if draft.updated_at else None})

@login_required
@require_POST
def showroom_draft_discount_save(request):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    try: payload=json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError,UnicodeDecodeError): return JsonResponse({"ok":False,"message":"Geçersiz veri."},status=400)
    discount_rate=max(Decimal("0"),min(Decimal("100"),_decimal(payload.get("discount_rate"),"0"))); discount_amount=max(Decimal("0"),_decimal(payload.get("discount_amount"),"0")); vat_rate=max(Decimal("0"),min(Decimal("100"),_decimal(payload.get("vat_rate"),"0")))
    with transaction.atomic():
        _lock_showroom_user(request.user)
        draft=_active_draft(request.user) or _create_draft(request.user); draft.discount_rate=discount_rate; draft.overall_discount_amount=discount_amount; draft.vat_rate=vat_rate; draft.save(update_fields=["discount_rate","overall_discount_amount","vat_rate","updated_at"])
    return JsonResponse({"ok":True,"draft":draft.id,"discount_rate":str(draft.discount_rate),"discount_amount":str(draft.overall_discount_amount),"vat_rate":str(draft.vat_rate)})

@login_required
@require_GET
def showroom_archive_list(request):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    kind=request.GET.get("kind"); statuses=["PENDING"] if kind=="draft" else ["APPROVED","TRANSFERRED"] if kind=="approved" else None
    if not statuses: return JsonResponse({"ok":False,"message":"Liste türü geçersiz."},status=400)
    drafts=ShowroomDraft.objects.filter(status__in=statuses)
    # Approved folios are a shared archive for patron/mudur only.
    # Draft folios and non-management access remain owner-scoped.
    from app_settings.access import has_full_access
    if kind != "approved" or not has_full_access(request.user):
        drafts=drafts.filter(created_by=request.user)
    drafts=list(drafts.select_related("customer").prefetch_related("items__product_card__urun","payments").order_by("-updated_at","-id"))
    if kind != "approved":
        return JsonResponse({"ok":True,"kind":kind,"items":[_draft_summary(d) for d in drafts]})
    # Match the transfer screen: one linked existing order per product/color/size unit.
    # Deleted orders (null links) and changed combinations no longer count.
    from collections import defaultdict
    linked=defaultdict(Counter)
    for draft_id, code, color, size in ShowroomOrderLink.objects.filter(
        draft_id__in=[d.pk for d in drafts], order__isnull=False
    ).values_list("draft_id","order__urun_kodu","order__renk","order__beden"):
        linked[draft_id][((code or "").strip().casefold(),color or "",size or "")]+=1
    result=[]
    for draft in drafts:
        expected=Counter()
        for item in draft.items.all():
            key=((item.product_card.urun.kod or "").strip().casefold(),item.color or "",item.size or "")
            expected[key]+=max(1,int(item.quantity or 1))
        total=sum(expected.values())
        created=sum(min(qty,linked[draft.pk][key]) for key,qty in expected.items())
        missing=total-created
        summary=_draft_summary(draft)
        summary.update(order_expected=total,order_created=created,order_missing=missing,
                       order_creation_status="review" if draft.import_pending_items else
                       "complete" if total and not missing else
                       "partial" if created else "not_created")
        result.append(summary)
    return JsonResponse({"ok":True,"kind":kind,"items":result})

@login_required
@require_POST
@replay_operation("folio.finalize", success=json_ok, allowed=lambda request: _can_manage(request.user))
def showroom_draft_action(request):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    try: payload=json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError,UnicodeDecodeError): return JsonResponse({"ok":False,"message":"Geçersiz veri."},status=400)
    action=payload.get("action")
    # Approval must be explicitly confirmed by the current form, not a stale click.
    if action == "approve" and payload.get("confirm_approval") is not True:
        logger.warning("Folio approval rejected without explicit confirmation: user_id=%s", request.user.pk)
        return JsonResponse({"ok":False,"message":"Föy onayı doğrulanamadı. Sayfayı yenileyip yeniden onaylayın."},status=400)
    try:
        with transaction.atomic():
            _lock_showroom_user(request.user)
            if action in {"save_draft","approve","delete"}:
                draft=_active_draft(request.user)
                requested_id = payload.get("draft_id")
                if requested_id is not None and (not draft or str(draft.pk) != str(requested_id)):
                    return JsonResponse({"ok":False,"message":"Açık föy değişti. Kayıt yapmadan önce sayfayı yenileyin."},status=409)
                if not draft: return JsonResponse({"ok":False,"message":"Açık bir Föy bulunmuyor."},status=400)
                if action!="delete" and not draft.items.exists() and not draft.import_pending_items: return JsonResponse({"ok":False,"message":"Boş Föy kaydedilemez."},status=400)
                if action=="delete":
                    if draft.cari_receipts.exists(): return JsonResponse({"ok":False,"message":"Cari tahsilatı bulunan föy silinemez."},status=409)
                    _delete_draft_safely(draft, explicit=True)
                    return JsonResponse({"ok":True,"message":"Taslak silindi."})
                if action=="approve":
                    from core.customer_currency import card_currency
                    try:
                        card_currency(draft.customer,draft.currency)
                    except ValueError as exc:
                        return JsonResponse({"ok":False,"message":str(exc)},status=400)
                old_status=draft.status
                draft.status="PENDING" if action=="save_draft" else "APPROVED"; draft.save(update_fields=["status","updated_at"])
                logger.info("Folio status changed: draft_id=%s user_id=%s action=%s from=%s to=%s", draft.pk, request.user.pk, action, old_status, draft.status)
                if draft.status == "APPROVED" and not draft.import_pending_items: transaction.on_commit(lambda: queue_folio_drive_sync(draft.id))
                return JsonResponse({"ok":True,"draft":draft.id,"status":draft.status,"message":"Taslak kaydedildi." if action=="save_draft" else "Föy onaylananlara kaydedildi."})
            if action=="open_saved":
                draft_id=payload.get("draft_id"); target=ShowroomDraft.objects.filter(id=draft_id,created_by=request.user,status="PENDING").first()
                if not target: return JsonResponse({"ok":False,"message":"Föy bulunamadı."},status=404)
                active=_active_draft(request.user)
                if active and active.id!=target.id:
                    if active.items.exists() or active.import_pending_items: return JsonResponse({"ok":False,"message":"Önce açık Föyü taslak kaydedin, onaylayın veya silin."},status=409)
                    _delete_draft_safely(active)
                target.status="DRAFT"; target.save(update_fields=["status","updated_at"]); return JsonResponse({"ok":True,"draft":target.id,"message":"Taslak açıldı."})
            if action=="delete_saved":
                draft_id=payload.get("draft_id"); target=ShowroomDraft.objects.filter(id=draft_id,created_by=request.user,status__in=["PENDING","APPROVED","TRANSFERRED"]).first()
                if not target: return JsonResponse({"ok":False,"message":"Föy bulunamadı."},status=404)
                if target.cari_receipts.exists(): return JsonResponse({"ok":False,"message":"Cari tahsilatı bulunan föy silinemez."},status=409)
                _delete_draft_safely(target, explicit=True)
                return JsonResponse({"ok":True,"message":"Föy silindi."})
        return JsonResponse({"ok":False,"message":"İşlem geçersiz."},status=400)
    except Exception as exc:
        detail=str(exc).replace("\n"," ").strip()
        if len(detail)>500: detail=detail[-500:]
        return JsonResponse({"ok":False,"message":f"Föy işlemi tamamlanamadı [{action or 'bilinmiyor'}] {exc.__class__.__name__}: {detail}"},status=500)

@login_required
def showroom_drafts_page(request):
    if not _can_manage(request.user): return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    from types import SimpleNamespace
    from core.instrument_drive_oauth import connected, drive_service
    from .showroom_backup_views import check_folio_root
    try:
        if not connected():
            drive_state = SimpleNamespace(status="disconnected", message="Google Drive hesabı bağlı değil.")
        else:
            check_folio_root(drive_service())
            drive_state = SimpleNamespace(status="connected", message="Sipariş Föyleri yedek klasörüne erişim doğrulandı.")
    except Exception:
        drive_state = SimpleNamespace(status="error", message="Sipariş Föyleri Drive klasörüne erişilemiyor. Bağlantıyı ve klasör iznini kontrol edin.")
    return render(request,"product_cards/showroom_archive.html",{"archive_kind":"draft","archive_title":"Taslak Föyler","drive_state":drive_state})

@login_required
def showroom_approved_page(request):
    if not _can_manage(request.user): return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    from types import SimpleNamespace
    from core.instrument_drive_oauth import connected, drive_service
    from .showroom_backup_views import check_folio_root
    try:
        if not connected():
            drive_state = SimpleNamespace(status="disconnected", message="Google Drive hesabı bağlı değil.")
        else:
            check_folio_root(drive_service())
            drive_state = SimpleNamespace(status="connected", message="Sipariş Föyleri yedek klasörüne erişim doğrulandı.")
    except Exception:
        drive_state = SimpleNamespace(status="error", message="Sipariş Föyleri Drive klasörüne erişilemiyor. Bağlantıyı ve klasör iznini kontrol edin.")
    return render(request,"product_cards/showroom_archive.html",{"archive_kind":"approved","archive_title":"Onaylanan Föyler","drive_state":drive_state})


@login_required
def showroom_customer_folios(request, customer_id):
    if not _can_manage(request.user):
        return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    customer = get_object_or_404(Musteri, pk=customer_id)
    drafts = _customer_folios(request.user, customer)
    status_labels = {
        "PENDING": "Taslak",
        "APPROVED": "Onaylanan",
        "TRANSFERRED": "Siparişe Aktarıldı",
    }
    folios = [
        {
            "draft": draft,
            "summary": _draft_summary(draft),
            "status_label": status_labels[draft.status],
        }
        for draft in drafts
    ]
    return render(
        request,
        "product_cards/showroom_customer_folios.html",
        {"customer": customer, "folios": folios},
    )


@login_required
@require_GET
def showroom_customer_folios_data(request, customer_id):
    if not _can_manage(request.user):
        return JsonResponse({"ok": False, "message": "Bu bilgilere erişim yetkiniz yok."}, status=403)
    customer = get_object_or_404(Musteri, pk=customer_id)
    status_labels = {
        "PENDING": "Taslak",
        "APPROVED": "Onaylanan",
        "TRANSFERRED": "Siparişe Aktarıldı",
    }
    folios = []
    for draft in _customer_folios(request.user, customer):
        # Popup, Föy detayında görünen hesaplanmış KDV'siz ürün fiyatlarını kullansın.
        # Böylece indirim / KDV / Föy düzeltmesi sonrası fiyat ile "Baz Fiyatı Kullan"
        # aynı kaynaktan beslenir.
        effective_items = _effective_serialized_items(draft)
        folios.append(
            {
                "id": draft.id,
                "status": draft.status,
                "status_label": status_labels[draft.status],
                "currency": draft.currency,
                "order_taken_by": draft.order_taken_by or "",
                "updated_at": timezone.localtime(draft.updated_at).strftime("%d.%m.%Y %H:%M"),
                "summary": _draft_summary(draft),
                "items": effective_items,
            }
        )
    return JsonResponse({"ok": True, "customer": {"id": customer.id, "name": customer.ad}, "folios": folios})


@login_required
@require_GET
def showroom_customer_product_base_price(request):
    if not _can_manage(request.user):
        return JsonResponse({"ok": False, "message": "Bu bilgilere erişim yetkiniz yok."}, status=403)

    customer_id = request.GET.get("customer_id")
    product_code = str(request.GET.get("product_code") or "").strip()
    if not customer_id or not product_code:
        return JsonResponse({"ok": False, "message": "Müşteri ve ürün kodu gereklidir."}, status=400)
    try:
        customer_id = int(customer_id)
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "message": "Geçersiz müşteri."}, status=400)
    if not Musteri.objects.filter(pk=customer_id, aktif=True).exists():
        return JsonResponse({"ok": False, "message": "Müşteri bulunamadı."}, status=404)

    pricing_rule_exists = CustomerPricingRule.objects.filter(
        customer_id=customer_id,
        active=True,
    ).exists()
    if not pricing_rule_exists:
        return JsonResponse({"ok": True, "applies": False, "found": False})

    item = (
        ShowroomDraftItem.objects.select_related("draft")
        .filter(
            draft__created_by=request.user,
            draft__customer_id=customer_id,
            draft__status__in=["APPROVED", "TRANSFERRED"],
            product_card__urun__kod__iexact=product_code,
            size__iexact=CUSTOMER_BASE_PRICE_SIZE,
        )
        .order_by("-draft__updated_at", "-draft_id", "-id")
        .first()
    )
    if not item:
        return JsonResponse({"ok": True, "applies": True, "found": False})

    return JsonResponse({
        "ok": True,
        "applies": True,
        "found": True,
        "base_price": str(item.unit_price),
        "currency": item.draft.currency or "TRY",
        "folio_id": item.draft_id,
        "folio_updated_at": timezone.localtime(item.draft.updated_at).strftime("%d.%m.%Y %H:%M"),
    })

def _receipt_allowed(user,draft):
    from app_settings.access import has_full_access, customer_scope_allows
    return (has_full_access(user) and draft.status in ("PENDING","APPROVED","TRANSFERRED")
            and draft.customer_id and draft.customer.aktif
            and draft.customer.currency == draft.currency and customer_scope_allows(user,draft.customer))


@login_required
def showroom_detail_page(request,draft_id):
    if not _can_manage(request.user): return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    draft_qs=ShowroomDraft.objects.select_related("customer").prefetch_related("items__product_card__urun","payments")
    if not has_access(request.user, "can_view_folio_link"):
        draft_qs=draft_qs.filter(created_by=request.user)
    draft=get_object_or_404(draft_qs,id=draft_id,status__in=["PENDING","APPROVED","TRANSFERRED"])
    items=_attach_live_order_statuses(draft,_effective_serialized_items(draft))
    summary=_draft_summary(draft); status_label={"PENDING":"Taslak","APPROVED":"Onaylanan","TRANSFERRED":"Siparişe Aktarıldı"}[draft.status]; back_url_name="showroom_drafts_page" if draft.status=="PENDING" else "showroom_approved_page"
    return render(request,"product_cards/showroom_detail.html",{"draft":draft,"items":items,"summary":summary,"payments":_payment_rows(draft),"status_label":status_label,"back_url_name":back_url_name,"cari_receipt_allowed":_receipt_allowed(request.user,draft),"cari_receipt_manager":has_full_access(request.user)})


@login_required
@require_POST
def showroom_toggle_approval(request, draft_id):
    if not _can_manage(request.user):
        return HttpResponseForbidden("Bu işlem için yetkiniz yok.")
    with transaction.atomic():
        draft = get_object_or_404(
            ShowroomDraft.objects.select_for_update(),
            id=draft_id,
            created_by=request.user,
            status__in=["PENDING", "APPROVED", "TRANSFERRED"],
        )
        if draft.status == "PENDING":
            if not draft.items.exists() and not draft.import_pending_items:
                return HttpResponseBadRequest("Boş Föy onaylanamaz.")
            from core.customer_currency import card_currency
            try:
                card_currency(draft.customer, draft.currency)
            except ValueError as exc:
                return HttpResponseBadRequest(str(exc))
            draft.status = "APPROVED"
        else:
            draft.status = "PENDING"
        draft.save(update_fields=["status", "updated_at"])
    if draft.status == "APPROVED" and not draft.import_pending_items:
        transaction.on_commit(lambda: queue_folio_drive_sync(draft.id))
    return redirect("showroom_detail_page", draft_id=draft.id)

@login_required
def showroom_edit_page(request,draft_id):
    if not _can_manage(request.user): return HttpResponseForbidden("Bu sayfaya erişim yetkiniz yok.")
    draft=get_object_or_404(ShowroomDraft.objects.select_related("customer").prefetch_related("items__product_card__urun","payments"),id=draft_id,created_by=request.user,status__in=["PENDING","APPROVED","TRANSFERRED"]); data=_serialize_draft(draft)
    context=_showroom_page_context(request)
    context.update({"showroom_edit_mode":True,"showroom_edit_draft":draft,"showroom_edit_data":data})
    return render(request,"product_cards/showroom_page.html",context)

def _sync_linked_order_delivery_dates(draft, old_date, new_date, username):
    """Follow an explicit folio date edit; keep per-order dates and shipment history."""
    if old_date == new_date:
        return 0

    shipped = OrderEvent.objects.filter(
        order_id=OuterRef("pk"),
        stage="sevkiyat_durum",
        value__in=("gonderildi", "tekrar_gonderildi", "tekrar_sevk"),
    )
    # Match the old inherited date (including no date), not all linked orders.
    # Stay linked by order even if a folio was moved back to Draft or reapproved.
    # Lock only these orders, not nullable joins or the shipment history rows.
    matching_orders = Order.objects.filter(
        pk__in=draft.order_links.values("order_id"),
        is_active=True,
        teslim_tarihi=old_date,
        sevkiyat_tarihi__isnull=True,
    ).exclude(sevkiyat_durum="gonderildi").filter(~Exists(shipped))
    order_ids = list(
        matching_orders.order_by("pk").select_for_update().values_list("pk", flat=True)
    )
    if not order_ids:
        return 0

    # Update just dates, without recalculating finance or triggering QR generation.
    now = timezone.now()
    Order.objects.filter(pk__in=order_ids).update(teslim_tarihi=new_date, last_updated=now)
    OrderEvent.objects.bulk_create([
        OrderEvent(
            order_id=order_id,
            user=username[:100],
            event_type="order_update",
            stage="teslim_tarihi",
            value="Teslim tarihi föyden güncellendi",
            old_value=old_date.isoformat() if old_date else "",
            new_value=new_date.isoformat() if new_date else "",
            timestamp=now,
        )
        for order_id in order_ids
    ])
    return len(order_ids)


@login_required
@require_POST
@replay_operation("folio.edit", success=json_ok, allowed=lambda request: _can_manage(request.user))
def showroom_edit_save(request,draft_id):
    if not _can_manage(request.user): return JsonResponse({"ok":False,"message":"Yetkiniz yok."},status=403)
    try: payload=json.loads(request.body.decode("utf-8") or "{}")
    except (json.JSONDecodeError,UnicodeDecodeError): return JsonResponse({"ok":False,"message":"Geçersiz veri."},status=400)
    raw_release_on = str(payload.get("invoice_shipment_release_on") or "").strip()
    try:
        release_on = date.fromisoformat(raw_release_on) if raw_release_on else None
    except ValueError:
        return JsonResponse({"ok": False, "message": "Fatura ve sevkiyat kilidi tarihi geçersiz."}, status=400)
    raw_delivery_date = str(payload.get("delivery_date") or "").strip()
    try:
        delivery_date = date.fromisoformat(raw_delivery_date) if raw_delivery_date else None
    except ValueError:
        return JsonResponse({"ok":False,"message":"Teslimat tarihi geçersiz."},status=400)
    customer_id=payload.get("customer_id") or None; order_taken_by=str(payload.get("order_taken_by") or "").strip()[:120]; order_type=str(payload.get("order_type") or "SERI").strip().upper(); raw_items=payload.get("items") or []; raw_payments=payload.get("payments") or []; pricing_operations=_normalize_pricing_operations(payload.get("pricing_operations") or []); raw_target=payload.get("folio_adjustment_target"); folio_adjustment_target=None if raw_target in (None,"") else max(Decimal("0"),_decimal(raw_target,"0"))
    if not isinstance(raw_items,list) or not raw_items: return JsonResponse({"ok":False,"message":"Föyde en az bir ürün olmalı."},status=400)
    if not isinstance(raw_payments,list): return JsonResponse({"ok":False,"message":"Tahsilat verisi geçersiz."},status=400)
    customer=Musteri.objects.filter(pk=customer_id).first() if customer_id else None
    with transaction.atomic():
        draft = get_object_or_404(
            ShowroomDraft.objects.select_for_update(),
            id=draft_id, created_by=request.user, status__in=["PENDING", "APPROVED", "TRANSFERRED"],
        )
        if customer and customer.pk != draft.customer_id:
            from core.customer_currency import card_currency
            try:
                card_currency(customer, draft.currency)
            except ValueError as exc:
                return JsonResponse({"ok":False,"message":str(exc)},status=400)
        old_delivery_date = draft.delivery_date
        if "delivery_date" not in payload:
            delivery_date = old_delivery_date
        pending_issues = _smart_import_issues(raw_items, customer) if (draft.import_pending_items or payload.get("smart_import_active")) else []
        if pending_issues and draft.status == "TRANSFERRED":
            return JsonResponse({"ok":False,"message":"Siparişe aktarılmış föy eksik alanlarla kaydedilemez."},status=400)
        validation_error = _validate_customer_base_price_rows(customer, raw_items)
        if validation_error and not pending_issues:
            return JsonResponse({"ok":False,"message":validation_error},status=400)
        rate=max(Decimal("0"),min(Decimal("100"),_decimal(payload.get("discount_rate"),"0"))); amount=max(Decimal("0"),_decimal(payload.get("discount_amount"),"0")); vat_rate=max(Decimal("0"),min(Decimal("100"),_decimal(payload.get("vat_rate"),"0"))); previous_balance=max(Decimal("0"),_decimal(payload.get("previous_balance"),"0")); create_rows=[]
        for item in ([] if pending_issues else raw_items):
            code=str(item.get("urun_kodu") or "").strip(); card=ProductCard.objects.select_related("urun").filter(urun__kod__iexact=code).first() if code else None
            if not card: continue
            price=max(Decimal("0"),_decimal(item.get("anlasilan_fiyat"),"0"))
            for row in item.get("satirlar") or []:
                try: qty=max(1,int(row.get("adet") or 1))
                except (TypeError,ValueError): qty=1
                for size in row.get("bedenler") or []: create_rows.append(ShowroomDraftItem(draft=draft,product_card=card,color=str(row.get("renk") or "")[:120],size=str(size or "")[:120],description=str(row.get("aciklama") or "")[:500],quantity=qty,unit_price=price))
        if not create_rows and not pending_issues: return JsonResponse({"ok":False,"message":"Geçerli ürün satırı bulunamadı."},status=400)
        payment_rows=_build_payment_rows(draft,raw_payments)
        payment_error=_validate_historical_payments(draft,payment_rows)
        if payment_error: return JsonResponse({"ok":False,"message":payment_error},status=400)
        if draft.cari_receipts.exists() and draft.customer_id != getattr(customer,"pk",None):
            return JsonResponse({"ok":False,"message":"Cari tahsilat bulunan föyün müşterisi değiştirilemez."},status=400)

        from core.business_history_operations import folio_snapshot, record_folio_snapshot
        audit_before = folio_snapshot(draft)

        # Siparişe aktarılmış föylerde bağlantıları item silinmeden önce sakla.
        existing_links = list(
            ShowroomOrderLink.objects.filter(draft=draft)
            .select_related("order")
            .order_by("id")
        ) if draft.status == "TRANSFERRED" else []

        if "invoice_shipment_release_on" in payload and release_on != draft.invoice_shipment_release_on:
            linked_ids = ShowroomOrderLink.objects.filter(draft=draft, order_id__isnull=False).values("order_id")
            locked_ids = list(Order.objects.select_for_update().filter(pk__in=linked_ids).order_by("pk").values_list("pk", flat=True))
            linked_orders = Order.objects.filter(pk__in=locked_ids)
            if release_on and release_on > timezone.localdate():
                already_sent = OrderEvent.objects.filter(order_id__in=locked_ids, event_type="stage").filter(
                    Q(stage="sevkiyat_durum", value__in=("gonderildi", "tekrar_gonderildi", "tekrar_sevk"))
                    | Q(stage="konsinye_durum", value="verildi")
                ).exists()
                if already_sent or linked_orders.filter(
                    Q(sevkiyat_durum="gonderildi") | Q(sevkiyat_tarihi__isnull=False)
                    | Q(invoice_line__isnull=False) | Q(standalone_invoice_line__isnull=False)
                ).exists():
                    return JsonResponse({"ok": False, "message": "Faturaya aktarılmış veya sevk edilmiş siparişler için geriye dönük kilit konulamaz."}, status=409)
            linked_orders.update(invoice_shipment_release_on=release_on)
            draft.invoice_shipment_release_on = release_on
        draft.customer=customer; draft.order_taken_by=order_taken_by; draft.delivery_date=delivery_date; draft.order_type=order_type if order_type in dict(Order.SIPARIS_TIPLERI) else "SERI"; draft.pricing_operations=pricing_operations; draft.folio_adjustment_target=folio_adjustment_target; draft.discount_rate=rate; draft.overall_discount_amount=amount; draft.vat_rate=vat_rate; draft.previous_balance=previous_balance; draft.import_pending_items=raw_items if pending_issues else []; draft.save(update_fields=["customer","order_taken_by","delivery_date","invoice_shipment_release_on","order_type","pricing_operations","folio_adjustment_target","discount_rate","overall_discount_amount","vat_rate","previous_balance","import_pending_items","updated_at"]); draft.items.all().delete();
        if create_rows: ShowroomDraftItem.objects.bulk_create(create_rows)
        _replace_promises(draft,payment_rows)
        record_folio_snapshot(draft, audit_before)

        # Föy daha önce siparişe dönüştüyse yeni satırları mevcut siparişlerle yeniden bağla
        # ve sevk edilmemiş siparişlerin fiyat/KDV bilgisini güncelle.
        if draft.status == "TRANSFERRED" and existing_links:
            from collections import defaultdict
            from .showroom_transfer_views import _draft_rows, _transfer_pricing

            new_items = list(
                draft.items.select_related("product_card__urun").order_by("id")
            )
            item_groups = defaultdict(list)
            for item_obj in new_items:
                key = (
                    item_obj.product_card.urun.kod,
                    item_obj.color or "",
                    item_obj.size or "",
                )
                for _ in range(max(1, int(item_obj.quantity or 1))):
                    item_groups[key].append(item_obj)

            link_groups = defaultdict(list)
            for link in existing_links:
                if not link.order:
                    continue
                key = (
                    link.order.urun_kodu or "",
                    link.order.renk or "",
                    link.order.beden or "",
                )
                link_groups[key].append(link)

            # Mevcut siparişleri, güncel Föydeki aynı ürün/renk/beden birimlerine
            # mümkün olduğu kadar yeniden bağla. Adet artırılmışsa eski siparişler ilk
            # birimlerle eşleşir; fazlalıklar yeni sipariş olarak kalır.
            for key, links in link_groups.items():
                items_for_key = item_groups.get(key, [])
                for link, item_obj in zip(links, items_for_key):
                    if link.draft_item_id != item_obj.id:
                        link.draft_item_id = item_obj.id
                        link.save(update_fields=["draft_item"])

            priced_rows, _, vat_rate_for_order = _transfer_pricing(draft, _draft_rows(draft)[0])
            price_queues = defaultdict(list)
            for row in priced_rows:
                key = (
                    row["urun_kodu"] or "",
                    row["renk"] or "",
                    row["beden"] or "",
                )
                price_queues[key].extend(row.get("_allocated_prices", []))

            for key, links in link_groups.items():
                prices = price_queues.get(key, [])
                if len(prices) < len(links):
                    continue
                for link, final_price in zip(links, prices):
                    order = link.order
                    if not order:
                        continue
                    changed = []
                    proposed_price = Decimal(final_price).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
                    final_price = proposed_price if proposed_price > 0 else None
                    if order.satis_fiyati != final_price:
                        order.satis_fiyati = final_price
                        changed.append("satis_fiyati")
                    if Decimal(order.vat_rate or 0) != Decimal(vat_rate_for_order or 0):
                        order.vat_rate = vat_rate_for_order
                        changed.append("vat_rate")
                    if changed:
                        from product_cards.invoice_models import CustomerInvoiceDebit
                        if CustomerInvoiceDebit.objects.filter(active=True,draft__lines__order_id=order.pk).exists() or CustomerInvoiceDebit.objects.filter(active=True,standalone__lines__order_id=order.pk).exists():
                            transaction.set_rollback(True)
                            return JsonResponse({"ok":False,"message":"Cariye kayıtlı faturaya bağlı siparişin fiyatı değiştirilemez. Önce cari kaydı geri alın."},status=409)
                        order.save(update_fields=changed + ["last_updated"])
                    if final_price is None:
                        # The post_save financial signal already records price as unknown.
                        continue

                    # Föy düzeltmesi satış bilgisidir. Sipariş sevk edilmiş olsa bile
                    # satış fiyatını düzelt; sevkiyat anındaki maliyet snapshot'ına dokunma.
                    try:
                        snap = order.financial_snapshot
                    except Exception:
                        snap = None
                    if snap is not None:
                        sale_tl = (
                            final_price * Decimal(snap.usd_try)
                            if (order.para_birimi or "TRY") == "USD" and snap.usd_try
                            else final_price
                        )
                        profit = (
                            sale_tl - Decimal(snap.maliyet_tl)
                            if snap.maliyet_tl is not None
                            else None
                        )
                        profit_rate = (
                            profit / sale_tl * Decimal("100")
                            if profit is not None and sale_tl
                            else None
                        )
                        snap.satis_fiyati = final_price
                        snap.satis_para_birimi = order.para_birimi or "TRY"
                        snap.satis_tl = sale_tl.quantize(Decimal("0.01"))
                        snap.beklenen_kar_tl = profit.quantize(Decimal("0.01")) if profit is not None else None
                        snap.beklenen_kar_orani = profit_rate.quantize(Decimal("0.01")) if profit_rate is not None else None
                        snap.save(update_fields=[
                            "satis_fiyati","satis_para_birimi","satis_tl",
                            "beklenen_kar_tl","beklenen_kar_orani",
                        ])

                    try:
                        shipment = order.shipment_financial_snapshot
                    except Exception:
                        shipment = None
                    if shipment is not None:
                        from .shipment_fx import shipment_sale_to_try
                        shipment_sale_tl = shipment_sale_to_try(shipment, final_price, order.para_birimi)
                        shipment_profit = (
                            shipment_sale_tl - Decimal(shipment.toplam_maliyet_tl)
                            if shipment_sale_tl is not None and shipment.toplam_maliyet_tl is not None
                            else None
                        )
                        shipment_profit_rate = (
                            shipment_profit / shipment_sale_tl * Decimal("100")
                            if shipment_profit is not None and shipment_sale_tl
                            else None
                        )
                        shipment.satis_fiyati = final_price
                        shipment.satis_para_birimi = order.para_birimi or "TRY"
                        shipment.satis_tl = shipment_sale_tl
                        shipment.gerceklesen_kar_tl = shipment_profit.quantize(Decimal("0.01")) if shipment_profit is not None else None
                        shipment.gerceklesen_kar_orani = shipment_profit_rate.quantize(Decimal("0.01")) if shipment_profit_rate is not None else None
                        shipment.save(update_fields=[
                            "satis_fiyati","satis_para_birimi","satis_tl",
                            "gerceklesen_kar_tl","gerceklesen_kar_orani",
                        ])

        dates_synced = _sync_linked_order_delivery_dates(
            draft, old_delivery_date, delivery_date, request.user.get_username()
        )

    if draft.status in {"APPROVED", "TRANSFERRED"}:
        transaction.on_commit(lambda: queue_folio_drive_sync(draft.id))
    if pending_issues:
        message = "Onaylanan föy kaydedildi. " if draft.status == "APPROVED" else "Taslak kaydedildi. "
        message += f"{len(pending_issues)} kontrol konusu kaldı: " + " ".join(pending_issues[:3])
    else:
        message = (
            "Föy güncellendi; sipariş oluşturma kontrolü açıldı."
            if draft.status == "APPROVED" else "Föy güncellendi; kontrol tamamlandı."
        )
    if dates_synced:
        message += f" {dates_synced} bağlı siparişin teslim tarihi güncellendi."
    return JsonResponse({
        "ok": True,
        "requires_review": bool(pending_issues),
        "review_count": len(pending_issues),
        "review_issues": pending_issues[:12],
        "delivery_dates_synced": dates_synced,
        "message": message,
    })

