from datetime import date
from zoneinfo import ZoneInfo

from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Q, TextField
from django.db.models.functions import Cast
from django.http import HttpResponseForbidden
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .business_history import SPECS, can_view_history
from .business_history_models import BusinessChange


def _day(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


@login_required
@require_safe
@never_cache
def business_history(request):
    if not can_view_history(request):
        return HttpResponseForbidden("Bu sayfayı yalnızca patron ve müdür hesapları görebilir.")
    query = request.GET.get("q", "").strip()[:120]
    action = request.GET.get("action", "")
    start = _day(request.GET.get("start", ""))
    end = _day(request.GET.get("end", ""))
    categories = sorted({category for category, _ in SPECS.values()})
    category = request.GET.get("category", "")
    entries = BusinessChange.objects.all()
    if category in categories:
        entries = entries.filter(category=category)
    if query:
        entries = entries.annotate(history_fields_text=Cast("fields", TextField())).filter(Q(history_fields_text__icontains=query) | Q(category__icontains=query) | Q(actor__icontains=query) | Q(preview_actor__icontains=query) |
                                 Q(record_ref__icontains=query) | Q(record_label__icontains=query))
    if action in {"added", "edited", "deleted"}:
        entries = entries.filter(action=action)
    with timezone.override(ZoneInfo("Europe/Istanbul")):
        if start:
            entries = entries.filter(created_at__date__gte=start)
        if end:
            entries = entries.filter(created_at__date__lte=end)
        page = Paginator(entries, 40).get_page(request.GET.get("page"))
        params = request.GET.copy()
        params.pop("page", None)
        return render(request, "core/business_history.html", {
            "entries": page, "categories": categories, "selected_category": category, "query": query, "selected_action": action, "start": start, "end": end,
            "page_params": params.urlencode(),
        })
