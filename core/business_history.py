from contextvars import ContextVar
from uuid import uuid4
from datetime import date, datetime
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from django.db.models.signals import m2m_changed, post_save, pre_delete, pre_save

from .audit_middleware import _should_log
from .business_history_models import BusinessChange
from . import business_history_extra as extra
from . import business_history_operations as ops

_scope = ContextVar("business_history_scope", default=None)

# Only business fields explicitly listed here are recorded. Never copy POST data,
# credentials, personal contact details, free-form notes or media URLs.
SPECS = {
    "Order": ("Sipariş", {
        "siparis_numarasi": "Sipariş no", "musteri_id": "Müşteri",
        "musteri_referans": "Müşteri referansı", "siparis_tarihi": "Sipariş tarihi",
        "invoice_shipment_release_on": "Sevkiyat / fatura serbest bırakma tarihi",
        "siparis_tipi": "Sipariş tipi", "urun_kodu": "Ürün kodu", "urun_tipi": "Ürün tipi",
        "adet": "Adet", "renk": "Renk", "beden": "Beden", "teslim_tarihi": "Teslim tarihi",
        "satis_fiyati": "Satış fiyatı",
        "para_birimi": "Para birimi", "vat_rate": "KDV oranı",
        "maliyet_uygulanan": "Uygulanan maliyet", "maliyet_para_birimi": "Maliyet para birimi",
        "maliyet_override": "Nihai maliyet", "ekstra_maliyet": "Ek maliyet",
        "maliyet_indirimi": "Maliyet indirimi", "is_active": "Sipariş durumu",
        "aciklama": "Sipariş açıklaması", "resim": "Ana sipariş görseli",
    }),
    "Musteri": ("Müşteri", {"ad": "Müşteri adı", "aktif": "Müşteri durumu", "currency": "Para birimi"}),
    "ShowroomPayment": ("Föy tahsilatı / ödeme sözü", {
        "entry_type": "Kayıt türü", "amount": "Tutar", "payment_date": "Tahsilat tarihi",
        "due_date": "Vade tarihi", "method": "Ödeme şekli", "note": "Tahsilat notu",
    }),
    "CashEntry": ("Kasa hareketi", {
        "cashbook": "Kasa", "date": "İşlem tarihi", "direction": "Hareket yönü",
        "amount": "Tutar", "currency": "Para birimi", "description": "Açıklama",
        "customer_id": "Müşteri", "supplier_id": "Tedarikçi", "voided_at": "Geri alınma zamanı",
    }),
    "NegotiableInstrument": ("Çek / senet", {
        "kind": "Evrak türü", "direction": "Hareket yönü", "document_number": "Evrak numarası",
        "amount": "Tutar", "currency": "Para birimi", "issue_date": "Düzenleme tarihi",
        "transaction_date": "İşlem tarihi", "given_date": "Verilme tarihi",
        "due_date": "Vade tarihi", "status": "Evrak durumu",
        "received_from": "Alınan taraf", "given_to": "Verilen taraf", "note": "Evrak notu",
        "customer_id": "Bağlı müşteri", "supplier_id": "Bağlı tedarikçi", "credited_to_customer": "Müşteri carisine işlendi", "paid_date": "Ödeme tarihi", "issuer_name": "Keşideci / borçlu", "bank": "Banka", "branch": "Şube",
    }),
    "OrderEvent": ("Üretim geçmişi kaydı", {
        "stage": "Aşama", "value": "İşlem", "adet": "Adet", "parca": "Parça",
        "gorev": "Görev", "fasoncu_id": "Fasoncu", "nakisci_id": "Nakışçı",
        "aciklama": "Açıklama",
    }),
    "OrderImage": ("Sipariş görseli", {}),
    "OrderVideo": ("Sipariş videosu", {}),
}
SPECS.update({name: (category, fields) for name, (_, category, fields) in extra.SPECS.items()})
_PRIVATE_FIELDS = {"aciklama", "description", "note", "notes", "notlar", "resim", "image_url", "password"}
_STAGE = {
    "kesim_durum": "Kesim", "dikim_durum": "Dikim", "susleme_durum": "Süsleme",
    "hazir_durum": "Hazır", "sevkiyat_durum": "Sevkiyat", "malzeme_durum": "Malzeme",
    "prova_durumu": "Prova", "perakende_teslim": "Perakende teslimatı",
    "nakis_durumu": "Nakış", "nakis_durum": "Nakış",
}
_VALUE = {
    "sira": "Sıraya alındı", "sirada": "Sıraya alındı", "siraya_alindi": "Sıraya alındı",
    "basladi": "Başladı", "bitti": "Bitti", "bekliyor": "Bekliyor",
    "beklemeye_alindi": "Beklemeye alındı", "tekrar_basladi": "Tekrar başladı",
    "gonderildi": "Sevk edildi", "iade_geldi": "İade geldi", "tadilata_geldi": "Tadilata geldi",
    "kargodan_geri_geldi": "Kargodan geri geldi", "yanlis_sevkiyat": "Yanlış sevkiyat",
    "teslim_edildi": "Teslim edildi", "verildi": "Verildi", "alindi": "Alındı",
    "dantel_ayrildi": "Dantel ayrıldı",
    **{f"{i}_hazir": f"{i}. provaya hazır" for i in range(1, 4)},
    **{f"{i}_yapildi": f"{i}. prova yapıldı" for i in range(1, 4)},
}


def can_view_history(request):
    user = getattr(request, "user", None)
    return (
        getattr(user, "is_authenticated", False) and not getattr(request, "is_user_preview", False)
        and user.groups.filter(name__in=("patron", "mudur")).exists()
    )


def _actor(user):
    return (user.get_username() or "")[:160]


class BusinessHistoryMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if not _should_log(request) or not request.user.is_authenticated:
            return self.get_response(request)
        real = getattr(request, "real_user", request.user)
        preview = _actor(request.user) if getattr(request, "is_user_preview", False) else ""
        context = {"actor": _actor(real), "preview_actor": preview, "request": request, "extra_ids": [], "operation_id": uuid4()}
        token = _scope.set(context)
        try:
            with transaction.atomic():
                response = self.get_response(request)
                if transaction.get_rollback():
                    return response  # A failed database operation already discards its audit rows.
                if response.status_code >= 400:
                    if context.get("saved"):
                        transaction.set_rollback(True)
                    elif context["extra_ids"]:
                        BusinessChange.objects.filter(pk__in=context["extra_ids"]).delete()
                else:
                    _finish_roles(context)
                return response
        finally:
            _scope.reset(token)


def _locked(sender, instance, using):
    if instance.pk is None:
        return None
    # No cross-database writes: the audit entry and the business record must commit together.
    return sender._base_manager.using(using).select_for_update().filter(pk=instance.pk).first()


def _before_save(sender, instance, using, raw=False, **kwargs):
    context = _scope.get()
    if context is not None and using == "default" and not raw and extra.eligible(sender.__name__, context):
        instance._business_previous = _locked(sender, instance, using)


def _display(instance, field, value, reveal=True):
    formatted = extra.format_value(instance, field, value)
    if formatted is not None:
        return formatted
    if value is None or value == "" or value == []:
        return "Boş"
    if field in _PRIVATE_FIELDS:
        return "Dolu" if reveal else "İçeriği kaydedilmedi"
    if instance.__class__.__name__ == "OrderEvent" and field in {"stage", "value"}:
        # Use the same known labels as the production-history buttons.
        from .services.sewing_rules import SEWING_SUBSTAGES, sewing_substage_label
        from .services.embellishment import EMBELLISHMENT_SUBSTAGES, embellishment_label
        from .services.order_status import STATUS_LABELS, status_label
        if field == "stage":
            return (SEWING_SUBSTAGES.get(value)
                    or (EMBELLISHMENT_SUBSTAGES[value][0] if value in EMBELLISHMENT_SUBSTAGES else None)
                    or _STAGE.get(value)
                    or (value.replace("_", " ").capitalize() if any(stage == value for stage, _ in STATUS_LABELS) else "Diğer aşama"))
        label = (sewing_substage_label(instance.stage, value, instance.aciklama)
                 or embellishment_label(instance.stage, value, instance.aciklama))
        if label:
            return label
        if (instance.stage, value) in STATUS_LABELS:
            return status_label(instance)
        return _VALUE.get(str(value), "Diğer üretim işlemi")
    if field == "musteri_id":
        name = apps.get_model("core", "Musteri")._base_manager.filter(pk=value).values_list("ad", flat=True).first()
        return str(name or f"Müşteri #{value}")[:200]
    if type(value) is bool:
        return "Aktif" if value else "Pasif"
    if isinstance(value, datetime):
        return extra.local_datetime(value)
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, list):
        return ", ".join(_iso_day(x) for x in value)[:500]
    if isinstance(value, Decimal):
        return format(value, "f").replace(".", ",")
    model_field = instance._meta.get_field(field)
    if model_field.choices:
        return str(dict(model_field.flatchoices).get(value, value))[:200]
    return str(value)[:200]


def _iso_day(value):
    try:
        return date.fromisoformat(str(value)).strftime("%d.%m.%Y")
    except ValueError:
        return "Belirtilmemiş tarih"


def _label(instance):
    kind = instance.__class__.__name__
    category = SPECS[kind][0]
    if kind in extra.SPECS:
        return extra.label_for(instance)
    if kind == "Order":
        ref = instance.siparis_numarasi or f"#{instance.pk}"
        return ref, f"{ref} numaralı sipariş"
    if kind == "Musteri":
        return f"#{instance.pk}", f"{instance.ad or 'Adsız müşteri'} müşteri kaydı"
    if kind == "ShowroomPayment":
        ref = f"Föy #{instance.draft_id}"
        return ref, f"{ref} tahsilat / ödeme sözü kaydı"
    if kind in {"OrderEvent", "OrderImage", "OrderVideo"}:
        ref = ""
        if not ref and instance.order_id:
            ref = apps.get_model("core", "Order")._base_manager.filter(pk=instance.order_id).values_list("siparis_numarasi", flat=True).first() or f"#{instance.order_id}"
        if ref:
            return ref, f"{ref} numaralı siparişin {category.lower()}"
    return f"#{instance.pk}", f"{category} #{instance.pk}"


def _write(action, obj, fields, using, label_override=None, category_override=None):
    context = _scope.get()
    ref, label = label_override or _label(obj)
    target_model, target_id = ops.target_for(obj)
    row = BusinessChange.objects.using(using).create(
        actor=context["actor"], preview_actor=context["preview_actor"],
        category=category_override or SPECS[obj.__class__.__name__][0], record_ref=str(ref)[:200],
        record_label=label[:220], action=action, fields=fields,
        operation_id=context["operation_id"], target_model=target_model, target_id=target_id,
    )
    if type(obj).__name__ in extra.SPECS:
        context["extra_ids"].append(row.pk)
    else:
        context["saved"] = True


def _details(obj, existing=False):
    fields = [
        {"label": label, "after": _display(obj, field, getattr(obj, field), reveal=not existing)}
        for field, label in SPECS[obj.__class__.__name__][1].items()
        if field not in _PRIVATE_FIELDS and getattr(obj, field) not in (None, "", [])
    ]
    if type(obj).__name__ == "CashEntry":
        signed = Decimal(0) if obj.voided_at else obj.amount if obj.direction == "IN" else -obj.amount
        fields.append({"label": "Kasa hareketinin net etkisi", "after": f"{_display(obj, 'amount', signed)} {obj.currency}"})
    if type(obj).__name__ == "SalaryTransaction" and obj.method == "cash":
        signed = Decimal("0") if obj.voided_at else -obj.amount
        fields.append({"label": "Toplam kasa hareketinin net etkisi", "after": f"{_display(obj, 'amount', signed)} TL"})
    return fields


def _finish_roles(context):
    model = apps.get_model(extra.SPECS["User"][0])
    for pk, before in context.get("roles", {}).items():
        user = model._base_manager.filter(pk=pk).first()
        if user is None:
            continue
        after = extra.role_names(user)
        if before != after:
            _write("edited", user, [{"label": "Rol", "before": before, "after": after}], "default")


def record_deleted_folio(draft):
    """Record a user-requested deletion, not automatic empty-editor cleanup."""
    if _scope.get() is not None:
        _write("deleted", draft, _details(draft, existing=True), "default")


def record_folio_order_batch(draft, created, remaining):
    """A transfer can span several requests; log each committed, nonempty batch."""
    if _scope.get() is None or created <= 0:
        return
    ref, _ = extra.label_for(draft)
    _write("added", draft, [
        {"label": "Bu işlemde oluşturulan sipariş", "after": str(created)},
        {"label": "Föyden toplam oluşturulan sipariş", "after": str(draft.order_links.count())},
        {"label": "Föyde aktarılmayı bekleyen sipariş", "after": str(remaining)},
    ], "default", (ref, f"{ref} için {created} siparişlik oluşturma kaydı"))


def update_product_cost_active(queryset, active):
    if _scope.get() is None or queryset.db != "default":
        return queryset.update(is_active=active)
    with transaction.atomic():
        changed = list(queryset.exclude(is_active=active).select_for_update().order_by("pk"))
        count = queryset.update(is_active=active)
        for cost in changed:
            _write("edited", cost, [{"label": "Durum",
                "before": "Aktif" if cost.is_active else "Pasif", "after": "Aktif" if active else "Pasif"}], "default")
        return count


def update_shipment_plan_dates(queryset, planned_date):
    """Preserve the bulk invoice update and also record each date that really moved."""
    if _scope.get() is None or queryset.db != "default":
        return queryset.update(planned_date=planned_date)
    with transaction.atomic():
        changed = list(queryset.exclude(planned_date=planned_date).select_related("order")
                       .select_for_update(of=("self",)).order_by("pk"))
        count = queryset.update(planned_date=planned_date)
        for plan in changed:
            _write("edited", plan, [{
                "label": "Planlanan gün",
                "before": _display(plan, "planned_date", plan.planned_date),
                "after": _display(plan, "planned_date", planned_date),
            }], "default")
        return count


def record_purchase_invoice_lines(rows):
    if _scope.get() is not None:
        for line in rows:
            _write("added", line, _details(line), "default")


def _extra_after_save(kind, obj, old, using, created, context):
    if kind == "ShowroomDraft":
        if extra.route(context) in {"showroom_edit_save", "showroom_draft_autosave", "showroom_draft_discount_save"} and not created:
            return False  # Explicit saved folio header edits use real old/new fields.
        if not created and old is not None and old.status != obj.status and (
            obj.status == "APPROVED" or obj.status == "PENDING" and old.status in {"APPROVED", "TRANSFERRED"}
        ):
            fields = [{"label": "Föy durumu", "before": old.get_status_display(), "after": obj.get_status_display()}]
            # Moli's combined cash source includes confirmed CASH collections only.
            from django.db.models import Sum
            confirmed = {"APPROVED", "TRANSFERRED"}
            if (old.status in confirmed) != (obj.status in confirmed):
                amount = obj.payments.filter(entry_type="COLLECTION", method="CASH",
                    payment_date__isnull=False, amount__gt=0).aggregate(total=Sum("amount"))["total"]
                if amount:
                    previous = amount if old.status in confirmed else Decimal("0")
                    current = amount if obj.status in confirmed else Decimal("0")
                    fields.append({"label": "Toplam kasa tahsilatı",
                        "before": f"{_display(obj, 'previous_balance', previous)} {obj.currency}",
                        "after": f"{_display(obj, 'previous_balance', current)} {obj.currency}"})
            _write("edited", obj, fields, using)
        return True
    if kind in extra.TRANSFERS:
        # Only a confirmed transition from an actual send endpoint; never an attempt,
        # a manual accounting marker, or a reporting page that refreshed status.
        if obj.status == "SENT" and (old is None or old.status != "SENT"):
            platform = extra.TRANSFERS[kind] or obj.get_platform_display()
            ref, label = extra.label_for(obj.invoice)
            invoice_caption = label.removesuffix(" kaydı")
            _write("added", obj, [{"label": "Sonuç", "after": "Aktarıldı"}], using,
                   (ref, f"{invoice_caption} için {platform} aktarım kaydı"))
        return True
    if kind == "InstrumentMovement":
        if created and obj.action in extra.BOOKKEEPING:
            _write("added", obj, [{"label": "İşlem", "after": extra.BOOKKEEPING[obj.action]}], using)
        return True
    if kind in {"InvoiceLine", "StandaloneInvoiceLine"} and not obj.order_id:
        return True
    if kind == "AttendanceRecord" and created and not obj.check_in and not obj.check_out and obj.status == "worked":
        # The edit endpoint creates a placeholder before saving the requested times.
        return True
    if created and kind in {"UserAccess", "UserProfile", "ProductCard", "SalaryProfile", "SalaryPeriod", "PriceListSettings"}:
        return True  # Default rows are provisioned while opening certain screens.
    if kind == "UserAccess":
        fields = extra.permission_changes(old, obj) if old is not None else []
        if fields:
            _write("edited", obj, fields, using)
        return True
    if kind == "MaterialStockMovement":
        if created and extra.route(context) == "inventory_cancel_material_movement":
            # This is the compensating movement, not a second manual stock entry.
            match = context["request"].resolver_match
            original = match.kwargs.get("movement_id")
            ref = f"Stok hareketi #{original or obj.pk}"
            _, label = extra.label_for(obj)
            _write("added", obj, [{"label": "İşlem", "after": "Stok hareketi iptal edildi"}] +
                   [field for field in _details(obj) if field["label"] != "İşlem"], using,
                   (ref, f"{label} için iptal kaydı"))
            return True
        if not created:
            return True  # Reversal is recorded once, from its compensating movement.
    return False


def _after_save(sender, instance, using, raw=False, created=False, **kwargs):
    context = _scope.get()
    kind = sender.__name__
    if context is None or using != "default" or raw or not extra.eligible(kind, context):
        return
    old = getattr(instance, "_business_previous", None)
    obj = sender._base_manager.using(using).get(pk=instance.pk)
    if kind in extra.SPECS and _extra_after_save(kind, obj, old, using, created, context):
        return
    if created:
        if kind == "OrderEvent" and ops.is_finance_event(obj):
            ops.write_finance_event("added", obj)
            return
        # Order edits already produce separate technical OrderEvent rows. Skip
        # those duplicates, but keep real production events and retail milestones.
        if sender.__name__ == "OrderEvent" and obj.event_type != "stage" and obj.stage not in {"prova_durumu", "perakende_teslim"}:
            return
        _write("added", obj, _details(obj), using)
        return
    if old is None:
        return
    fields = []
    for field, label in SPECS[sender.__name__][1].items():
        before, after = getattr(old, field), getattr(obj, field)
        if before == after:
            continue
        if field == "password" and extra.route(context) not in {"user_management", "employee_detail", "auth_user_change", "auth_user_password_change"}:
            continue
        if field in _PRIVATE_FIELDS:
            fields.append({"label": label, "private": True})
        else:
            fields.append({"label": label, "before": _display(old, field, before),
                           "after": _display(obj, field, after)})
    if fields:
        if kind == "SalaryTransaction" and old.voided_at != obj.voided_at:
            for field, label in (("amount", "Tutar (TL)"), ("method", "Ödeme şekli"), ("paid_on", "Ödeme tarihi")):
                fields.append({"label": label, "before": _display(old, field, getattr(old, field)), "after": _display(obj, field, getattr(obj, field))})
            if obj.method == "cash":
                before_cash = Decimal("0") if old.voided_at else -old.amount
                after_cash = Decimal("0") if obj.voided_at else -obj.amount
                fields.append({"label": "Toplam kasa hareketinin net etkisi", "before": f"{_display(old, 'amount', before_cash)} TL",
                    "after": f"{_display(obj, 'amount', after_cash)} TL"})
        _write("edited", obj, fields, using)


def _before_delete(sender, instance, using, origin=None, **kwargs):
    context = _scope.get()
    if context is None or using != "default" or not extra.eligible(sender.__name__, context):
        return
    kind = sender.__name__
    if ops.skip_replacement_signal(kind, context):
        return  # Explicit sibling snapshot handles replacement without false deletions.
    if sender.__name__ == "ShowroomDraft":
        return  # Explicit deletes are handled by the folio action, not by editor cleanup.
    if sender.__name__ in {"InvoiceLine", "StandaloneInvoiceLine"} and not instance.order_id:
        return
    # A parent delete already has its own entry. Don't make cascade removals look
    # like separately requested deletes or repeat an entry for each media file.
    root = getattr(origin, "model", type(origin))
    if origin is not None and root is not sender:
        return
    obj = _locked(sender, instance, using)
    if obj is not None:
        if kind == "OrderEvent" and ops.is_finance_event(obj):
            ops.write_finance_event("deleted", obj)
        else:
            _write("deleted", obj, _details(obj, existing=True), using)


def connect_history_signals():
    from product_cards.payment_models import ShowroomPayment

    for name in SPECS:
        if name in extra.SPECS:
            sender = apps.get_model(extra.SPECS[name][0])
        elif name == "ShowroomPayment":
            sender = ShowroomPayment
        else:
            sender = apps.get_model("core", name)
        for signal, receiver in ((pre_save, _before_save), (post_save, _after_save),
                                 (pre_delete, _before_delete)):
            signal.connect(receiver, sender=sender, weak=False,
                           dispatch_uid=f"moli_history.{name}.{receiver.__name__}")

    user_model = apps.get_model(extra.SPECS["User"][0])
    m2m_changed.connect(extra.role_change_pending, sender=user_model.groups.through, weak=False,
                        dispatch_uid="business_history.user_roles")
