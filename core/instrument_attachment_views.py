"""Private check attachment storage, restricted to accounting managers."""
import logging
import os
from io import BytesIO
from uuid import uuid4

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponseForbidden, HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener
from supabase import create_client

from .instrument_models import InstrumentAttachment, NegotiableInstrument
from core.upload_security import ALLOWED_IMAGE_FORMATS, MAX_IMAGE_BYTES

logger = logging.getLogger(__name__)
register_heif_opener()

_MAX_CONVERSION_PIXELS = 50_000_000  # Covers 48 MP iPhone photos; limits decoded memory.
_MAX_JPEG_EDGE = 4096


def _attachment_payload(file):
    if not 50 <= file.size <= MAX_IMAGE_BYTES:
        raise ValueError("Fotoğraf en fazla 10 MB olabilir.")
    source = file.read(MAX_IMAGE_BYTES + 1)
    if len(source) > MAX_IMAGE_BYTES:
        raise ValidationError("Fotoğraf en fazla 10 MB olabilir.")
    # Detect the image from the full payload, not a partial signature or MIME label.
    with Image.open(BytesIO(source)) as image:
        kind = image.format
        if kind in ALLOWED_IMAGE_FORMATS:
            image.verify()
            ext, mime = ALLOWED_IMAGE_FORMATS[kind]
            return ext, mime, source
        if kind not in {"HEIF", "HEIC", "AVIF", "MPO"}:
            raise ValidationError(f"Desteklenmeyen fotoğraf biçimi: {kind}.")
        # iOS can hand the web form an MPO (JPEG with auxiliary images),
        # even when Photos shows HEIF. Keep only the primary JPEG frame.
        if kind == "MPO":
            image.seek(0)
        if image.width * image.height > _MAX_CONVERSION_PIXELS:
            raise ValidationError("Fotoğraf çözünürlüğü çok yüksek.")
        if max(image.size) > _MAX_JPEG_EDGE:
            image.thumbnail((_MAX_JPEG_EDGE, _MAX_JPEG_EDGE), Image.Resampling.LANCZOS)
        ImageOps.exif_transpose(image, in_place=True)
        with image.convert("RGB") as rgb, BytesIO() as result:
            rgb.info.clear()
            rgb.save(result, format="JPEG", quality=92, subsampling=0)
            if result.tell() > MAX_IMAGE_BYTES:
                result.seek(0)
                result.truncate()
                rgb.save(result, format="JPEG", quality=85)
            if result.tell() > MAX_IMAGE_BYTES:
                raise ValidationError("Dönüştürülen fotoğraf en fazla 10 MB olabilir.")
            return ".jpg", "image/jpeg", result.getvalue()


def allowed(user):
    return user.is_authenticated and (user.is_superuser or user.groups.filter(name__in=["patron", "mudur"]).exists())


def storage():
    url = getattr(settings, "SUPABASE_URL", None)
    key = getattr(settings, "SUPABASE_SERVICE_ROLE_KEY", None)
    if not url or not key:
        raise RuntimeError("Supabase service credentials are missing.")
    client = create_client(url, key)
    bucket = os.getenv("SUPABASE_INSTRUMENT_BUCKET", "moli-financial-documents")
    try:
        client.storage.get_bucket(bucket)
    except Exception as exc:
        if not any(x in str(exc).lower() for x in ("not found", "does not exist", "404")):
            raise
        try:
            client.storage.create_bucket(bucket, options={"public": False})
        except Exception:
            client.storage.get_bucket(bucket)
    return client.storage.from_(bucket)


@login_required
@require_POST
def attachment_upload(request, pk):
    if not allowed(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    get_object_or_404(NegotiableInstrument, pk=pk)
    file = request.FILES.get("photo")
    if file is None:
        messages.error(request, "Fotoğraf seçin.")
        return redirect("instrument_detail", pk=pk)
    try:
        ext, content_type, data = _attachment_payload(file)
        client = storage()
        with transaction.atomic():
            record = NegotiableInstrument.objects.select_for_update().get(pk=pk)
            sequence = record.next_photo_sequence
            filename = f"{record.pk}-{sequence}{ext.lower()}"
            # Use private per-check folder and stable numbered filename.
            path = f"instrument-photos/{record.pk}/{filename}"
            client.upload(path, data, file_options={"content-type": content_type, "upsert": "false"})
            try:
                InstrumentAttachment.objects.create(instrument=record, sequence=sequence, storage_path=path, original_name=file.name[:255])
                record.next_photo_sequence = sequence + 1
                record.save(update_fields=["next_photo_sequence"])
            except Exception:
                client.remove([path])
                raise
        messages.success(request, f"{filename} yüklendi.")
    except Exception as exc:
        logger.exception("Check attachment upload failed: %s", pk)
        messages.error(request, "Fotoğraf yüklenemedi. Dosyayı ve özel depolama bağlantısını kontrol edin.")
    return redirect("instrument_detail", pk=pk)


@login_required
def attachment_view(request, pk, attachment_id):
    if not allowed(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    photo = get_object_or_404(InstrumentAttachment, id=attachment_id, instrument_id=pk)
    try:
        res = storage().create_signed_url(photo.storage_path, 60)
        url = res.get("signedURL") or res.get("signedUrl") or res.get("signed_url")
        if not url:
            raise ValueError("No signed URL")
        response = redirect(url)
        response["Cache-Control"] = "private, no-store"
        return response
    except Exception:
        logger.exception("Check attachment view failed: %s", attachment_id)
        return HttpResponseNotFound("Fotoğraf görüntülenemedi.")


@login_required
@require_POST
def attachment_delete(request, pk, attachment_id):
    if not allowed(request.user):
        return HttpResponseForbidden("Yetkiniz yok.")
    photo = get_object_or_404(InstrumentAttachment, id=attachment_id, instrument_id=pk)
    try:
        storage().remove([photo.storage_path])
        photo.delete()
        messages.success(request, "Fotoğraf silindi.")
    except Exception:
        logger.exception("Check attachment deletion failed: %s", attachment_id)
        messages.error(request, "Fotoğraf silinemedi.")
    return redirect("instrument_detail", pk=pk)
