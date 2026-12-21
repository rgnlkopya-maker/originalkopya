import json
from functools import wraps
from uuid import UUID

from django.db import transaction
from django.http import HttpResponse, JsonResponse

from operation_receipts.models import OperationReceipt


def json_ok(response):
    if not (200 <= response.status_code < 300) or not response.get("Content-Type", "").startswith("application/json"):
        return False
    try:
        payload = json.loads(response.content)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("ok") is True


def replay_operation(scope, *, success, allowed=None):
    """Keep the write and its replay receipt in the same database transaction.

    Use only on POST handlers with a known successful JSON or redirect response.
    A key belongs to one user, action and resource URL, not to order contents.
    Missing keys preserve compatibility with existing clients.
    """
    def decorate(view):
        @wraps(view)
        def guarded(request, *args, **kwargs):
            if request.method != "POST" or not request.user.is_authenticated or (
                allowed is not None and not allowed(request)
            ):
                return view(request, *args, **kwargs)
            key = request.headers.get("X-Operation-Id")
            if key is None and request.content_type != "application/json":
                key = request.POST.get("_operation_id")
            if not key:
                return view(request, *args, **kwargs)
            try:
                operation_id = UUID(key)
            except (TypeError, ValueError):
                return JsonResponse({"ok": False, "error": "İşlem numarası geçersiz. Sayfayı yenileyin."}, status=400)

            with transaction.atomic():
                receipt, created = OperationReceipt.objects.get_or_create(
                    actor_id=request.user.pk, scope=f"{scope}:{request.path_info}",
                    operation_id=operation_id,
                )
                if not created:
                    if receipt.destination:
                        response = HttpResponse(status=receipt.status, headers={"Location": receipt.destination})
                    else:
                        response = JsonResponse(receipt.payload, safe=isinstance(receipt.payload, dict), status=receipt.status)
                    response["X-Operation-Replayed"] = "1"
                    return response
                response = view(request, *args, **kwargs)
                if not success(response):
                    receipt.delete()
                    return response
                if response.status_code in (301, 302, 303, 307, 308) and response.get("Location"):
                    receipt.destination = response["Location"]
                elif response.get("Content-Type", "").startswith("application/json"):
                    receipt.payload = json.loads(response.content)
                else:
                    # Never record an arbitrary HTML response, e.g. a form error.
                    receipt.delete()
                    return response
                receipt.status = response.status_code
                receipt.save(update_fields=["status", "destination", "payload"])
                return response

        return guarded

    return decorate
