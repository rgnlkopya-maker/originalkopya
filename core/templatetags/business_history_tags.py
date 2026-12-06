from django import template
from core.business_history import can_view_history

register = template.Library()


@register.simple_tag
def can_view_business_history(request):
    return can_view_history(request)
