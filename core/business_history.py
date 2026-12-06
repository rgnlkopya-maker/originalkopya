from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal

from django.apps import apps
from django.db import transaction
from django.db.models.signals import post_save, pre_delete, pre_save

from .audit_middleware import _should_log
from .business_history_models import BusinessChange

_scope = ContextVar("business_history_scope", default=None)

# Only business fields explicitly listed here are recorded. Never copy POST data,
# credentials, personal contact details, free-form notes or media URLs.
SPECS = {
    "Order": ("Sipariş", {
        "siparis_numarasi": "Sipariş no", "musteri_id": "Müşteri",
        "musteri_referans": "Müşteri referansı", "siparis_tarihi": "Sipariş tarihi",
        "siparis_tipi": "Sipariş tipi", "urun_kodu": "Ürün kodu", "urun_tipi": "Ürün tipi",
        "adet": "Adet", "renk": "Renk", "beden": "Beden", "teslim_tarihi": "Teslim tarihi",
        "satis_fiyati": "Satış fiyatı",
        "para_birimi": "Para birimi", "vat_rate": "KDV oranı",
        "maliyet_uygulanan": "Uygulanan maliyet", "maliyet_para_birimi": "Maliyet para birimi",
        "maliyet_override": "Nihai maliyet", "ekstra_maliyet": "Ek maliyet",
        "maliyet_indirimi": "Maliyet indirimi", "is_active": "Sipariş durumu",
        "aciklama": "Sipariş açıklaması", "resim": "Ana sipariş görseli",
    }),
    "Musteri": ("Müşteri", {"ad": "Müşteri adı", "aktif": "Müşteri durumu"}),
    "ShowroomPayment": ("Föy tahsilatı / ödeme sözü", {
        "entry_type": "Kayıt türü", "amount": "Tutar", "payment_date": "Tahsilat tarihi",
        "due_date": "Vade tarihi", "method": "Ödeme şekli", "note": "Tahsilat notu",
    }),
    "CashEntry": ("Kasa hareketi", {
        "cashbook": "Kasa", "date": "İşlem tarihi", "direction": "Hareket yönü",
        "amount": "Tutar", "currency": "Para birimi", "description": "Açıklama",
    }),
    "NegotiableInstrument": ("Çek / senet", {
        "kind": "Evrak türü", "direction": "Hareket yönü", "document_number": "Evrak numarası",
        "amount": "Tutar", "currency": "Para birimi", "issue_date": "Düzenleme tarihi",
        "transaction_date": "İşlem tarihi", "given_date": "Verilme tarihi",
        "due_date": "Vade tarihi", "status": "Evrak durumu",
        "received_from": "Alınan taraf", "given_to": "Verilen taraf", "note": "Evrak notu",
    }),
    "OrderEvent": ("Üretim geçmişi kaydı", {
        "stage": "Aşama", "value": "İşlem", "adet": "Adet", "parca": "Parça",
        "aciklama": "Açıklama",
    }),
    "OrderImage": ("Sipariş görseli", {}),
    "OrderVideo": ("Sipariş videosu", {}),
}
_PRIVATE_FIELDS = {"aciklama", "description", "note", "resim"}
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
        context = {"actor": _actor(real), "preview_actor": preview}
        token = _scope.set(context)
        try:
            with transaction.atomic():
                response = self.get_response(request)
                if response.status_code >= 400 and context.get("saved"):
                    transaction.set_rollback(True)
                return response
        finally:
            _scope.reset(token)


def _locked(sender, instance, using):
    if instance.pk is None:
        return None
    # No cross-database writes: the audit entry and the business record must commit together.
    return sender._base_manager.using(using).select_for_update().filter(pk=instance.pk).first()


def _before_save(sender, instance, using, raw=False, **kwargs):
    if _scope.get() is not None and using == "default" and not raw:
        instance._business_previous = _locked(sender, instance, using)


def _display(instance, field, value, reveal=True):
    if value is None or value == "" or value == []:
        return "Boş"
    if field in _PRIVATE_FIELDS:
        return "Dolu" if reveal else "İçeriği kaydedilmedi"
    if field == "stage":
        return _STAGE.get(str(value), "Diğer aşama")
    if field == "value" and instance.__class__.__name__ == "OrderEvent":
        return _VALUE.get(str(value), "Diğer üretim işlemi")
    if field == "musteri_id":
        name = apps.get_model("core", "Musteri")._base_manager.filter(pk=value).values_list("ad", flat=True).first()
        return str(name or f"Müşteri #{value}")[:200]
    if type(value) is bool:
        return "Aktif" if value else "Pasif"
    if isinstance(value, (datetime, date)):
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


def _write(action, obj, fields, using):
    context = _scope.get()
    ref, label = _label(obj)
    BusinessChange.objects.using(using).create(
        actor=context["actor"], preview_actor=context["preview_actor"],
        category=SPECS[obj.__class__.__name__][0], record_ref=str(ref)[:200],
        record_label=label[:220], action=action, fields=fields,
    )
    context["saved"] = True


def _details(obj, existing=False):
    return [
        {"label": label, "after": _display(obj, field, getattr(obj, field), reveal=not existing)}
        for field, label in SPECS[obj.__class__.__name__][1].items()
        if field not in _PRIVATE_FIELDS and getattr(obj, field) not in (None, "", [])
    ]


def _after_save(sender, instance, using, raw=False, created=False, **kwargs):
    if _scope.get() is None or using != "default" or raw:
        return
    old = getattr(instance, "_business_previous", None)
    obj = sender._base_manager.using(using).get(pk=instance.pk)
    if created:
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
        if field in _PRIVATE_FIELDS:
            fields.append({"label": label, "private": True})
        else:
            fields.append({"label": label, "before": _display(old, field, before),
                           "after": _display(obj, field, after)})
    if fields:
        _write("edited", obj, fields, using)


def _before_delete(sender, instance, using, origin=None, **kwargs):
    if _scope.get() is None or using != "default":
        return
    # A parent delete already has its own entry. Don't make cascade removals look
    # like separately requested deletes or repeat an entry for each media file.
    root = getattr(origin, "model", type(origin))
    if origin is not None and root is not sender:
        return
    obj = _locked(sender, instance, using)
    if obj is not None:
        _write("deleted", obj, _details(obj, existing=True), using)


def connect_history_signals():
    from product_cards.payment_models import ShowroomPayment

    for name in SPECS:
        sender = ShowroomPayment if name == "ShowroomPayment" else apps.get_model("core", name)
        for signal, receiver in ((pre_save, _before_save), (post_save, _after_save),
                                 (pre_delete, _before_delete)):
            signal.connect(receiver, sender=sender, weak=False,
                           dispatch_uid=f"moli_history.{name}.{receiver.__name__}")
