"""MoliApp Push alert using the exact work intervals shown in Atölye Canlı."""
import logging
from datetime import datetime, timedelta

from django.contrib.auth import get_user_model
from django.db import close_old_connections, connections, transaction
from django.urls import reverse
from django.utils import timezone

from app_settings.access import can_view_workshop_live
from .models import OrderEvent, ProductionStageControlExclusion, PushSubscription, WorkshopDurationAlert
from .push_views import send_push_to_user
from .services.embellishment import EMBELLISHMENT_STAGES
from .workshop_live_views import LOCAL_STAGES, get_open_work

logger = logging.getLogger(__name__)
POLL_SECONDS = 30
THRESHOLD = timedelta(hours=2)
MAX_DELAY = timedelta(minutes=5)
MIN_RETRY = timedelta(minutes=1)
TARGET_PK = 19
TARGET_USERNAME = "Mehmet Şener"
DELIVERY_TTL_SECONDS = 30 * 60
ALERT_TITLE = "Süsleme süresi 2 saati geçti"
STAGES = frozenset(LOCAL_STAGES.keys() & EMBELLISHMENT_STAGES)


def threshold_time(sessions, now):
    remaining = THRESHOLD
    for session in sessions:
        start = datetime.fromisoformat(session["start"])
        end = min(datetime.fromisoformat(session["end"]), now) if session["end"] else now
        worked = end - start
        if worked <= timedelta(0):
            continue
        if worked > remaining:
            return start + remaining
        remaining -= worked
    return None


def still_open(row):
    event = (
        OrderEvent.objects.filter(
            event_type="stage", stage=row["stage"], order_id=row["order"].pk,
            order__is_active=True, value__in=("basladi", "bitti", "beklemede"),
        ).exclude(order__siparis_tipi="MALZEME")
        .order_by("-timestamp", "-id").values_list("pk", flat=True).first()
    )
    return event == row["event_id"] and not ProductionStageControlExclusion.objects.filter(
        order_id=row["order"].pk, control_type=f"workshop_{event}",
    ).exists()


def claim_alert(event_id, now):
    # The unique event key and row lock cover worker/redeploy overlap.
    with transaction.atomic():
        state, _ = WorkshopDurationAlert.objects.select_for_update().get_or_create(event_id=event_id)
        if state.sent_at or (state.last_attempt_at and now - state.last_attempt_at < MIN_RETRY):
            return False
        state.last_attempt_at = now
        state.save(update_fields=["last_attempt_at"])
        return True


def workshop_alert_recipient():
    target = get_user_model().objects.filter(pk=TARGET_PK, username=TARGET_USERNAME, is_active=True).first()
    return target if target and can_view_workshop_live(target) else None


def send_workshop_duration_push(target, body, key, *, test=False):
    return send_push_to_user(
        user=target,
        title=f"[TEST] {ALERT_TITLE}" if test else ALERT_TITLE,
        body=body,
        url=reverse("workshop_live"),
        tag=f"moli-workshop-duration-{key}",
        ttl=DELIVERY_TTL_SECONDS,
    )


def check_duration_alerts(now=None):
    now = now or timezone.now()
    target = workshop_alert_recipient()
    if not target:
        return {"state": "recipient_unavailable"}
    if not PushSubscription.objects.filter(user=target).exists():
        return {"state": "no_push_devices"}

    # Only recent threshold crossings qualify; don't notify about a backlog on rollout.
    rows = get_open_work(now, STAGES)
    delivered = 0
    for row in rows:
        crossed = threshold_time(row["work_sessions"], now)
        if not crossed or now - crossed > MAX_DELAY:
            continue
        if not still_open(row) or not claim_alert(row["event_id"], now):
            continue
        count = send_workshop_duration_push(
            target, f"Sipariş {row['order'].siparis_numarasi} · {row['stage_name']}", row["event_id"]
        )
        if count:
            WorkshopDurationAlert.objects.filter(event_id=row["event_id"]).update(sent_at=timezone.now())
        delivered += count
        logger.warning("Workshop duration alert: event=%s push_accepted=%s", row["event_id"], count)
    return {"state": "ok", "checked": len(rows), "accepted": delivered}


def run_alert_loop(stop):
    last_state = None
    while not stop.is_set():
        try:
            close_old_connections()
            result = check_duration_alerts()
            if result["state"] != last_state:
                logger.warning("Workshop duration monitor: %s", result)
                last_state = result["state"]
        except Exception:
            logger.exception("Workshop duration check failed")
        finally:
            connections.close_all()
        stop.wait(POLL_SECONDS)
