"""Allowlisted business changes; never copy request bodies or credentials."""
from datetime import datetime
from zoneinfo import ZoneInfo

from django.apps import apps
from django.conf import settings
from django.utils import timezone

from app_settings.permission_registry import FEATURE_GROUPS

SPECS = {
    "CustomerInvoiceDebit": ("product_cards.CustomerInvoiceDebit", "Müşteri cari kaydı", {"customer_id":"Müşteri","ft_number":"FT No","currency":"Para birimi","amount":"Tutar","active":"Cari kayıt aktif"}),
    "Supplier": ("suppliers.Supplier", "Tedarikçi", {"ad":"Tedarikçi adı","aktif":"Durum","currency":"Para birimi"}),
    "SupplierPurchase": ("suppliers.SupplierPurchase", "Mal alış hareketi", {
        "supplier_id":"Tedarikçi","material_code":"Malzeme kodu","material_name":"Malzeme adı","unit":"Birim",
        "date":"Alış tarihi","quantity":"Miktar","unit_price":"Birim fiyat","currency":"Para birimi","total":"Toplam",
    }),
    "PurchaseInvoice": ("suppliers.PurchaseInvoice", "Alış faturası", {
        "supplier_id":"Tedarikçi","number":"Fatura numarası","invoice_date":"Fatura tarihi",
        "due_date":"Vade","currency":"Para birimi","subtotal":"Ara toplam","vat":"KDV",
        "notes": "Not", "cari_posted":"Cari kayıt durumu","deleted_at":"Fatura durumu",
    }),
    "PurchaseInvoiceLine": ("suppliers.PurchaseInvoiceLine", "Alış faturası kalemi", {
        "material_id":"Malzeme","material_unit":"Birim","quantity":"Miktar","unit_price":"Birim fiyat",
        "description": "Açıklama", "vat_rate":"KDV oranı","net":"Net tutar","vat":"KDV",
    }),
    "CashOpeningBalance": ("core.CashOpeningBalance", "Kasa açılış bakiyesi", {
        "cashbook": "Kasa", "currency": "Para birimi", "date": "Başlangıç tarihi", "amount": "Tutar",
    }),
    "CustomerPricingRule": ("core.CustomerPricingRule", "Müşteri fiyat kuralı", {
        "active": "Durum", "base_size": "Başlangıç beden", "base_hip_max": "Başlangıç basen ölçüsü",
        "hip_step": "Basen adımı", "size_step": "Beden adımı", "price_group_size": "Fiyat grup adedi", "price_step": "Fiyat farkı",
    }),
    "PriceListSettings": ("product_cards.PriceListSettings", "Fiyat listesi ayarları", {
        "profit_rate": "Kâr oranı", "discount_rate": "İndirim oranı", "monthly_term_rate": "Aylık vade farkı",
        "usd_try": "USD kuru", "eur_try": "EUR kuru", "gbp_try": "GBP kuru",
    }),
    "ProductCost": ("core.ProductCost", "Onaylı ürün maliyeti", {
        "urun_kodu": "Ürün kodu", "maliyet": "Maliyet", "para_birimi": "Para birimi", "is_active": "Durum",
    }),
    "Warehouse": ("product_cards.Warehouse", "Depo kartı", {"kod": "Depo kodu", "ad": "Depo adı", "aktif": "Durum"}),
    "SalaryProfile": ("attendance.SalaryProfile", "Maaş tanımı", {
        "monthly_net": "Net maaş", "visible_in_salary": "Maaş listesinde görünür",
    }),
    "SalaryPeriod": ("attendance.SalaryPeriod", "Maaş dönemi", {
        "base_net": "Net maaş", "adjustment": "Ek ödeme", "deduction": "Kesinti", "locked": "Kesinleştirildi",
    }),
    "SalaryTransaction": ("attendance.SalaryTransaction", "Maaş / avans ödemesi", {
        "amount": "Tutar (TL)", "paid_on": "Ödeme tarihi", "method": "Ödeme şekli", "kind": "Ödeme türü", "voided_at": "İptal zamanı", "note": "Not",
    }),
    "SalaryRate": ("attendance.SalaryRate", "Maaş ücret dönemi", {
        "monthly_net": "Net maaş", "start_date": "Başlangıç tarihi", "end_date": "Bitiş tarihi",
    }),
    "SalaryPaymentPlan": ("attendance.SalaryPaymentPlan", "Planlanan maaş / avans", {
        "planned_on": "Planlanan gün", "amount": "Tutar (TL)", "kind": "Tür", "method": "Ödeme şekli", "completed": "Gerçekleştirildi",
    }),
    "AttendanceAccountingMark": ("attendance.AttendanceAccountingMark", "Puantaj muhasebe kararı", {
        "decision": "Muhasebe durumu", "attendance_status": "Puantaj durumu",
    }),
    "AttendancePeriodNote": ("attendance.AttendancePeriodNote", "Puantaj aylık notu", {
        "color": "Renk", "note": "Not",
    }),
    "AnnualLeaveOpeningUsage": ("attendance.AnnualLeaveOpeningUsage", "Yıllık izin açılış kaydı", {
        "days": "Kullanılmış gün", "effective_on": "Geçerlilik tarihi",
    }),
    "InvoiceManualLine": ("product_cards.InvoiceManualLine", "Fatura kalemi", {
        "quantity": "Miktar", "unit_price": "Birim fiyat", "vat_rate": "KDV oranı", "description": "Açıklama",
    }),
    "InvoiceFreeDelivery": ("product_cards.InvoiceFreeDelivery", "Faturasız teslim kararı", {}),
    "LegacyInvoiceAcknowledgement": ("product_cards.LegacyInvoiceAcknowledgement", "Geçmiş fatura işareti", {}),
    "ShowroomDraft": ("product_cards.ShowroomDraft", "Sipariş föyü", {
        "status": "Föy durumu", "customer_id": "Müşteri", "delivery_date": "Teslim tarihi",
        "invoice_shipment_release_on": "Sevkiyat / fatura serbest bırakma tarihi",
        "order_type": "Sipariş tipi", "currency": "Para birimi", "vat_rate": "KDV oranı",
        "discount_rate": "İndirim oranı", "overall_discount_amount": "İndirim tutarı",
        "previous_balance": "Önceki bakiye", "folio_adjustment_target": "Föy toplam hedefi",
    }),
    "UrunKod": ("core.UrunKod", "Ürün kodu", {"kod": "Ürün kodu", "urun_tipi": "Ürün tipi", "aktif": "Durum"}),
    "Renk": ("core.Renk", "Renk kartı", {"ad": "Renk", "aktif": "Durum"}),
    "Beden": ("core.Beden", "Beden kartı", {"ad": "Beden", "aktif": "Durum"}),
    "Material": ("product_cards.Material", "Malzeme kartı", {
        "kod": "Malzeme kodu", "ad": "Malzeme", "kategori": "Kategori",
        "kullanim_asamasi": "Kullanım aşaması", "birim": "Birim", "kritik_stok": "Kritik stok",
        "tedarikci": "Tedarikçi", "birim_maliyet": "Birim maliyet",
        "birim_maliyet_para_birimi": "Para birimi", "son_alis_tarihi": "Son alış tarihi",
        "aktif": "Durum", "aciklama": "Açıklama", "image_url": "Görsel",
    }),
    "ProductCard": ("product_cards.ProductCard", "Ürün kartı / maliyet", {
        "price_list_active": "Fiyat listesi durumu", "aciklama": "Açıklama", "image_url": "Görsel",
        "finansman_maliyeti": "Finansman maliyeti", "finansman_para_birimi": "Finansman para birimi",
        "nakis_maliyeti": "Nakış maliyeti", "nakis_para_birimi": "Nakış para birimi",
        "genel_gider": "Genel gider", "genel_gider_para_birimi": "Genel gider para birimi",
        "iscilik_maliyeti": "İşçilik maliyeti", "iscilik_para_birimi": "İşçilik para birimi",
        "paketleme_maliyeti": "Paketleme maliyeti", "paketleme_para_birimi": "Paketleme para birimi",
        "diger_maliyet": "Diğer maliyet", "diger_maliyet_para_birimi": "Diğer maliyet para birimi",
    }),
    "ProductMaterial": ("product_cards.ProductMaterial", "Ürün reçetesi", {
        "miktar": "Sarfiyat", "kullanim_asamasi": "Kullanım aşaması", "notlar": "Not",
    }),
    "ManualListPrice": ("product_cards.ManualListPrice", "Nakit fiyat listesi", {
        "try_amount": "TL fiyatı", "usd_amount": "USD fiyatı", "eur_amount": "EUR fiyatı",
    }),
    "ShippingBox": ("core.ShippingBox", "Sevkiyat kolisi", {"number": "Koli no", "closed_at": "Kapatılma zamanı"}),
    "ShippingBoxItem": ("core.ShippingBoxItem", "Koli içeriği", {"box_id": "Koli"}),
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
        "customer_id": "Müşteri", "currency": "Para birimi",
        "official_number": "Resmî fatura numarası", "bizimhesap_display_status": "BizimHesap liste durumu",
        "parasut_display_status": "Paraşüt liste durumu",
    }),
    "StandaloneInvoice": ("product_cards.StandaloneInvoice", "Manuel fatura / proforma", {
        "invoice_date": "Fatura tarihi", "due_date": "Vade tarihi",
        "customer_id": "Müşteri", "currency": "Para birimi",
        "official_number": "Resmî fatura numarası", "bizimhesap_display_status": "BizimHesap liste durumu",
        "parasut_display_status": "Paraşüt liste durumu",
    }),
    "InvoiceLine": ("product_cards.InvoiceLine", "Fatura sipariş bağlantısı", {"invoice_id": "Fatura", "price": "Fiyat", "vat_rate": "KDV oranı"}),
    "StandaloneInvoiceLine": ("product_cards.StandaloneInvoiceLine", "Fatura sipariş bağlantısı", {"invoice_id": "Fatura", "quantity": "Adet", "unit_price": "Birim fiyat", "vat_rate": "KDV oranı"}),
    "BizimHesapInvoiceTransfer": ("product_cards.BizimHesapInvoiceTransfer", "Fatura aktarımı", {}),
    "ParasutInvoiceTransfer": ("product_cards.ParasutInvoiceTransfer", "Fatura aktarımı", {}),
    "StandaloneInvoiceTransfer": ("product_cards.StandaloneInvoiceTransfer", "Fatura aktarımı", {}),
    "MaterialStockMovement": ("product_cards.MaterialStockMovement", "Malzeme stok hareketi", {
        "movement_type": "İşlem", "miktar": "Miktar", "renk": "Renk",
        "onceki_stok": "Önceki stok", "sonraki_stok": "Yeni stok",
    }),
    "InstrumentCariCorrection": ("core.InstrumentCariCorrection", "Çek / senet cari düzeltmesi", {
        "customer_id": "Müşteri", "supplier_id": "Tedarikçi", "correction_type": "Düzeltme işlemi",
        "original_date": "Asıl hareket tarihi", "correction_date": "Düzeltme tarihi",
        "amount": "Cari düzeltme tutarı", "currency": "Para birimi",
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
    if kind in {"SalaryProfile", "SalaryPeriod", "SalaryTransaction", "SalaryRate", "SalaryPaymentPlan"}:
        return url in {"salary_action", "salary_rate_action", "salary_plan_action", "salary_membership_action"}
    if kind == "PriceListSettings":
        return url == "save_price_list_settings"
    if kind == "AttendancePeriodNote":
        return url == "attendance_save_period_note"
    if kind == "AttendanceAccountingMark":
        return url in {"attendance_mark_accounting", "attendance_edit_record"}
    if kind == "ShowroomDraft":
        return url in {"showroom_draft_action", "showroom_toggle_approval", "showroom_edit_save", "showroom_draft_autosave", "showroom_draft_discount_save"}
    if kind == "Material":
        return url == "material_list"  # Stock quantities have their own movement records.
    if kind == "ManualListPrice":
        return url == "manual_price_list"
    if kind == "ProductCard":
        return url in {"product_card_detail", "toggle_price_list_status", "toggle_product_card_status"}
    if kind == "AttendanceRecord":
        return url == "attendance_edit_record"
    if kind == "AttendanceDevice":
        return url in {"attendance_approve_device", "attendance_reset_device"}
    if kind in TRANSFERS:
        return url in TRANSFER_ROUTES
    if kind == "User":
        return url not in {"login", "custom_login", "logout"}
    return True


def local_datetime(value):
    if timezone.is_aware(value):
        value = timezone.localtime(value, ZONE)
    return value.strftime("%d.%m.%Y %H:%M:%S")


def format_value(obj, field, value):
    if value is not None and field in {"customer_id", "supplier_id", "material_id", "fasoncu_id", "nakisci_id", "box_id", "invoice_id"}:
        relation = obj._meta.get_field(field).related_model
        related = relation._base_manager.filter(pk=value).first()
        if related is not None:
            if field == "box_id":
                return related.display_name[:200]
            if field == "invoice_id":
                return label_for(related)[1][:200]
            return str(related.ad)[:200]
        return f"#{value}"
    if field in {"check_in", "check_out"} and isinstance(value, datetime):
        return timezone.localtime(value, ZONE).strftime("%d.%m.%Y %H:%M")
    if field in {"locked", "completed", "visible_in_salary"} and type(value) is bool:
        return "Evet" if value else "Hayır"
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
    if kind == "CashOpeningBalance":
        return f"Kasa #{obj.pk}", f"{obj.get_cashbook_display()} — {obj.get_currency_display()} açılış bakiyesi"
    if kind == "CustomerPricingRule":
        return f"Müşteri #{obj.customer_id}", f"{obj.customer.ad} özel fiyat kuralı"
    if kind == "PriceListSettings":
        return "Fiyat listesi", "Maliyetlere göre fiyat listesi ayarları"
    if kind == "ProductCost":
        return obj.urun_kodu, f"{obj.urun_kodu} onaylı maliyeti"
    if kind == "Warehouse":
        return obj.kod, f"{obj.ad} depo kartı"
    if kind in {"SalaryProfile", "SalaryPeriod", "SalaryTransaction", "SalaryRate", "SalaryPaymentPlan",
                "AttendanceAccountingMark", "AttendancePeriodNote", "AnnualLeaveOpeningUsage"}:
        subject = obj.period if kind == "SalaryTransaction" else obj.record if kind == "AttendanceAccountingMark" else obj
        period = f" — {subject.month:02d}.{subject.year}" if hasattr(subject, "month") and hasattr(subject, "year") else ""
        if kind == "AttendanceAccountingMark":
            period = f" — {subject.work_date:%d.%m.%Y}"
        if kind == "AttendancePeriodNote":
            period = f" — {obj.period_start:%m.%Y}"
        return f"Personel #{subject.user_id}", f"{subject.user.get_username()} {SPECS[kind][1].lower()}{period}"
    if kind in {"InvoiceFreeDelivery", "LegacyInvoiceAcknowledgement"}:
        ref = obj.order.siparis_numarasi or f"#{obj.order_id}"
        return ref, f"{ref} — {SPECS[kind][1].lower()}"
    if kind == "InvoiceManualLine":
        ref, label = label_for(obj.invoice)
        return ref, f"{label.removesuffix(' kaydı')} — manuel satır"
    if kind == "UrunKod":
        return obj.kod, f"{obj.kod} ürün kodu"
    if kind in {"Renk", "Beden"}:
        return f"#{obj.pk}", f"{obj.ad} {SPECS[kind][1].lower()}"
    if kind == "CustomerInvoiceDebit":
        return f"FT-{obj.ft_number}", f"{obj.customer.ad} — müşteri cari kaydı"
    if kind == "Supplier":
        return f"Tedarikçi #{obj.pk}", f"{obj.ad} tedarikçi kartı"
    if kind == "SupplierPurchase":
        return f"Mal alışı #{obj.pk}", f"{obj.supplier.ad} — {obj.material_code} mal alışı"
    if kind == "PurchaseInvoice":
        return f"Alış FT #{obj.pk}", f"{obj.supplier.ad} — {obj.number} alış faturası"
    if kind == "PurchaseInvoiceLine":
        ref, label = label_for(obj.invoice)
        return ref, f"{label} — kalem #{obj.pk}"
    if kind == "Material":
        return obj.kod, f"{obj.kod} — {obj.ad} malzeme kartı"
    if kind == "ProductCard":
        return obj.urun.kod, f"{obj.urun.kod} ürün kartı"
    if kind == "ProductMaterial":
        code = obj.product_card.urun.kod
        return code, f"{code} reçetesi — {obj.material.kod} {obj.material.ad}"
    if kind == "ManualListPrice":
        return obj.product.kod, f"{obj.product.kod} nakit liste fiyatı"
    if kind == "ShippingBox":
        return f"Koli #{obj.pk}", obj.display_name
    if kind == "ShippingBoxItem":
        ref = obj.order.siparis_numarasi or f"#{obj.order_id}"
        return ref, f"{ref} siparişi — {obj.box.display_name}"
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
    if kind == "InstrumentCariCorrection":
        return f"Çek / senet #{obj.instrument_id}", f"#{obj.instrument_id} numaralı evrak cari düzeltmesi"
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
