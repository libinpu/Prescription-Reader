from datetime import datetime, timedelta

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, Q

from core.inventory_services import medicine_stock_days_left
from core.models import InventoryBatch, Medicine, NotificationPreferences, ReminderNotificationLog
from core.time_utils import INDIA_TIME_ZONE, india_now, india_now_naive
from core.twilio_service import TwilioDeliveryError, send_message


def _sms_body(event_type, medicine, include_name):
    if event_type == 'low_stock':
        if include_name:
            return f'Medicine stock for {medicine.medicine_name} is low. Please refill soon.'
        return 'Medicine stock is low. Please refill soon.'
    if include_name:
        if medicine.inventory_batches.filter(is_archived=False, current_quantity__gt=0, expiry_date__lt=india_now().date()).exists():
            return f'Stock for {medicine.medicine_name} has expired. Please check it with your pharmacist.'
        return f'Stock for {medicine.medicine_name} is expiring soon. Please check your medicine.'
    if medicine.inventory_batches.filter(is_archived=False, current_quantity__gt=0, expiry_date__lt=india_now().date()).exists():
        return 'Medicine stock has expired. Please check it with your pharmacist.'
    return 'Medicine stock is expiring soon. Please check your medicine.'


def _send_alert(medicine, event_type, today):
    preferences = NotificationPreferences.objects.filter(user_id=medicine.user_id).first()
    if not (preferences and preferences.phone_number and preferences.phone_verified_at
            and preferences.sms_enabled and preferences.sms_consent_at):
        return 'skipped'

    now = india_now_naive()
    dedupe_key = f'{event_type}:{medicine.pk}:{today.isoformat()}'
    try:
        with transaction.atomic():
            log = ReminderNotificationLog.objects.create(
                user_id=medicine.user_id,
                medicine_name=medicine.medicine_name,
                dosage='',
                occurrence_at=datetime.combine(today, now.time()),
                channel='sms',
                event_type=event_type,
                dedupe_key=dedupe_key,
                status='simulated' if settings.TWILIO_TEST_MODE else 'sending',
                attempted_at=now,
                updated_at=now,
            )
    except IntegrityError:
        return 'duplicate'

    if settings.TWILIO_TEST_MODE:
        return 'simulated'

    try:
        result = send_message(
            'sms', preferences.phone_number,
            _sms_body(event_type, medicine, preferences.include_medicine_name_in_sms),
        )
    except TwilioDeliveryError as exc:
        log.status = 'unknown' if exc.unknown else 'failed'
        log.error_code = exc.code[:30]
        log.error_message = str(exc)[:255]
    else:
        provider_status = result.status.lower()
        log.status = (
            'delivered' if provider_status in {'delivered', 'read'} else
            'sent' if provider_status in {'queued', 'accepted', 'sending', 'sent'} else
            'failed' if provider_status in {'failed', 'undelivered', 'canceled'} else 'unknown'
        )
        log.twilio_message_sid = result.sid
        log.provider_status = provider_status[:30]
        log.error_code = result.error_code[:30]
        if log.status == 'failed':
            log.error_message = 'Twilio reported that this message was not delivered.'
    log.updated_at = india_now_naive()
    log.save(update_fields=[
        'status', 'twilio_message_sid', 'provider_status', 'error_code',
        'error_message', 'updated_at',
    ])
    return log.status


def run_daily_inventory_checks(today=None):
    today = today or india_now().astimezone(INDIA_TIME_ZONE).date()
    summary = {'low_stock': 0, 'expiry': 0, 'sent': 0, 'simulated': 0, 'skipped': 0, 'duplicate': 0, 'failed': 0, 'unknown': 0}
    medicines = Medicine.objects.filter(is_active=True, is_archived=False).order_by('id')
    for medicine in medicines.iterator():
        batches = InventoryBatch.objects.filter(
            user_id=medicine.user_id, medicine_id=medicine.id, is_archived=False,
            current_quantity__gt=0,
        )
        if not batches.exists():
            continue
        days_left = medicine_stock_days_left(medicine, today)
        usable_batches = batches.filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today))
        low = usable_batches.filter(current_quantity__lte=F('low_stock_threshold')).exists()
        low = low or (days_left is not None and days_left < 3)
        expiry = batches.filter(expiry_date__lte=today + timedelta(days=30)).filter(
            Q(expiry_date__isnull=False)
        ).exists()
        for event_type, qualifies in (('low_stock', low), ('expiry', expiry)):
            if not qualifies:
                continue
            summary[event_type] += 1
            result = _send_alert(medicine, event_type, today)
            summary[result if result in summary else 'failed'] += 1
    return summary
