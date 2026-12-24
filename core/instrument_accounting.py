"""Manual BizimHesap reconciliation, independent of instrument status and exports."""
from django.db.models import OuterRef, Q, Subquery

from .instrument_models import InstrumentMovement

LABELS = {"IN": "Giriş", "OUT": "Ciro / Çıkış"}


def mark_action(direction):
    return f"BH_{direction}_MARKED"


def undo_action(direction):
    return f"BH_{direction}_UNMARKED"


def annotate_bookkeeping(records):
    annotations = {}
    for direction in LABELS:
        events = InstrumentMovement.objects.filter(
            instrument_id=OuterRef("pk"), action__in=(mark_action(direction), undo_action(direction))
        )
        annotations[f"bh_{direction.lower()}_action"] = Subquery(events.values("action")[:1])
    return records.annotate(**annotations)


def pending_bookkeeping():
    return (
        Q(direction="IN") & (Q(bh_in_action__isnull=True) | ~Q(bh_in_action=mark_action("IN")))
    ) | (
        (Q(direction="OUT") | (Q(direction="IN", given_date__isnull=False) & ~Q(given_to="")))
        & (Q(bh_out_action__isnull=True) | ~Q(bh_out_action=mark_action("OUT")))
    )


def applicable(record, direction):
    if direction == "IN":
        return record.direction == "IN"
    return record.direction == "OUT" or (
        record.direction == "IN" and record.given_date is not None and bool(record.given_to)
    )


def material_fields(record, direction):
    if not record or not applicable(record, direction):
        return None
    family = "Çek" if record.kind in {"CHECK", "CK_CUST", "CK_END", "CK_OWN"} else "Senet"
    common = (
        family, record.direction, record.customer_id, record.document_number,
        record.bank, record.amount, record.currency, record.due_date,
    )
    if direction == "IN":
        return (*common, record.transaction_date)
    return (*common, record.given_date, record.given_to, record.supplier_id, record.transaction_date if record.direction == "OUT" else None)


def snapshot(record):
    return {direction: material_fields(record, direction) for direction in LABELS}


def latest_action(record, direction):
    return record.movements.filter(
        action__in=(mark_action(direction), undo_action(direction))
    ).values_list("action", flat=True).first()


def log_mark(record, direction, actor, *, marked, reason=""):
    action = mark_action(direction) if marked else undo_action(direction)
    label = LABELS[direction]
    text = f"BizimHesap • {label}: " + (
        "Elle işlendi olarak işaretlendi." if marked else reason or "İşaret geri alındı."
    )
    return InstrumentMovement.objects.create(instrument=record, action=action, actor=actor, description=text)


def recheck_edited_movements(record, before, actor):
    for direction, previous in before.items():
        if previous != material_fields(record, direction) and latest_action(record, direction) == mark_action(direction):
            log_mark(record, direction, actor, marked=False, reason="İşlem bilgisi değişti; tekrar kontrol edilmeli.")
