from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from app_settings.access import has_full_access


@login_required
@never_cache
@require_safe
def retail_preview(request):
    if not has_full_access(request.user):
        raise PermissionDenied
    return render(request, "core/retail_preview.html")
