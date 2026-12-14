from datetime import datetime, time
from zoneinfo import ZoneInfo

from django.utils import timezone


INDIA_TIME_ZONE = ZoneInfo('Asia/Kolkata')


def india_now():
    return datetime.now(INDIA_TIME_ZONE)


def india_now_naive():
    return india_now().replace(tzinfo=None)


def india_today():
    return india_now().date()


def format_time_ampm(value):
    """Render a time as ASCII 12-hour text, without changing its stored value."""
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value, INDIA_TIME_ZONE)
        value = value.time()
    elif isinstance(value, str):
        try:
            value = datetime.strptime(value[:5], '%H:%M').time()
        except ValueError:
            return value
    if not isinstance(value, time):
        return ''
    hour = value.hour % 12 or 12
    suffix = 'AM' if value.hour < 12 else 'PM'
    return f'{hour}:{value.minute:02d} {suffix}'


def format_time_spoken(value):
    """Readable reminder wording such as 8 o'clock in the morning."""
    if isinstance(value, datetime):
        if timezone.is_aware(value):
            value = timezone.localtime(value, INDIA_TIME_ZONE)
        value = value.time()
    elif isinstance(value, str):
        try:
            value = datetime.strptime(value[:5], '%H:%M').time()
        except ValueError:
            return value
    if not isinstance(value, time):
        return ''
    hour = value.hour % 12 or 12
    period = 'morning' if value.hour < 12 else 'afternoon' if value.hour < 17 else 'evening'
    if value.minute == 0:
        return f"{hour} o'clock in the {period}"
    return f'{hour}:{value.minute:02d} in the {period}'
