"""Per-order sewing transitions and production panel labels."""
from dataclasses import dataclass

from django.db.models import Q

from core.models import OrderEvent

MAIN_TO_HELP = {
    "dikim_durum": "dikim_yardim",
    "ust_etek_dikimi": "ust_etek_dikimi_yardim",
}
HELP_TO_MAIN = {v: k for k, v in MAIN_TO_HELP.items()}
PITPIT_STAGES = {"beden_pitpit": "Beden Pıtpıt", "etek_pitpit": "Etek Pıtpıt"}
SEWING_SUBSTAGES = {
    "beden_dikimi": "Beden Dikimi", "cikma_etek_dikimi": "Çıkma Etek Dikimi",
    "aparat_dikimi": "Aparat", **PITPIT_STAGES,
}
# These stages have individually named start and resume statuses in the enhanced list.
DETAILED_SEWING_STAGES = {"cikma_etek_dikimi", *PITPIT_STAGES}
SEWING_PANELS = {
    "dikim_durum": ("Komple Dikim", "Dikim", "Dikim", "sıraya_alındı"),
    "beden_dikimi": ("Beden Dikimi", "Beden Dikimi", "Beden Dikimi", "siraya_alindi"),
    "ust_etek_dikimi": ("Üst Etek Dikimi", "Üst Etek Dikim", "Üst Etek Dikimi", "siraya_alindi"),
    "cikma_etek_dikimi": ("Çıkma Etek Dikimi", "Çıkma Etek Dikimi", "Çıkma Etek Dikimi", "siraya_alindi"),
    "aparat_dikimi": ("Aparat", "Aparat", "Aparat", "siraya_alindi"),
    **{stage: (name, name, name, "siraya_alindi") for stage, name in PITPIT_STAGES.items()},
}
SEWING_STAGES = MAIN_TO_HELP.keys() | HELP_TO_MAIN.keys() | SEWING_SUBSTAGES.keys()
LABELS = {"dikim_durum": "Dikim", "ust_etek_dikimi": "Üst Etek Dikimi", **SEWING_SUBSTAGES}


def sewing_panel_labels(stage):
    heading, queue_name, name, queue_value = SEWING_PANELS[stage]
    if stage == "cikma_etek_dikimi":
        return (heading, f"{queue_name} Sırasına Alındı", "Çıkma Etek Dikmeye Başlandı",
                f"{name} Beklemeye Alındı", "Çıkma Etek Dikimine Tekrar Başladım",
                f"{name} Bitti", queue_value)
    return (heading, f"{queue_name} Sırasına Alındı", f"{name} Başladı",
            f"{name} Beklemeye Alındı", f"Tekrar {name} Başladı", f"{name} Bitti", queue_value)


def sewing_substage_label(stage, value, description=None):
    if stage not in SEWING_SUBSTAGES:
        return None
    index = {"siraya_alindi": 1, "sıraya_alındı": 1, "basladi": 2, "beklemede": 3, "bitti": 5}.get(value)
    if value == "basladi" and (description or "").strip() == "Tekrar Başladım":
        index = 4
    return sewing_panel_labels(stage)[index] if index is not None else None
ACTIVITY_VALUES = ("basladi", "beklemede", "bitti")


@dataclass
class Warning:
    message: str


def later_than(event):
    return Q(timestamp__gt=event.timestamp) | Q(timestamp=event.timestamp, pk__gt=event.pk)


def sewing_warning(order, user, stage, value, description, is_manager):
    is_help = stage in HELP_TO_MAIN
    main = HELP_TO_MAIN.get(stage, stage)
    label = LABELS[main]
    help_stage = MAIN_TO_HELP.get(main)
    if is_help and value not in {"basladi", "bitti"}:
        return Warning("Dikim yardımında Yardım Etmeye Başladım ve Yardımı Bitirdim butonlarını kullanın.")
    if value in {"siraya_alindi", "sıraya_alındı"}:
        return None  # Queue events are not working time.
    if value not in ACTIVITY_VALUES and not (stage == "dikim_durum" and value == "kismi_bitti"):
        return Warning("Bu dikim işlemi desteklenmiyor.")

    base = OrderEvent.objects.filter(order=order, event_type="stage")
    last_finish = base.filter(stage=main, value="bitti").order_by("-timestamp", "-id").first()
    own = base.filter(user=user.username, value__in=ACTIVITY_VALUES)
    if last_finish:
        own = own.filter(later_than(last_finish))
    own_main = own.filter(stage=main).order_by("-timestamp", "-id").first()
    own_help = own.filter(stage=help_stage).order_by("-timestamp", "-id").first() if help_stage else None
    own_state = own_main.value if own_main else None
    if own_state == "basladi":
        latest_main = base.filter(stage=main, value__in=ACTIVITY_VALUES).order_by("-timestamp", "-id").first()
        if latest_main and latest_main.value == "beklemede" and latest_main.user != user.username:
            before_pause = base.filter(stage=main, value__in=ACTIVITY_VALUES).exclude(
                later_than(latest_main) | Q(pk=latest_main.pk)
            ).order_by("-timestamp", "-id").first()
            if before_pause and before_pause.pk == own_main.pk:
                own_state = "beklemede"  # A manager paused this worker's current task.

    if value == "kismi_bitti":
        if own_state != "basladi":
            return Warning("Kısmi dikim kaydetmek için önce bu siparişte dikime başlamalısınız.")
        if not (description or "").strip():
            return Warning("Kısmi dikimde tamamlanan parçayı yazmalısınız.")
        return None

    if is_help and value == "bitti":
        if not own_help or own_help.value != "basladi":
            return Warning(f"Yardımı bitirmek için önce {label} bölümünde Yardım Etmeye Başladım işlemini yapmalısınız.")
    elif not is_help:
        if value == "bitti" and not is_manager:
            if own_state == "beklemede":
                return Warning("Beklemeye aldığınız işi bitirmeden önce Tekrar Başladım işlemini yapmalısınız.")
            if not ((own_state == "basladi") or
                    (own_help and own_help.value in {"basladi", "bitti"})):
                activity = f"{label} işine veya yardımına" if help_stage else f"{label} işine"
                return Warning(f"Önce bu siparişte {activity} başlamalısınız.")
        if value == "beklemede" and not is_manager and (own_state != "basladi"):
            return Warning(f"Beklemeye almak için önce bu siparişte {label} işine başlamalısınız.")
        if value == "basladi":
            if (description or "").strip() == "Tekrar Başladım":
                if own_state != "beklemede":
                    return Warning("Tekrar Başladım işlemi için önce bu işi beklemeye almalısınız.")
            elif own_state == "beklemede":
                return Warning("Beklemeye aldığınız işe Tekrar Başladım butonuyla devam etmelisiniz.")

    return None


def close_sewing_helpers(order, main):
    """Finish only the helpers for this stage, without touching existing rows."""
    seen = set()
    help_stage = MAIN_TO_HELP[main]
    events = OrderEvent.objects.filter(
        order=order, event_type="stage", stage=help_stage, value__in=ACTIVITY_VALUES,
    ).order_by("-timestamp", "-id")
    for event in list(events):
        if event.user in seen:
            continue
        seen.add(event.user)
        if event.value in {"basladi", "beklemede"}:
            OrderEvent.objects.create(
                order=order, user=event.user, stage=help_stage, value="bitti",
                aciklama=f"{LABELS[main]} tamamlandığı için yardım otomatik kapatıldı.",
                event_type="stage", adet=order.adet or 1,
            )
