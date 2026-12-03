from datetime import date

from django import template
from django.utils import timezone


register = template.Library()


@register.simple_tag
def moli_yilbasi_susu():
    today = timezone.localdate()
    return date(2026, 12, 3) <= today < date(2027, 1, 2)
