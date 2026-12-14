from django import template

from core.time_utils import format_time_ampm

register = template.Library()


@register.filter
def time_ampm(value):
    return format_time_ampm(value)
