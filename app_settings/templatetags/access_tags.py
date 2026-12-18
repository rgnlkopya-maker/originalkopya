import re
from types import SimpleNamespace

from django import template

from app_settings.access import has_access, has_feature_access, has_full_access, can_view_workshop_live
from app_settings.access import can_use_production_material
from core.services.embellishment import EMBELLISHMENT_SUBSTAGES, embellishment_label
from core.services.sewing_rules import SEWING_PANELS, sewing_panel_labels, sewing_substage_label
from app_settings.models import SystemSettings
from app_settings.middleware import staff_break_active

register = template.Library()


@register.filter
def can(user, permission_name):
    return has_access(user, permission_name)


@register.filter
def can_feature(user, feature_key):
    return has_feature_access(user, feature_key)


@register.filter
def is_management(user):
    return has_full_access(user)


@register.filter
def can_workshop_live(user):
    return can_view_workshop_live(user)


@register.simple_tag
def staff_access_enabled():
    return SystemSettings.get_solo().staff_access_enabled


@register.simple_tag
def staff_break_is_active():
    return staff_break_active()


@register.filter
def can_archive_documents(user):
    from core.document_archive_views import can_access_archive
    return can_access_archive(user)

@register.simple_tag
def production_panel_sections(user):
    """Choose visible cards; write permissions and order locks remain unchanged."""
    all_sections = {key: True for key in ("material", "cut", "sew", "embellish", "ready", "ship", "common")}
    off = dict.fromkeys(all_sections, False)
    if not has_feature_access(user, "orders.update_production"):
        return off
    all_sections["material"] = can_use_production_material(user)
    if has_full_access(user):
        return all_sections

    # Account-specific display preference; do not alter the job or access grants.
    if user.pk == 10:
        visible = {"material", "embellish", "common"}
        return {name: enabled and name in visible for name, enabled in all_sections.items()}

    task = getattr(getattr(user, "userprofile", None), "gorev", "") or ""
    roles = set(re.split(r"[,;/+|\s]+", task.strip().casefold()))
    mapped = {
        "kesim": {"cut"},
        "dikim": {"sew"},
        "susleme": {"embellish"},
        "süsleme": {"embellish"},
        "hazir": {"ready"},
        "hazır": {"ready"},
        "sevkiyat": {"ship"},
        "nakis": set(),
        "nakış": set(),
    }
    # Profiles outside the configured production roles keep today's UI so they
    # don't lose working buttons without an explicit assignment.
    if not roles or not roles.issubset(mapped):
        return all_sections
    visible = {"common"}.union(*(mapped[role] for role in roles))
    return {name: all_sections[name] if name == "material" else name in visible for name in all_sections}


@register.simple_tag
def embellishment_substages():
    return EMBELLISHMENT_SUBSTAGES.items()


@register.simple_tag
def sewing_panels():
    return [(stage, sewing_panel_labels(stage)) for stage in SEWING_PANELS]


@register.filter
def production_substage_event_label(event):
    return (sewing_substage_label(event.stage, event.value, event.aciklama)
            or embellishment_label(event.stage, event.value, event.aciklama))


@register.filter
def shipping_boxes_allowed(user):
    from core.shipping_box_views import can_use_shipping_boxes
    return can_use_shipping_boxes(user)


@register.simple_tag
def production_timeline_rows(order, events):
    """Show the existing packing membership alongside production history without writing an event."""
    rows = [event for event in reversed(list(events or ())) if event.event_type == "stage"]
    packed = getattr(order, "shipping_box_item", None)
    if packed:
        rows.append(SimpleNamespace(
            event_type="packing",
            timestamp=packed.packed_at,
            box_name=packed.box.display_name,
        ))
        rows.sort(key=lambda row: row.timestamp)
    return rows
