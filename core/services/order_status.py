from django.core.exceptions import FieldDoesNotExist
from django.db import models

from core.models import OrderEvent
from core.services.embellishment import embellishment_label
from core.services.sewing_rules import sewing_substage_label


FINANCIAL_STAGES = {
    "satis_fiyati",
    "ekstra_maliyet",
    "maliyet_indirimi",
    "maliyet_override",
    "maliyet_uygulanan",
    "finans_hareketi",
}

STATUS_LABELS = {
    ("kesim_durum", "beklemede"): "Kesim Beklemeye Alındı",
    ("dikim_durum", "beklemede"): "Dikim Beklemeye Alındı",
    ("ust_etek_dikimi", "beklemede"): "Üst Etek Dikimi Beklemeye Alındı",
    ("susleme_durum", "beklemede"): "Süsleme Beklemeye Alındı",
    ("utu_durum", "beklemede"): "Ütü Beklemeye Alındı",
    ("malzeme_durum", "kesildi"): "Malzemesi Kesildi",
    ("malzeme_durum", "boyandi"): "Malzemesi Boyandı",
    ("malzeme_durum", "dantel_ayrildi"): "Dantel Ayrıldı",
    ("malzeme_durum", "danteli_ayarlandi"): "Danteli Ayarlandı",
    ("malzeme_durum", "etek_danteli_ayarlandi"): "Etek Danteli Ayarlandı",
    ("malzeme_durum", "beden_danteli_ayarlandi"): "Beden Danteli Ayarlandı",
    ("malzeme_durum", "takim_olarak_danteli_ayarlandi"): "Takım Olarak Danteli Ayarlandı",
    ("malzeme_durum", "eksik"): "Malzemesi Eksik",
    ("kesim_durum", "siraya_alindi"): "Kesim Sırasına Alındı",
    ("kesim_durum", "basladi"): "Kesim Başladı",
    ("kesim_durum", "kismi_bitti"): "Kısmi Kesim Yapıldı",
    ("kesim_durum", "bitti"): "Kesildi",
    ("dikim_durum", "siraya_alindi"): "Dikim Sırasına Alındı",
    ("dikim_durum", "sıraya_alındı"): "Dikim Sırasına Alındı",
    ("dikim_durum", "basladi"): "Dikim Başladı",
    ("dikim_durum", "kismi_bitti"): "Kısmi Dikim Yapıldı",
    ("dikim_durum", "bitti"): "Dikildi",
    ("ust_etek_dikimi", "siraya_alindi"): "Üst Etek Dikim Sırasına Alındı",
    ("ust_etek_dikimi", "basladi"): "Üst Etek Dikimi Başladı",
    ("ust_etek_dikimi", "bitti"): "Üst Etek Dikimi Bitti",
    ("beden_kaplamasi", "siraya_alindi"): "Beden Kaplaması Sıraya Alındı",
    ("beden_kaplamasi", "basladi"): "Beden Kaplaması Başladı",
    ("beden_kaplamasi", "beklemede"): "Beden Kaplaması Beklemeye Alındı",
    ("beden_kaplamasi", "bitti"): "Beden Kaplaması Bitti",
    ("dikim_yardim", "basladi"): "Dikim Yardımına Başladı",
    ("dikim_yardim", "bitti"): "Dikim Yardımını Bitirdi",
    ("ust_etek_dikimi_yardim", "basladi"): "Üst Etek Dikimi Yardımına Başladı",
    ("ust_etek_dikimi_yardim", "bitti"): "Üst Etek Dikimi Yardımını Bitirdi",
    ("dikim_yardim", "yardim_etti"): "🤝 Dikime Yardım Etti",
    ("susleme_durum", "siraya_alindi"): "Süsleme Sırasına Alındı",
    ("susleme_durum", "sıraya_alındı"): "Süsleme Sırasına Alındı",
    ("susleme_durum", "basladi"): "Süsleme Başladı",
    ("susleme_durum", "kismi_bitti"): "Kısmi Süsleme Yapıldı",
    ("susleme_durum", "bitti"): "Süslendi",
    ("susleme_yardim", "yardim_etti"): "🤝 Süslemeye Yardım Etti",
    ("susleme_yardim", "basladi"): "Süsleme Yardımına Başladı",
    ("susleme_yardim", "beklemede"): "Süsleme Yardımını Beklemeye Aldı",
    ("susleme_yardim", "bitti"): "Süsleme Yardımını Bitirdi",
    ("utu_durum", "basladi"): "Ütü Başladı",
    ("utu_durum", "bitti"): "Ütü Bitti",
    ("utu_yardim", "yardim_etti"): "🤝 Ütüye Yardım Etti",
        ("kalite_kontrol", "kontrol_ettim"): "Kontrol Ettim",
        ("kalite_kontrol", "hata_gordum"): "Hata Gördüm",
    ("sevkiyat_durum", "gonderildi"): "Sevk Edildi",
    ("sevkiyat_durum", "kargodan_geri_geldi"): "Kargodan Geri Geldi",
    ("sevkiyat_durum", "iade_geldi"): "İade Geldi",
    ("sevkiyat_durum", "tadilata_geldi"): "Tadilata Geldi",
    ("sevkiyat_durum", "yanlis_sevkiyat"): "Yanlış Sevkiyat",
    ("sevkiyat_durum", "tekrar_gonderildi"): "Tekrar Gönderildi",
    ("konsinye_durum", "verildi"): "Konsinyeye Verildi",
    ("konsinye_durum", "geri_geldi"): "Konsinyeden Geri Geldi",
}


def latest_status_event(order):
    """Sipariş geçmişinde kalan en son üretim/sevkiyat hareketini döndürür."""
    return (
        OrderEvent.objects.filter(order=order)
        .exclude(event_type="order_update")
        .exclude(stage__in=FINANCIAL_STAGES)
        .order_by("-timestamp", "-id")
        .first()
    )


def status_label(event):
    if event is None:
        return "-"
    substage_label = (sewing_substage_label(event.stage, event.value, event.aciklama)
                      or embellishment_label(event.stage, event.value, event.aciklama))
    if substage_label:
        return substage_label
    if event.value == "basladi" and event.aciklama == "Tekrar Başladım":
        restart_labels = {
            "kesim_durum": "Kesime Tekrar Başladım",
            "dikim_durum": "Dikime Tekrar Başladım",
            "ust_etek_dikimi": "Üst Etek Dikimine Tekrar Başladım",
            "beden_kaplamasi": "Beden Kaplaması Tekrar Başladı",
            "susleme_durum": "Süslemeye Tekrar Başladım",
            "susleme_yardim": "Süsleme Yardımına Tekrar Başladım",
        }
        if event.stage in restart_labels:
            return restart_labels[event.stage]
    return STATUS_LABELS.get(
        (event.stage, event.value),
        f"{event.stage.replace('_durum', '').replace('_', ' ').title()} → "
        f"{event.value.replace('_', ' ').title()}",
    )


def sync_order_stage_from_events(order, stage):
    """Silinen bir hareketten sonra yalnızca ilgili aşamanın güncel değerini kurar."""
    try:
        field = order._meta.get_field(stage)
    except FieldDoesNotExist:
        return None

    if not isinstance(field, models.CharField):
        return None

    events = OrderEvent.objects.filter(order=order, event_type="stage", stage=stage)
    if stage == "dikim_durum":
        # Partial progress is a history entry, not a replacement for working state.
        events = events.exclude(value__in=["kismi", "kismi_bitti"])
    latest_value = (
        events.order_by("-timestamp", "-id")
        .values_list("value", flat=True)
        .first()
    )
    value = latest_value if latest_value is not None else field.get_default()
    setattr(order, stage, value)
    order.save(update_fields=[stage])
    return value
