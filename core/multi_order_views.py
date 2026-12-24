from app_settings.access import has_feature_access
from decimal import Decimal
import os
import uuid

from .operation_guard import replay_operation
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import redirect, render
from supabase import create_client

from .models import Beden, CustomerPricingRule, Musteri, Order, OrderImage, ProductCost, Renk, URUN_TIPI_CHOICES, UrunKod


def _to_decimal(value):
    if value in [None, "", "None"]:
        return None
    try:
        return Decimal(str(value))
    except Exception:
        return None


def _upload_order_image(uploaded_file, order_number):
    if not settings.SUPABASE_URL or not settings.SUPABASE_SERVICE_ROLE_KEY:
        raise RuntimeError("Supabase ayarları eksik.")
    from .upload_security import validate_image_upload
    ext, content_type = validate_image_upload(uploaded_file)
    safe_order = "".join(ch for ch in order_number if ch.isalnum() or ch in ("-", "_")) or "siparis"
    path = f"order-images/{safe_order}/{uuid.uuid4().hex}{ext}"
    client = create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)
    bucket = client.storage.from_(settings.SUPABASE_BUCKET_NAME)
    bucket.upload(path, uploaded_file.read(), file_options={"content-type": content_type, "upsert": "false"})
    return bucket.get_public_url(path)


def _pricing_rules_payload():
    rules = {}
    for rule in CustomerPricingRule.objects.filter(active=True).select_related("customer"):
        rules[str(rule.customer_id)] = {
            "customer_name": rule.customer.ad,
            "base_size": rule.base_size,
            "base_hip_max": str(rule.base_hip_max),
            "hip_step": str(rule.hip_step),
            "size_step": rule.size_step,
            "price_group_size": rule.price_group_size,
            "price_step": str(rule.price_step),
        }
    return rules


@login_required
@replay_operation("order.multi_create", success=lambda response: getattr(response, "_orders_created", False))
def order_multi_create(request):
    if request.method == "POST":
        urun_kodu = (request.POST.get("urun_kodu") or "").strip().upper()
        urun_tipi = (request.POST.get("urun_tipi") or "").strip()
        siparis_tipi = request.POST.get("siparis_tipi") or None
        customer_id = (request.POST.get("musteri") or "").strip()
        musteri = Musteri.objects.filter(id=int(customer_id)).first() if customer_id.isdecimal() else None
        if siparis_tipi != "STOK" and musteri is None:
            messages.error(request, "Lütfen geçerli bir müşteri seçin.")
            return redirect("order_multi_create")
        if siparis_tipi == "KONSINYE" and not has_feature_access(request.user, "consignment.create_production"):
            messages.error(request, "KONSİNYE tipinde sipariş oluşturma yetkiniz yok.")
            return redirect("order_multi_create")
        teslim_tarihi = request.POST.get("teslim_tarihi") or None
        aciklama = request.POST.get("aciklama")
        satis_fiyati = _to_decimal(request.POST.get("satis_fiyati")) or Decimal("0")
        vat_rate = _to_decimal(request.POST.get("vat_rate", "10"))
        if vat_rate is None or not vat_rate.is_finite() or vat_rate < 0 or vat_rate > 100:
            messages.error(request, "KDV oranı 0 ile 100 arasında olmalıdır.")
            return redirect("order_multi_create")
        maliyet_uygulanan = _to_decimal(request.POST.get("maliyet_uygulanan")) or Decimal("0")
        maliyet_override = _to_decimal(request.POST.get("maliyet_override"))
        ekstra_maliyet = _to_decimal(request.POST.get("ekstra_maliyet")) or Decimal("0")
        maliyet_indirimi = _to_decimal(request.POST.get("maliyet_indirimi")) or Decimal("0")
        para_birimi = request.POST.get("para_birimi") or "TRY"
        if musteri and siparis_tipi != "STOK":
            from .customer_currency import card_currency
            try:
                para_birimi = card_currency(musteri, request.POST.get("para_birimi"))
            except ValueError as exc:
                messages.error(request, str(exc))
                return redirect("order_multi_create")
        maliyet_para_birimi = request.POST.get("maliyet_para_birimi") or "TRY"
        pricing_rule = CustomerPricingRule.objects.filter(customer=musteri, active=True).first() if musteri and siparis_tipi == "OZEL" else None

        if pricing_rule and satis_fiyati <= 0:
            messages.error(request, "MODAZEHRADA siparişinde baz anlaşılan fiyat girilmelidir.")
            return redirect("order_multi_create")

        if maliyet_uygulanan == 0 and urun_kodu:
            pc = ProductCost.objects.filter(urun_kodu__iexact=urun_kodu).first()
            if pc:
                maliyet_uygulanan = pc.maliyet or Decimal("0")
                maliyet_para_birimi = pc.para_birimi or "TRY"

        uploaded_images = request.FILES.getlist("order_images")
        is_manager = request.user.is_superuser or request.user.groups.filter(name__in=["patron", "mudur"]).exists()
        uploaded_video = request.FILES.get("video") if is_manager else None
        if uploaded_video:
            from pathlib import Path
            ext = Path(uploaded_video.name).suffix.lower()
            if ext not in (".mp4", ".mov") or not 12 <= uploaded_video.size <= 100 * 1024 * 1024:
                messages.error(request, "Video MP4/MOV formatında ve en fazla 100 MB olmalıdır.")
                return redirect("order_multi_create")
            uploaded_video.seek(0)
            if uploaded_video.read(16)[4:8] != b"ftyp":
                messages.error(request, "Geçerli bir MP4 veya MOV dosyası seçin.")
                return redirect("order_multi_create")
            uploaded_video.seek(0)
        created_orders = []
        row_indices = {int(key.replace("renk_row_", "")) for key in request.POST.keys() if key.startswith("renk_row_") and key.replace("renk_row_", "").isdigit()}
        prepared_rows = []

        for i in sorted(row_indices):
            renk = request.POST.get(f"renk_row_{i}")
            musteri_ref = request.POST.get(f"musteri_ref_row_{i}", "").strip()
            if not renk:
                continue
            try:
                adet_input = max(1, int(request.POST.get(f"adet_row_{i}") or 1))
            except Exception:
                adet_input = 1

            hip_measurement = None
            adjustment = None
            row_price = satis_fiyati
            if pricing_rule:
                hip_measurement = _to_decimal(request.POST.get(f"basen_row_{i}"))
                if hip_measurement is None or hip_measurement <= 0:
                    messages.error(request, f"{i + 1}. satır için geçerli bir basen ölçüsü girilmelidir.")
                    return redirect("order_multi_create")
                calculated_size, adjustment, row_price = pricing_rule.calculate(hip_measurement, satis_fiyati)
                bedenler = [str(calculated_size)]
            else:
                bedenler = request.POST.getlist(f"beden_row_{i}[]")
                if not bedenler:
                    continue
            prepared_rows.append((renk, bedenler, musteri_ref, adet_input, hip_measurement, adjustment, row_price))

        with transaction.atomic():
            for renk, bedenler, musteri_ref, adet_input, hip_measurement, adjustment, row_price in prepared_rows:
                for beden in bedenler:
                    for _ in range(adet_input):
                        created_orders.append(Order.objects.create(
                            siparis_tipi=siparis_tipi, musteri=musteri, urun_kodu=urun_kodu, urun_tipi=urun_tipi,
                            renk=renk, beden=beden, adet=1, teslim_tarihi=teslim_tarihi or None, aciklama=aciklama,
                            musteri_referans=musteri_ref or None, satis_fiyati=row_price, vat_rate=vat_rate, para_birimi=para_birimi,
                            customer_base_price=satis_fiyati if pricing_rule else None,
                            customer_price_adjustment=adjustment,
                            hip_measurement=hip_measurement,
                            customer_pricing_rule="Basen ölçüsü ve üç bedenlik fiyat grubu" if pricing_rule else "",
                            maliyet_uygulanan=maliyet_uygulanan, maliyet_para_birimi=maliyet_para_birimi,
                            maliyet_override=maliyet_override, ekstra_maliyet=ekstra_maliyet,
                            maliyet_indirimi=maliyet_indirimi,
                        ))

        image_errors = 0
        if uploaded_images and created_orders:
            for order in created_orders:
                for image in uploaded_images:
                    try:
                        with transaction.atomic():
                            image.seek(0)
                            public_url = _upload_order_image(image, order.siparis_numarasi)
                            OrderImage.objects.create(order=order, image_url=public_url)
                    except Exception:
                        image_errors += 1

        video_errors = 0
        if uploaded_video and created_orders:
            from .order_video_views import save_order_video
            for order in created_orders:
                try:
                    with transaction.atomic():
                        uploaded_video.seek(0)
                        save_order_video(order, uploaded_video)
                except Exception:
                    video_errors += 1

        if created_orders:
            text = f"{len(created_orders)} adet sipariş başarıyla oluşturuldu!"
            if uploaded_images and not image_errors:
                text += f" {len(uploaded_images)} görsel kalıcı depoya eklendi."
            if uploaded_video and not video_errors:
                text += " Video siparişlere eklendi."
            if video_errors:
                messages.warning(request, f"Siparişler oluşturuldu ancak {video_errors} siparişe video yüklenemedi.")
            if image_errors:
                messages.warning(request, f"Siparişler oluşturuldu ancak {image_errors} görsel kopyası yüklenemedi.")
            messages.success(request, text)
        else:
            messages.warning(request, "Oluşturulacak geçerli sipariş satırı bulunamadı.")
        response = redirect("order_list")
        response._orders_created = bool(created_orders)
        return response

    musteriler_qs = Musteri.objects.filter(aktif=True).order_by("ad")
    renkler_qs = Renk.objects.filter(aktif=True).order_by("ad")
    bedenler_qs = Beden.objects.filter(aktif=True).order_by("ad")
    urun_kodlari_qs = UrunKod.objects.filter(aktif=True).order_by("kod")
    is_manager = request.user.is_superuser or request.user.groups.filter(name__in=["patron", "mudur"]).exists()
    return render(request, "multi_order/multi_order_create.html", {
        "musteriler": musteriler_qs, "renkler": renkler_qs, "bedenler": bedenler_qs, "urun_kodlari": urun_kodlari_qs,
        "aktif_musteriler": musteriler_qs, "aktif_renkler": renkler_qs, "aktif_bedenler": bedenler_qs,
        "aktif_urun_kodlari": urun_kodlari_qs, "is_manager": is_manager, "urun_tipi_secenekleri": URUN_TIPI_CHOICES,
        "customer_pricing_rules": _pricing_rules_payload(),
    })
