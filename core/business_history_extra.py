"""Allowlisted business changes; never copy request bodies or credentials."""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.apps import apps
from django.conf import settings
from django.utils import timezone

from app_settings.permission_registry import FEATURE_GROUPS

SPECS = {
    "ShowroomDraft": ("product_cards.ShowroomDraft", "Sipariş föyü", {"status": "Föy durumu"}),
    "ShipmentPlan": ("planning.ShipmentPlan", "Sevkiyat planı", {"planned_date": "Planlanan gün"}),
    "User": (settings.AUTH_USER_MODEL, "Personel hesabı", {
        "username": "Kullanıcı adı", "is_active": "Hesap durumu",
        "is_staff": "Yönetim paneli erişimi", "is_superuser": "Tam yönetim yetkisi",
        "password": "Giriş şifresi",
    }),
    "UserProfile": ("core.UserProfile", "Personel görevi ve erişimi", {
        "gorev": "Görev", "system_frozen": "Erişim kilidi",
    }),
    "UserAccess": ("app_settings.UserAccess", "Personel yetkisi", {
        "feature_permissions": "Yetkiler", "data_scope": "Veri kapsamı",
    }),
    "AttendanceRecord": ("attendance.AttendanceRecord", "Puantaj düzeltmesi", {
        "status": "Gün durumu", "check_in": "Giriş saati", "check_out": "Çıkış saati",
    }),
    "AttendanceDevice": ("attendance.AttendanceDevice", "Personel cihazı", {"status": "Onay durumu"}),
    "InvoiceDraft": ("product_cards.InvoiceDraft", "Fatura taslağı", {
        "invoice_date": "Fatura tarihi", "due_date": "Vade tarihi", "status": "Fatura durumu",
        "official_number": "Resmî fatura numarası", "bizimhesap_display_status": "BizimHesap liste durumu",
        "parasut_display_status": "Paraşüt liste durumu",
    }),
    "StandaloneInvoice": ("product_cards.StandaloneInvoice", "Manuel fatura / proforma", {
        "invoice_date": "Fatura tarihi", "due_date": "Vade tarihi",
        "official_number": "Resmî fatura numarası", "bizimhesap_display_status": "BizimHesap liste durumu",
        "parasut_display_status": "Paraşüt liste durumu",
    }),
    "InvoiceLine": ("product_cards.InvoiceLine", "Fatura sipariş bağlantısı", {}),
    "StandaloneInvoiceLine": ("product_cards.StandaloneInvoiceLine", "Fatura sipariş bağlantısı", {}),
    "BizimHesapInvoiceTransfer": ("product_cards.BizimHesapInvoiceTransfer", "Fatura aktarımı", {}),
    "ParasutInvoiceTransfer": ("product_cards.ParasutInvoiceTransfer", "Fatura aktarımı", {}),
    "StandaloneInvoiceTransfer": ("product_cards.StandaloneInvoiceTransfer", "Fatura aktarımı", {}),
    "MaterialStockMovement": ("product_cards.MaterialStockMovement", "Malzeme stok hareketi", {
        "movement_type": "İşlem", "miktar": "Miktar", "renk": "Renk",
        "onceki_stok": "Önceki stok", "sonraki_stok": "Yeni stok",
    }),
    "ProductStockMovement": ("inventory.ProductStockMovement", "Ürün stok hareketi", {
        "movement_type": "İşlem", "quantity": "Adet", "previous_stock": "Önceki stok", "resulting_stock": "Yeni stok",
    }),
    "InstrumentMovement": ("core.InstrumentMovement", "Çek / senet muhasebe işareti", {}),
}
TRANSFERS = {
    "BizimHesapInvoiceTransfer": "BizimHesap",
    "ParasutInvoiceTransfer": "Paraşüt",
    "StandaloneInvoiceTransfer": None,
}
TRANSFER_ROUTES = {"invoice_bizimhesap_send", "invoice_parasut_send", "standalone_invoice_send"}
BOOKKEEPING = {
    "BH_IN_MARKED": "BizimHesap giriş işareti: işlendi",
    "BH_IN_UNMARKED": "BizimHesap giriş işareti: geri alındı",
    "BH_OUT_MARKED": "BizimHesap ciro / çıkış işareti: işlendi",
    "BH_OUT_UNMARKED": "BizimHesap ciro / çıkış işareti: geri alındı",
}
ROLE_LABELS = {"patron": "Patron", "mudur": "Müdür", "personel": "Personel"}
ZONE = ZoneInfo("Europe/Istanbul")


def route(context):
    return getattr(getattr(context["request"], "resolver_match", None), "url_name", None)


def eligible(kind, context):
    url = route(context)
    if kind == "ShowroomDraft":
        return url in {"showroom_draft_action", "showroom_toggle_approval"}
    if kind == "AttendanceRecord":
        return url == "attendance_edit_record"
    if kind == "AttendanceDevice":
        return url in {"attendance_approve_device", "attendance_reset_device"}
    if kind in TRANSFERS:
        return url in TRANSFER_ROUTES
    if kind == "User":
        return url not in {"login", "custom_login", "logout"}
    return True


def format_value(obj, field, value):
    if field in {"check_in", "check_out"} and isinstance(value, datetime):
        return timezone.localtime(value, ZONE).strftime("%d.%m.%Y %H:%M")
    if field == "system_frozen" and type(value) is bool:
        return "Donduruldu" if value else "Açık"
    if field in {"is_superuser", "is_staff"} and type(value) is bool:
        return "Var" if value else "Yok"
    if field.endswith("_display_status"):
        return {"": "Otomatik", "no": "İşlenmedi", "yes": "Elle işlendi",
                "api": "API ile aktarıldı", "skip": "Aktarılmayacak"}.get(value, "Diğer durum")
    return None


def permission_changes(old, obj):
    before = old.feature_permissions if isinstance(old.feature_permissions, dict) else {}
    after = obj.feature_permissions if isinstance(obj.feature_permissions, dict) else {}
    fields = []
    for section, features in FEATURE_GROUPS:
        for key, label, fallback in features:
            def effective(record, data):
                if key in data:
                    return bool(data[key])
                if fallback:
                    return bool(getattr(record, fallback, False))
                return key not in {"orders.invoice_transfer", "planning.edit_calendar"}
            was, now = effective(old, before), effective(obj, after)
            if was != now:
                fields.append({"label": f"{section}: {label}", "before": "Açık" if was else "Kapalı",
                               "after": "Açık" if now else "Kapalı"})
    for key, label in (("orders", "Görülebilen siparişler"), ("customers", "Görülebilen müşteriler")):
        def scope(record):
            raw = record.data_scope
            return "Yalnızca aktif olanlar" if isinstance(raw, dict) and raw.get(key) == "active_only" else "Tümü"
        if scope(old) != scope(obj):
            fields.append({"label": label, "before": scope(old), "after": scope(obj)})
    return fields


def label_for(obj):
    kind = type(obj).__name__
    if kind == "ShowroomDraft":
        ref = f"Föy #{obj.pk}"
        return ref, f"{ref} sipariş kaydı"
    if kind == "ShipmentPlan":
        ref = obj.order.siparis_numarasi or f"#{obj.order_id}"
        return ref, f"{ref} numaralı siparişin sevkiyat planı"
    if kind == "User":
        return f"Personel #{obj.pk}", f"{obj.username} adlı personel hesabı"
    if kind in {"AttendanceRecord", "AttendanceDevice", "UserAccess", "UserProfile"}:
        ref = f"Personel #{obj.user_id}"
        name = obj.user.get_username()
        if kind == "AttendanceRecord":
            return ref, f"{name} hesabının {obj.work_date:%d.%m.%Y} tarihli puantaj kaydı"
        subject = {"AttendanceDevice": "cihaz kaydı", "UserAccess": "yetkileri", "UserProfile": "görev ve erişim kaydı"}[kind]
        return ref, f"{name} hesabının {subject}"
    if kind in {"InvoiceDraft", "StandaloneInvoice"}:
        prefix = "Fatura taslağı" if kind == "InvoiceDraft" else ("Proforma" if obj.is_proforma else "Manuel fatura")
        ref = f"{prefix} #{obj.pk}"
        number = getattr(getattr(obj, "shared_number", None), "number", None)
        return ref, f"FT-{number} kaydı" if number is not None else f"{ref} kaydı"
    if kind in TRANSFERS or kind in {"InvoiceLine", "StandaloneInvoiceLine"}:
        ref, label = label_for(obj.invoice)
        invoice_caption = label.removesuffix(" kaydı")
        if kind in TRANSFERS:
            return ref, f"{invoice_caption} aktarım kaydı"
        order_ref = obj.order.siparis_numarasi or f"#{obj.order_id}"
        return ref, f"{invoice_caption} ile {order_ref} numaralı siparişin bağlantısı"
    if kind == "MaterialStockMovement":
        location = f" ({obj.warehouse.ad})" if obj.warehouse_id else ""
        return f"Stok hareketi #{obj.pk}", f"{obj.material.kod} {obj.material.ad}{location} stok hareketi"
    if kind == "ProductStockMovement":
        return f"Stok hareketi #{obj.pk}", f"{obj.product.kod} ({obj.warehouse.ad}) ürün stok hareketi"
    if kind == "InstrumentMovement":
        return f"Çek / senet #{obj.instrument_id}", f"#{obj.instrument_id} numaralı çek / senet muhasebe kaydı"
    return None


def role_change_pending(sender, instance, action, reverse, using, **kwargs):
    from .business_history import _scope

    context = _scope.get()
    if context is None or using != "default" or reverse or action not in {"pre_add", "pre_remove", "pre_clear"}:
        return
    roles = context.setdefault("roles", {})
    if instance.pk not in roles:
        model = apps.get_model(settings.AUTH_USER_MODEL)
        # Serialize account changes with other operations on the same account.
        if model._base_manager.select_for_update().filter(pk=instance.pk).first() is not None:
            roles[instance.pk] = role_names(instance)


def role_names(user):
    names = set(user.groups.values_list("name", flat=True))
    return ", ".join(ROLE_LABELS[role] for role in ROLE_LABELS if role in names) or "Rol yok"
