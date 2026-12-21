from app_settings.access import has_access, has_full_access
import hashlib
import io
import math
import os
import secrets
import uuid
from urllib.parse import urlencode
from calendar import monthrange
from datetime import date, datetime, timedelta

import qrcode
from django.conf import settings
from django.core import signing
from django.contrib import messages
from django.contrib.auth import authenticate, login
from django.contrib.admin.models import LogEntry, CHANGE
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
import json
from django.contrib.auth.decorators import login_required, user_passes_test
from django.contrib.auth.models import User
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_POST
from supabase import create_client

from .models import AnnualLeaveOpeningUsage, AttendanceAccountingMark, AttendanceDevice, AttendancePeriodNote, AttendanceRecord, WorkplaceSettings

DEVICE_COOKIE = "moli_attendance_device"
DEVICE_COOKIE_MAX_AGE = 60 * 60 * 24 * 365 * 3
QR_ENTRY_SESSION_KEY = "moli_attendance_qr_verified_at"
QR_ENTRY_TTL_MINUTES = 5
QR_SIGNING_SALT = "moli-attendance-workplace-qr"
QR_LOGIN_PERMIT_SALT = "moli-attendance-login-permit"
QR_LOGIN_COOKIE = "moli_attendance_qr_login_permit"


def _attendance_qr_token():
    return signing.Signer(salt=QR_SIGNING_SALT).sign("workplace-entry")


def _valid_attendance_qr_token(token):
    try:
        return signing.Signer(salt=QR_SIGNING_SALT).unsign(token or "") == "workplace-entry"
    except signing.BadSignature:
        return False


def qr_entry_permit_valid(request):
    raw = request.session.get(QR_ENTRY_SESSION_KEY)
    if not raw:
        return False
    try:
        verified_at = datetime.fromisoformat(raw)
        return timezone.now() - verified_at <= timedelta(minutes=QR_ENTRY_TTL_MINUTES)
    except (TypeError, ValueError):
        request.session.pop(QR_ENTRY_SESSION_KEY, None)
        return False


def make_qr_login_permit():
    return signing.TimestampSigner(salt=QR_LOGIN_PERMIT_SALT).sign("qr-login")


def qr_login_permit_valid(token):
    try:
        value = signing.TimestampSigner(salt=QR_LOGIN_PERMIT_SALT).unsign(
            token or "",
            max_age=QR_ENTRY_TTL_MINUTES * 60,
        )
        return value == "qr-login"
    except (signing.BadSignature, signing.SignatureExpired):
        return False




def is_manager(user):
    return has_access(user, "can_view_attendance")


def is_patron(user):
    return has_access(user, "can_view_attendance")


def _hash_device_token(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _device_for_request(request):
    token = request.COOKIES.get(DEVICE_COOKIE, "")
    if not token:
        return None, "missing"
    token_hash = _hash_device_token(token)
    device = AttendanceDevice.objects.filter(user=request.user, token_hash=token_hash).first()
    if not device:
        return None, "mismatch"
    if device.status != "approved":
        return device, "pending"
    return device, "approved"


def _distance_m(lat1, lon1, lat2, lon2):
    radius = 6371000
    p1 = math.radians(float(lat1))
    p2 = math.radians(float(lat2))
    dp = math.radians(float(lat2) - float(lat1))
    dl = math.radians(float(lon2) - float(lon1))
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return int(round(radius * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))))


def _nearest_workplace(workplace, lat, lon):
    locations = workplace.active_locations()
    if not locations:
        return None, None
    distances = [(name, _distance_m(lat, lon, wlat, wlon)) for name, wlat, wlon in locations]
    return min(distances, key=lambda item: item[1])


def _local_dt(day, clock):
    return timezone.make_aware(datetime.combine(day, clock), timezone.get_current_timezone())


def _mark_forgotten_checkouts():
    """
    Cron olmasa da güvenli çalışır: tarih değiştikten sonraki ilk puantaj isteğinde
    geçmişte giriş yapılıp çıkış yapılmamış kayıtları 'çıkış unutuldu' olarak işaretler.
    Gerçek bir çıkış saati üretmez.
    """
    today = timezone.localdate()
    return AttendanceRecord.objects.filter(
        work_date__lt=today,
        status="worked",
        check_in__isnull=False,
        check_out__isnull=True,
        checkout_forgotten=False,
    ).update(checkout_forgotten=True)


def _unresolved_forgotten_checkout(user):
    _mark_forgotten_checkouts()
    return (
        AttendanceRecord.objects.filter(
            user=user,
            status="worked",
            check_in__isnull=False,
            check_out__isnull=True,
            checkout_forgotten=True,
            checkout_forgotten_resolved_at__isnull=True,
        )
        .order_by("work_date")
        .first()
    )


def _recalculate(record, workplace):
    record.late_minutes = 0
    record.early_leave_minutes = 0
    record.overtime_minutes = 0
    if record.status != "worked":
        return
    if record.work_date.weekday() >= 5:
        if record.check_in and record.check_out and record.check_out >= record.check_in:
            record.overtime_minutes = max(0, int((record.check_out - record.check_in).total_seconds() // 60))
        return
    work_start = _local_dt(record.work_date, workplace.work_start)
    work_end = _local_dt(record.work_date, workplace.work_end)
    overtime_start = work_end
    # Grace periods affect late arrival and overtime only; timestamps are unchanged.
    if record.check_in and record.check_in > work_start:
        late_seconds = (record.check_in - work_start).total_seconds()
        if late_seconds > 3 * 60:
            record.late_minutes = max(0, math.ceil(late_seconds / 60))
    if record.check_out and record.check_out < work_end:
        record.early_leave_minutes = max(0, math.ceil((work_end - record.check_out).total_seconds() / 60))
    if record.check_out and record.check_out > overtime_start:
        overtime_seconds = (record.check_out - overtime_start).total_seconds()
        if overtime_seconds > 5 * 60:
            record.overtime_minutes = max(0, math.ceil(overtime_seconds / 60))


def _upload_report_image(uploaded_file, user_id, work_date):
    if not uploaded_file:
        return ""
    if not settings.SUPABASE_URL or not settings.SUPABASE_SERVICE_ROLE_KEY:
        raise RuntimeError("Supabase ayarları eksik.")
    from core.upload_security import validate_image_upload
    ext, content_type = validate_image_upload(uploaded_file)
    path = f"attendance/reports/{user_id}/{work_date.isoformat()}_{uuid.uuid4().hex}{ext}"
    client = create_client(settings.SUPABASE_URL, settings.SUPABASE_SERVICE_ROLE_KEY)
    bucket = client.storage.from_(settings.SUPABASE_BUCKET_NAME)
    bucket.upload(path, uploaded_file.read(), file_options={"content-type": content_type, "upsert": "false"})
    return bucket.get_public_url(path)


@login_required
def scan(request):
    workplace = WorkplaceSettings.get_solo()
    today = timezone.localdate()
    record = AttendanceRecord.objects.filter(user=request.user, work_date=today).first()
    forgotten_record = None if is_manager(request.user) else _unresolved_forgotten_checkout(request.user)
    qr_entry_required = bool(
        not is_manager(request.user)
        and not (record and record.check_in)
        and not qr_entry_permit_valid(request)
    )
    device, device_state = _device_for_request(request)
    new_token = None

    existing = AttendanceDevice.objects.filter(user=request.user).first()

    if device_state in {"missing", "mismatch"}:
        if existing and existing.status == "approved":
            device = existing
            device_state = "mismatch"
        else:
            new_token = secrets.token_urlsafe(32)
            auto_approved = is_manager(request.user)
            token_hash = _hash_device_token(new_token)
            user_agent = (request.META.get("HTTP_USER_AGENT") or "")[:500]

            if existing:
                existing.token_hash = token_hash
                existing.status = "approved" if auto_approved else "pending"
                existing.user_agent = user_agent
                existing.approved_at = timezone.now() if auto_approved else None
                existing.approved_by = request.user if auto_approved else None
                existing.last_used_at = None
                existing.save(update_fields=["token_hash", "status", "user_agent", "approved_at", "approved_by", "last_used_at"])
                device = existing
            else:
                device = AttendanceDevice.objects.create(
                    user=request.user,
                    token_hash=token_hash,
                    status="approved" if auto_approved else "pending",
                    user_agent=user_agent,
                    approved_at=timezone.now() if auto_approved else None,
                    approved_by=request.user if auto_approved else None,
                )

            device_state = "approved" if auto_approved else "pending"

    response = render(
        request,
        "attendance_v2/scan.html",
        {"workplace": workplace, "record": record, "device": device, "device_state": device_state, "is_manager": is_manager(request.user), "qr_entry_required": qr_entry_required, "forgotten_record": forgotten_record},
    )
    if new_token:
        response.set_cookie(
            DEVICE_COOKIE,
            new_token,
            max_age=DEVICE_COOKIE_MAX_AGE,
            secure=True,
            httponly=True,
            samesite="Lax",
            path="/",
        )
    return response


def attendance_qr_gate(request):
    token = request.GET.get("t", "")
    if not _valid_attendance_qr_token(token):
        return HttpResponse("Geçersiz puantaj QR kodu.", status=403)
    return render(request, "attendance_v2/qr_gate.html", {
        "verify_url": reverse("attendance_qr_gate_verify"),
        "qr_token": token,
    })


@require_POST
def attendance_qr_gate_verify(request):
    token = request.POST.get("token", "")
    if not _valid_attendance_qr_token(token):
        return JsonResponse({"ok": False, "message": "Geçersiz puantaj QR kodu."}, status=403)

    username = (request.POST.get("username") or "").strip()
    password = request.POST.get("password") or ""
    user = authenticate(request, username=username, password=password)
    if user is None:
        return JsonResponse({"ok": False, "message": "Kullanıcı adı veya şifre hatalı."}, status=403)

    workplace = WorkplaceSettings.get_solo()
    if not workplace.active_locations():
        return JsonResponse({"ok": False, "message": "İşyeri konumu henüz tanımlanmadı."}, status=400)

    try:
        lat = float(request.POST.get("latitude"))
        lon = float(request.POST.get("longitude"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "message": "Telefon konumu alınamadı."}, status=400)

    location_name, distance = _nearest_workplace(workplace, lat, lon)
    today = timezone.localdate()
    allowed_radius = workplace.overtime_radius_m if today.weekday() >= 5 else workplace.normal_radius_m
    if distance is None or distance > allowed_radius:
        return JsonResponse({
            "ok": False,
            "message": f"İşyeri konumu doğrulanamadı. İzin verilen alan {allowed_radius} metre; en yakın işyerine yaklaşık {distance} m uzaktasınız.",
        }, status=403)

    # Kayıtlı telefon varsa QR ekranında da cihazı doğrula.
    existing = AttendanceDevice.objects.filter(user=user).first()
    if existing and existing.status == "approved":
        raw_device = request.COOKIES.get(DEVICE_COOKIE, "")
        if not raw_device or _hash_device_token(raw_device) != existing.token_hash:
            return JsonResponse({
                "ok": False,
                "message": "Bu hesap puantaj için başka bir telefona kayıtlı. Müdür/Patron cihaz kaydını sıfırlamalı.",
            }, status=403)

    # Önceki bir iş gününde çıkış unutulduysa personel yeni mesaiye başlayamaz.
    # Patron/Müdür puantaj takviminden eksik çıkışı tamamlayana kadar MoliApp kapalı kalır.
    forgotten_record = None if is_manager(user) else _unresolved_forgotten_checkout(user)
    if forgotten_record:
        return JsonResponse({
            "ok": False,
            "message": (
                f"{forgotten_record.work_date.strftime('%d.%m.%Y')} tarihindeki mesainizi "
                "bitirmemişsiniz. Giriş yapabilmeniz için Patron veya Müdürünüzün "
                "Puantaj Takvimi'nden eksik çıkış kaydınızı onaylaması gerekir."
            ),
        }, status=403)

    # QR, konum ve şifre aynı istekte doğrulandı. Artık ara login sayfası yok.
    login(request, user)
    request.session[QR_ENTRY_SESSION_KEY] = timezone.now().isoformat()
    request.session.modified = True

    return JsonResponse({
        "ok": True,
        "message": f"Doğrulandı · {location_name}",
        "redirect": reverse("attendance_scan"),
    })


@login_required
@user_passes_test(is_patron)
def attendance_qr_image(request):
    token = _attendance_qr_token()
    target_url = request.build_absolute_uri(reverse("attendance_qr_gate")) + "?" + urlencode({"t": token})
    qr = qrcode.QRCode(version=None, box_size=12, border=4)
    qr.add_data(target_url)
    qr.make(fit=True)
    image = qr.make_image(fill_color="black", back_color="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return HttpResponse(buffer.getvalue(), content_type="image/png")


@login_required
@user_passes_test(is_patron)
def attendance_qr_print(request):
    token = _attendance_qr_token()
    target_url = request.build_absolute_uri(reverse("attendance_qr_gate")) + "?" + urlencode({"t": token})
    return render(request, "attendance_v2/qr_print.html", {"target_url": target_url})


@login_required
@require_POST
def punch(request):
    forgotten_record = None if is_manager(request.user) else _unresolved_forgotten_checkout(request.user)
    if forgotten_record:
        return JsonResponse({
            "ok": False,
            "message": (
                f"{forgotten_record.work_date.strftime('%d.%m.%Y')} tarihindeki mesainizi "
                "bitirmemişsiniz. Yeni giriş için Patron veya Müdürünüzün "
                "Puantaj Takvimi'nden eksik çıkış kaydını düzeltmesi gerekir."
            ),
        }, status=403)

    device, device_state = _device_for_request(request)
    if device_state == "pending":
        return JsonResponse({"ok": False, "message": "Bu telefon henüz Müdür/Patron tarafından onaylanmadı."}, status=403)
    if device_state in {"missing", "mismatch"}:
        return JsonResponse({"ok": False, "message": "Bu hesap puantaj için başka bir telefona kayıtlı. Müdür/Patron cihaz kaydını sıfırlamalı."}, status=403)

    workplace = WorkplaceSettings.get_solo()
    if not workplace.active_locations():
        return JsonResponse({"ok": False, "message": "İşyeri konumu henüz yönetici tarafından tanımlanmadı."}, status=400)
    try:
        lat = float(request.POST.get("latitude")); lon = float(request.POST.get("longitude"))
    except (TypeError, ValueError):
        return JsonResponse({"ok": False, "message": "Telefon konumu alınamadı."}, status=400)
    location_name, distance = _nearest_workplace(workplace, lat, lon)
    now = timezone.now(); today = timezone.localdate(); is_weekend = today.weekday() >= 5
    record = AttendanceRecord.objects.filter(user=request.user, work_date=today).first()
    if not (record and record.check_in) and not is_manager(request.user) and not qr_entry_permit_valid(request):
        return JsonResponse({
            "ok": False,
            "message": "Mesai başlangıcı için işyerindeki QR kodunu yeniden okutun.",
        }, status=403)
    if record and record.status in {"leave", "annual_leave", "sick"}:
        return JsonResponse({"ok": False, "message": "Bugün için izin/rapor kaydı var. Patron veya Müdür değiştirebilir."}, status=400)
    if not (record and record.check_in):
        allowed_radius = workplace.overtime_radius_m if is_weekend else workplace.normal_radius_m
        if distance > allowed_radius:
            return JsonResponse({"ok": False, "message": f"Giriş için izin verilen alan {allowed_radius} metre. En yakın işyerine yaklaşık {distance} m."}, status=400)
        if record is None:
            record, _ = AttendanceRecord.objects.get_or_create(user=request.user, work_date=today)
            if record.status in {"leave", "annual_leave", "sick"}:
                return JsonResponse({"ok": False, "message": "Bugün için izin/rapor kaydı var. Patron veya Müdür değiştirebilir."}, status=400)
            if record.check_in:
                return JsonResponse({"ok": False, "message": "Giriş zaten kaydedildi. Sayfayı yenileyin."}, status=409)
        if record.status == "absent":
            from .absence_service import AUTO_ABSENCE_NOTE
            if record.note == AUTO_ABSENCE_NOTE:
                record.note = ""
        record.status = "worked"
        record.check_in = now; record.check_in_latitude = lat; record.check_in_longitude = lon; record.check_in_distance_m = distance
        _recalculate(record, workplace); record.save()
        device.last_used_at = now; device.save(update_fields=["last_used_at"])
        request.session.pop(QR_ENTRY_SESSION_KEY, None)
        return JsonResponse({"ok": True, "action": "in", "message": f"Giriş kaydedildi: {timezone.localtime(now).strftime('%H:%M')} · {location_name}"})
    if record.check_out:
        return JsonResponse({"ok": False, "message": "Bugünkü giriş ve çıkışınız zaten tamamlandı."}, status=400)
    work_end = _local_dt(today, workplace.work_end)
    allowed_radius = workplace.overtime_radius_m if is_weekend or now >= work_end else workplace.normal_radius_m
    if distance > allowed_radius:
        return JsonResponse({"ok": False, "message": f"Çıkış için izin verilen alan {allowed_radius} metre. En yakın işyerine yaklaşık {distance} m."}, status=400)
    record.status = "worked"
    record.check_out = now; record.check_out_latitude = lat; record.check_out_longitude = lon; record.check_out_distance_m = distance
    _recalculate(record, workplace); record.save()
    device.last_used_at = now; device.save(update_fields=["last_used_at"])
    return JsonResponse({"ok": True, "action": "out", "message": f"Çıkış kaydedildi: {timezone.localtime(now).strftime('%H:%M')} · {location_name}"})


def _device_agent_details(user_agent):
    """Display information inferred from a recorded browser user-agent only."""
    import re

    ua = user_agent or ""
    lowered = ua.lower()
    if "ipad" in lowered:
        platform, icon = "iPadOS", "bi-tablet"
    elif "iphone" in lowered:
        platform, icon = "iOS / iPhone", "bi-phone"
    elif "android" in lowered:
        platform, icon = "Android", "bi-phone"
    elif "windows nt" in lowered:
        platform, icon = "Windows", "bi-pc-display"
    elif "macintosh" in lowered or "mac os x" in lowered:
        platform, icon = "macOS", "bi-laptop"
    elif "linux" in lowered:
        platform, icon = "Linux", "bi-pc-display"
    else:
        platform, icon = "Bilinmiyor", "bi-display"

    # Browser signatures need to be checked from most specific to generic.
    signatures = [
        (r"SamsungBrowser/([\d.]+)", "Samsung Internet"),
        (r"Edg(?:A|iOS)?/([\d.]+)", "Microsoft Edge"),
        (r"OPR/([\d.]+)", "Opera"),
        (r"FxiOS/([\d.]+)", "Firefox iOS"),
        (r"Firefox/([\d.]+)", "Firefox"),
        (r"CriOS/([\d.]+)", "Chrome iOS"),
        (r"Chrome/([\d.]+)", "Chrome"),
        (r"Version/([\d.]+).*Safari/", "Safari"),
    ]
    browser, version = "Bilinmiyor", ""
    for signature, label in signatures:
        match = re.search(signature, ua, re.IGNORECASE)
        if match:
            browser, version = label, match.group(1)
            break
    os_version = ""
    match = re.search(r"(?:iPhone OS|CPU OS|Android|Windows NT|Mac OS X) ([\d_.]+)", ua, re.IGNORECASE)
    if match:
        os_version = match.group(1).replace("_", ".")
    return {"platform": platform, "icon": icon, "browser": browser,
            "browser_version": version, "os_version": os_version,
            "user_agent": ua}


@login_required
@user_passes_test(is_manager)
def device_management(request):
    from core.models import PushSubscription

    devices = list(
        AttendanceDevice.objects.select_related("user", "approved_by")
        .order_by("status", "user__first_name", "user__username")
    )
    pending_count = sum(device.status == "pending" for device in devices)
    for device in devices:
        device.details = _device_agent_details(device.user_agent)

    subscriptions = list(
        PushSubscription.objects.select_related("user")
        .order_by("user__first_name", "user__username", "-updated_at")
    )
    for subscription in subscriptions:
        subscription.details = _device_agent_details(subscription.user_agent)

    return render(request, "attendance_v2/device_management.html", {
        "devices": devices,
        "pending_count": pending_count,
        "approved_count": len(devices) - pending_count,
        "push_subscriptions": subscriptions,
        "push_user_count": len({sub.user_id for sub in subscriptions}),
    })

@login_required
@user_passes_test(is_manager)
@require_POST
def approve_device(request, user_id):
    target = get_object_or_404(User, pk=user_id)
    device = get_object_or_404(AttendanceDevice, user=target)
    device.status = "approved"
    device.approved_at = timezone.now()
    device.approved_by = request.user
    device.save(update_fields=["status", "approved_at", "approved_by"])
    messages.success(request, f"{target.get_full_name() or target.username} cihazı onaylandı.")
    return redirect("attendance_device_management")


@login_required
@user_passes_test(is_manager)
@require_POST
def reset_device(request, user_id):
    target = get_object_or_404(User, pk=user_id)
    AttendanceDevice.objects.filter(user=target).delete()
    messages.success(request, f"{target.get_full_name() or target.username} cihaz kaydı sıfırlandı. Yeni telefonla QR okutunca tekrar eşleştirme yapılacak.")
    return redirect("attendance_device_management")


def attendance_calendar_users():
    """Puantaj & Mesai Takvimi'nde gorunen personelin tek kaynak listesi."""
    hidden_attendance_names = {
        "emine kanyış", "oğuzhan kanyış", "mustafa kanyış", "osman kanyış",
        "mehmet şener", "mehmet", "mihriban", "patron",
        "nursel demiral", "nurseldemiral",
    }
    active_users = (
        User.objects.filter(is_active=True)
        .exclude(groups__name__iexact="patron")
        .distinct()
        .order_by("first_name", "username")
    )
    users = []
    for user in active_users:
        full_name = user.get_full_name().strip().casefold()
        username = user.username.strip().casefold()
        if full_name in hidden_attendance_names or username in hidden_attendance_names:
            continue
        if full_name == "mihriban" or full_name.startswith("mihriban "):
            continue
        users.append(user)
    return users


def _accounting_candidate(record, today):
    return record.work_date <= today and (
        record.status in {"leave", "annual_leave", "absent", "sick"}
        or (record.status == "worked" and (record.late_minutes or record.early_leave_minutes))
    )


def _accounting_mark_state(record, mark):
    if mark and mark.attendance_status == record.status:
        return mark.decision
    return AttendanceAccountingMark.Decision.PENDING


@login_required
@user_passes_test(is_manager)
def dashboard(request):
    workplace = WorkplaceSettings.get_solo()
    today = timezone.localdate()
    view_mode = (request.GET.get("view") or "monthly").strip().lower()
    if view_mode not in {"monthly", "annual"}:
        view_mode = "monthly"

    default_year = today.year
    default_month = today.month
    if today.day <= 5:
        if default_month == 1:
            default_year -= 1
            default_month = 12
        else:
            default_month -= 1

    try:
        year = int(request.GET.get("year", default_year))
        month = int(request.GET.get("month", default_month))
        if month < 1 or month > 12:
            raise ValueError
    except (TypeError, ValueError):
        year, month = default_year, default_month

    users = attendance_calendar_users()

    def period_bounds(period_year, period_month):
        start_date = date(period_year, period_month, 6)
        if period_month == 12:
            end_date = date(period_year + 1, 1, 5)
        else:
            end_date = date(period_year, period_month + 1, 5)
        return start_date, end_date

    def totals_for(user_records):
        return {
            "total_late": sum(r.late_minutes or 0 for r in user_records),
            "total_early_leave": sum(r.early_leave_minutes or 0 for r in user_records),
            "total_overtime": sum(r.overtime_minutes or 0 for r in user_records),
            "leave_days": sum(1 for r in user_records if r.status == "leave"),
            "annual_leave_days": sum(1 for r in user_records if r.status == "annual_leave"),
            "sick_days": sum(1 for r in user_records if r.status == "sick"),
            "absent_days": sum(1 for r in user_records if r.status == "absent"),
        }

    period_start, period_end = period_bounds(year, month)
    records_qs = list(
        AttendanceRecord.objects
        .filter(work_date__range=(period_start, period_end))
        .select_related("user")
    )
    records = {(r.user_id, r.work_date): r for r in records_qs}

    can_mark_accounting = view_mode == "monthly" and has_full_access(request.user)
    extra_leave_visible = can_mark_accounting and request.GET.get("extra_leave") == "1"
    extra_leave_users = {}
    calendar_users = users
    markable = {}
    if can_mark_accounting:
        visible_ids = {user.pk for user in users}
        candidates = [r for r in records_qs if _accounting_candidate(r, today)]
        marks = {m.record_id: m for m in AttendanceAccountingMark.objects.filter(record_id__in=[r.pk for r in candidates])}
        for record in candidates:
            if record.user_id not in visible_ids and (record.status == "annual_leave" or record.pk in marks):
                extra_leave_users[record.user_id] = record.user
        if extra_leave_visible:
            calendar_users = [*users, *sorted(extra_leave_users.values(), key=lambda u: (u.get_full_name() or u.username).casefold())]
        allowed_ids = visible_ids | (extra_leave_users.keys() if extra_leave_visible else set())
        markable = {r.pk: _accounting_mark_state(r, marks.get(r.pk)) for r in candidates if r.user_id in allowed_ids}

    matrix_rows = []
    d = period_start
    while d <= period_end:
        cells = []
        for user in calendar_users:
            record = records.get((user.id, d))
            if user.pk in extra_leave_users and record and record.pk not in markable:
                record = None
            cells.append({
                "user": user, "record": record, "accounting": markable.get(record.pk) if record else None,
                "extra_empty": user.pk in extra_leave_users and record is None,
            })
        matrix_rows.append({"date": d, "is_weekend": d.weekday() >= 5, "cells": cells})
        d += timedelta(days=1)

    monthly_totals = []
    for user in users:
        user_records = [r for r in records_qs if r.user_id == user.id]
        monthly_totals.append({"user": user, **totals_for(user_records)})

    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
    next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)

    month_names = [
        "", "Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran",
        "Temmuz", "Ağustos", "Eylül", "Ekim", "Kasım", "Aralık",
    ]

    annual_rows = []
    annual_totals = []
    can_edit_period_notes = view_mode == "annual" and has_full_access(request.user)
    if view_mode == "annual":
        annual_start = date(year, 1, 6)
        annual_end = date(year + 1, 1, 5)
        annual_records = list(
            AttendanceRecord.objects
            .filter(work_date__range=(annual_start, annual_end))
            .select_related("user")
        )
        period_notes = {}
        if can_edit_period_notes:
            period_notes = {
                (entry.user_id, entry.period_start): entry
                for entry in AttendancePeriodNote.objects.filter(
                    user_id__in=[u.pk for u in users], period_start__range=(annual_start, annual_end)
                )
            }
        for period_month in range(1, 13):
            row_start, row_end = period_bounds(year, period_month)
            row_records = [r for r in annual_records if row_start <= r.work_date <= row_end]
            cells = []
            for user in users:
                user_records = [r for r in row_records if r.user_id == user.id]
                cells.append({"user": user, "period_note": period_notes.get((user.pk, row_start)), **totals_for(user_records)})
            annual_rows.append({
                "month": period_month,
                "month_name": month_names[period_month],
                "start": row_start,
                "end": row_end,
                "cells": cells,
            })
        for user in users:
            user_records = [r for r in annual_records if r.user_id == user.id]
            annual_totals.append({"user": user, **totals_for(user_records)})

    chosen_totals = monthly_totals if view_mode == "monthly" else annual_totals
    grand_totals = {
        key: sum(row[key] for row in chosen_totals)
        for key in ("total_late", "total_early_leave", "total_overtime", "leave_days", "annual_leave_days", "sick_days", "absent_days")
    }
    return render(request, "attendance_v2/dashboard.html", {
        "workplace": workplace,
        "users": users,
        "matrix_rows": matrix_rows,
        "monthly_totals": monthly_totals,
        "annual_rows": annual_rows,
        "annual_totals": annual_totals,
        "today": today,
        "year": year,
        "month": month,
        "month_name": month_names[month],
        "period_start": period_start,
        "period_end": period_end,
        "prev_year": prev_year,
        "prev_month": prev_month,
        "next_year": next_year,
        "next_month": next_month,
        "view_mode": view_mode,
        "can_edit": is_patron(request.user),
        "grand_totals": grand_totals,
        "can_mark_accounting": can_mark_accounting,
        "can_edit_period_notes": can_edit_period_notes,
        "period_note_colors": AttendancePeriodNote.Color.choices,
        "calendar_users": calendar_users,
        "has_extra_leave_users": bool(extra_leave_users),
        "extra_leave_visible": extra_leave_visible,
    })

@login_required
@require_POST
def save_period_note(request):
    def error(message, status):
        return JsonResponse({"ok": False, "message": message}, status=status)

    if not request.user.is_active or not has_full_access(request.user):
        return error("Bu işlem yalnızca Patron/Müdür için kullanılabilir.", 403)
    try:
        user_id = int(request.POST.get("user_id", ""))
        period_start = date.fromisoformat(request.POST.get("period_start", ""))
        if period_start.day != 6 or not 1 <= user_id <= 2147483647:
            raise ValueError
    except (TypeError, ValueError):
        return error("Geçersiz maaş dönemi veya personel.", 400)

    if user_id not in {u.pk for u in attendance_calendar_users()}:
        return error("Personel puantaj listesinde bulunamadı.", 404)
    note = request.POST.get("note", "").replace("\r\n", "\n").replace("\r", "\n").strip()
    color = request.POST.get("color", "")
    if len(note) > 180 or note.count("\n") > 2 or "\x00" in note:
        return error("En fazla 3 satır ve toplam 180 karakter yazabilirsin.", 400)
    if color not in AttendancePeriodNote.Color.values:
        return error("Geçersiz not rengi.", 400)
    if note or color:
        AttendancePeriodNote.objects.update_or_create(
            user_id=user_id, period_start=period_start,
            defaults={"note": note, "color": color, "updated_by": request.user},
        )
    else:
        AttendancePeriodNote.objects.filter(user_id=user_id, period_start=period_start).update(
            note="", color="", updated_by=request.user, updated_at=timezone.now(),
        )
    return JsonResponse({"ok": True, "note": note, "color": color})


@login_required
@require_POST
def mark_accounting(request):
    def error(message, status):
        return JsonResponse({"ok": False, "message": message}, status=status)

    if not request.user.is_active or not has_full_access(request.user):
        return error("Bu işlem yalnızca Patron/Müdür için kullanılabilir.", 403)
    decision = request.POST.get("decision")
    if decision not in AttendanceAccountingMark.Decision.values:
        return error("Geçersiz işaret.", 400)
    try:
        record_id = int(request.POST.get("record_id", ""))
        if record_id <= 0 or record_id > 2**63 - 1:
            raise ValueError
    except (ValueError, TypeError):
        return error("Geçersiz kayıt.", 400)

    with transaction.atomic():
        record = AttendanceRecord.objects.select_for_update().filter(pk=record_id).first()
        if record is None:
            return error("Puantaj kaydı bulunamadı.", 404)
        if not _accounting_candidate(record, timezone.localdate()):
            return error("Bu gün işaretlenemez.", 400)
        if request.POST.get("attendance_status") != record.status:
            return error("Günün puantaj durumu değişmiş. Sayfayı yenileyip tekrar deneyin.", 409)
        if decision == AttendanceAccountingMark.Decision.REPORTED and record.status != "annual_leave":
            return error("Yalnızca yıllık izin kaydı bildirildi olarak işaretlenebilir.", 400)
        existing = AttendanceAccountingMark.objects.filter(record=record).first()
        previous = _accounting_mark_state(record, existing)
        if request.POST.get("expected_decision") != previous and decision != previous:
            return error("Muhasebe işareti değişmiş. Sayfayı yenileyip tekrar deneyin.", 409)
        if (previous != AttendanceAccountingMark.Decision.PENDING
                and decision not in {previous, AttendanceAccountingMark.Decision.PENDING}):
            return error("Önce mevcut işareti kaldırın.", 409)
        if decision != previous:
            AttendanceAccountingMark.objects.update_or_create(record=record, defaults={
                "decision": decision, "attendance_status": record.status, "marked_by": request.user,
            })
            LogEntry.objects.create(
                user_id=request.user.pk,
                content_type=ContentType.objects.get_for_model(AttendanceAccountingMark),
                object_id=str(record.pk),
                object_repr=f"{record.user_id} · {record.work_date}",
                action_flag=CHANGE,
                change_message=json.dumps({
                    "source": "attendance_accounting_mark", "old": previous, "new": decision,
                }),
            )

    return JsonResponse({
        "ok": True, "decision": decision,
        "label": AttendanceAccountingMark.Decision(decision).label,
    })


@login_required
@user_passes_test(is_patron)
@require_POST
def edit_record(request):
    user = request.user
    allowed = user.is_active and (user.is_superuser or user.groups.filter(name__iexact="patron").exists() or user.groups.filter(name__iexact="mudur").exists())
    if not allowed:
        return JsonResponse({"ok": False, "message": "Yalnızca patron veya müdür hesabı bu işlemi onaylayabilir."}, status=403)
    approver = user
    workplace = WorkplaceSettings.get_solo(); target_user = get_object_or_404(User, pk=request.POST.get("user_id"))
    try: work_date = date.fromisoformat(request.POST.get("work_date", ""))
    except ValueError: return JsonResponse({"ok": False, "message": "Geçersiz tarih."}, status=400)
    status = (request.POST.get("status") or "worked").strip(); valid_statuses = {choice[0] for choice in AttendanceRecord.STATUS_CHOICES}
    if status not in valid_statuses: return JsonResponse({"ok": False, "message": "Geçersiz durum."}, status=400)
    check_in_text = (request.POST.get("check_in") or "").strip(); check_out_text = (request.POST.get("check_out") or "").strip(); note = (request.POST.get("note") or "").strip(); uploaded_report = request.FILES.get("report_image")
    remove_report = request.POST.get("remove_report_image") == "1"
    record = AttendanceRecord.objects.filter(user=target_user, work_date=work_date).first()
    if not check_in_text and not check_out_text and status == "worked" and not note and not uploaded_report and not record: return JsonResponse({"ok": True, "message": "Değişiklik yok."})
    old_values = {"status": record.status if record else None, "check_in": record.check_in.isoformat() if record and record.check_in else None, "check_out": record.check_out.isoformat() if record and record.check_out else None, "note": record.note if record else None}
    old_values["has_report_image"] = bool(record and record.report_image_url)
    if status != "absent":
        from .absence_service import AUTO_ABSENCE_NOTE
        if note == AUTO_ABSENCE_NOTE:
            note = ""
    record, _ = AttendanceRecord.objects.get_or_create(user=target_user, work_date=work_date); record.status = status; record.note = note
    if status in {"worked", "leave"}:
        try:
            record.check_in = _local_dt(work_date, datetime.strptime(check_in_text, "%H:%M").time()) if check_in_text else None
            record.check_out = _local_dt(work_date, datetime.strptime(check_out_text, "%H:%M").time()) if check_out_text else None
        except ValueError: return JsonResponse({"ok": False, "message": "Saat formatı hatalı."}, status=400)
    else: record.check_in = None; record.check_out = None
    if uploaded_report:
        try: record.report_image_url = _upload_report_image(uploaded_report, target_user.id, work_date)
        except Exception as exc: return JsonResponse({"ok": False, "message": f"Rapor görseli yüklenemedi: {exc}"}, status=500)
    elif remove_report:
        # Remove the attachment from this record, not the underlying stored object.
        record.report_image_url = ""
    if record.checkout_forgotten and (record.check_out or status != "worked"):
        record.checkout_forgotten_resolved_at = timezone.now()
        record.checkout_forgotten_resolved_by = request.user
    elif record.checkout_forgotten:
        # Çıkış hâlâ boşsa kayıt çözülmüş sayılmaz.
        record.checkout_forgotten_resolved_at = None
        record.checkout_forgotten_resolved_by = None
    _recalculate(record, workplace)
    with transaction.atomic():
        record.save()
        LogEntry.objects.create(
            user_id=approver.pk,
            content_type=ContentType.objects.get_for_model(AttendanceRecord),
            object_id=str(record.pk),
            object_repr=f"{target_user.username} - {work_date}",
            action_flag=CHANGE,
            change_message=json.dumps({
                "source": "manual_attendance_edit",
                "approved_by": approver.username,
                "session_user": request.user.username,
                "employee": target_user.username,
                "date": str(work_date),
                "old": old_values,
                "new": {"status": record.status, "check_in": record.check_in.isoformat() if record.check_in else None, "check_out": record.check_out.isoformat() if record.check_out else None, "note": record.note, "has_report_image": bool(record.report_image_url)}
            }, ensure_ascii=False),
        )
    return JsonResponse({"ok": True, "message": "Puantaj kaydı güncellendi."})


@login_required
@user_passes_test(is_patron)
@require_POST
def save_workplace(request):
    workplace = WorkplaceSettings.get_solo()
    try: lat = float(request.POST.get("latitude")); lon = float(request.POST.get("longitude"))
    except (TypeError, ValueError): return JsonResponse({"ok": False, "message": "Konum alınamadı."}, status=400)
    location_slot = (request.POST.get("location_slot") or "primary").strip()
    if location_slot in {"second", "secondary"}:
        workplace.second_latitude = lat
        workplace.second_longitude = lon
    else:
        workplace.latitude = lat
        workplace.longitude = lon
    workplace.save(); return JsonResponse({"ok": True, "message": "İşyeri konumu kaydedildi."})


@login_required
@user_passes_test(is_manager)
def month_report(request, user_id, year=None, month=None):
    target_user = get_object_or_404(User, pk=user_id); today = timezone.localdate(); year = year or today.year; month = month or today.month
    last_day = monthrange(year, month)[1]; start = date(year, month, 1); end = date(year, month, last_day); workplace = WorkplaceSettings.get_solo()
    records = AttendanceRecord.objects.filter(user=target_user, work_date__range=(start, end)).order_by("work_date")
    totals = {"late": sum(r.late_minutes or 0 for r in records), "early_leave": sum(r.early_leave_minutes or 0 for r in records), "overtime": sum(r.overtime_minutes or 0 for r in records), "leave": records.filter(status="leave").count(), "annual_leave": records.filter(status="annual_leave").count(), "sick": records.filter(status="sick").count(), "absent": records.filter(status="absent").count()}
    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1); next_year, next_month = (year + 1, 1) if month == 12 else (year, month + 1)
    by_date = {record.work_date: record for record in records}
    days = [{"date": day, "record": by_date.get(day)} for day in (
        start + timedelta(days=offset) for offset in range(last_day)
    )]
    return render(request, "attendance_v2/month_report.html", {"target_user": target_user, "records": records, "totals": totals,
        "days": days, "weekday_count": sum(row["date"].weekday() < 5 for row in days), "year": year, "month": month, "prev_year": prev_year, "prev_month": prev_month, "next_year": next_year, "next_month": next_month, "workplace": workplace})