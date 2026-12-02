from functools import wraps
from django.http import HttpResponseForbidden
from .models import UserAccess


FULL_ACCESS_GROUPS = {"patron", "mudur"}


def get_access(user):
    if not getattr(user, 'is_authenticated', False):
        return None
    access, _ = UserAccess.objects.get_or_create(user=user)
    return access


def has_full_access(user):
    if not getattr(user, 'is_authenticated', False):
        return False
    if user.is_superuser:
        return True

    # The same User instance is reused throughout a request (view + templates).
    # Cache this stable role check on that instance so repeated permission
    # filters do not issue the same auth_group query over and over.
    cached = getattr(user, "_full_access_cache", None)
    if cached is not None:
        return cached
    result = user.groups.filter(name__in=FULL_ACCESS_GROUPS).exists()
    user._full_access_cache = result
    return result


def has_access(user, permission_name):
    if not getattr(user, 'is_authenticated', False):
        return False
    if has_full_access(user):
        return True
    access = get_access(user)
    return bool(getattr(access, permission_name, False))


def access_required(permission_name):
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            if not has_access(request.user, permission_name):
                return HttpResponseForbidden('Bu bölüme erişim yetkiniz yok.')
            return view_func(request, *args, **kwargs)
        return wrapped
    return decorator


def has_feature_access(user, feature_key):
    if not getattr(user, "is_authenticated", False):
        return False
    if has_full_access(user):
        return True
    from .permission_registry import FEATURES
    access = get_access(user)
    explicit = access.feature_permissions or {}
    if feature_key in explicit:
        return bool(explicit[feature_key])
    meta = FEATURES.get(feature_key) or {}
    fallback = meta.get("fallback")
    if fallback is None:
        return feature_key not in {"orders.invoice_transfer", "planning.edit_calendar"}
    return bool(getattr(access, fallback, False))


def data_scope_value(user, key, default="all"):
    if not getattr(user, "is_authenticated", False):
        return default
    if has_full_access(user):
        return "all"
    access = get_access(user)
    scope = access.data_scope or {}
    return scope.get(key, default)


def order_scope_allows(user, order):
    value = data_scope_value(user, "orders")
    if value == "active_only":
        return bool(getattr(order, "is_active", False))
    return True


def customer_scope_allows(user, customer):
    value = data_scope_value(user, "customers")
    if value == "active_only":
        return bool(getattr(customer, "aktif", False))
    return True


def can_view_workshop_live(user):
    """Atölye Canlı Durum: Tahir or patron/mudur only."""
    if not getattr(user, "is_authenticated", False):
        return False
    return (user.username or "").strip().casefold() == "tahir" or has_full_access(user)


# MoliApp employee account IDs explicitly authorized for production materials.
PRODUCTION_MATERIAL_USER_IDS = frozenset({8, 10, 14, 15, 19})


def can_use_production_material(user):
    return (
        getattr(user, "is_authenticated", False)
        and user.is_active
        and user.pk in PRODUCTION_MATERIAL_USER_IDS
        and has_feature_access(user, "orders.update_production")
    )
