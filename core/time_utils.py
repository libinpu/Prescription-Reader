from datetime import datetime
from zoneinfo import ZoneInfo


INDIA_TIME_ZONE = ZoneInfo('Asia/Kolkata')


def india_now():
    return datetime.now(INDIA_TIME_ZONE)


def india_now_naive():
    return india_now().replace(tzinfo=None)


def india_today():
    return india_now().date()
