import logging
import secrets
from datetime import datetime, timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.db import transaction
from django.db.models import F, Q

from core.models import (
    Medicine,
    MedicineReminder,
    NotificationPreferences,
    PhoneVerification,
    ReminderNotificationDelivery,
    ReminderNotificationLog,
    User,
)
from core.time_utils import INDIA_TIME_ZONE, india_now, india_now_naive
from core.twilio_service import (
    TwilioDeliveryError,
    check_phone_verification,
    send_message,
    start_phone_verification,
)

logger = logging.getLogger(__name__)
DELIVERY_GRACE = timedelta(minutes=5)
VERIFICATION_TTL = timedelta(minutes=10)
VERIFICATION_RESEND_DELAY = timedelta(seconds=60)
VERIFICATION_HOURLY_LIMIT = 3
MAX_VERIFICATION_ATTEMPTS = 5
MAX_DELIVERY_ATTEMPTS = 3
STALE_SEND_AFTER = timedelta(minutes=10)
RETRYABLE_STATUSES = {'failed'}
FINAL_STATUSES = {'sent', 'delivered', 'simulated', 'skipped', 'unknown'}


class VerificationError(Exception):
    pass


def format_medicine_reminder(reminder, channel):
    if channel == 'sms':
        preferences = NotificationPreferences.objects.filter(user_id=reminder.user_id).first()
        if preferences and preferences.include_medicine_name_in_sms:
            instruction = dict(Medicine.FOOD_CHOICES).get(reminder.instructions, 'as directed').lower()
            dosage = reminder.dosage.replace('mg', 'milligrams').replace('ml', 'milliliters')
            from core.models import UserSettings
            user = User.objects.filter(pk=reminder.user_id).only('language').first()
            if user and user.language == 'ml':
                return f'സമയം: {reminder.medicine_name}, {dosage}, {instruction}.'
            time = reminder.reminder_time
            hour = time.hour % 12 or 12
            clock = f"{hour} o'clock in the {'morning' if time.hour < 12 else 'afternoon' if time.hour < 17 else 'evening'}"
            return f'Time to take {reminder.medicine_name}, {dosage}, {instruction}, at {clock}.'
        return 'Medicine reminder. It is time for your medicine. Please open Prescription Reader.'

    instruction = dict(Medicine.FOOD_CHOICES).get(reminder.instructions, 'As directed')
    display_time = reminder.reminder_time.strftime('%I:%M %p')
    return (
        'Medicine Reminder - MediCare Elder\n\n'
        'It is time to take your medicine.\n\n'
        f'Medicine: {reminder.medicine_name}\n'
        f'Dosage: {reminder.dosage}\n'
        f'Time: {display_time}\n'
        f'Instruction: {instruction}.\n\n'
        'Please take your medicine as prescribed. Reply STOP to opt out.'
    )


def _channels(notification_type):
    if notification_type == 'both':
        return ('sms', 'whatsapp')
    return (notification_type,)


def _channel_is_enabled(preferences, channel):
    if not preferences or not preferences.phone_number or not preferences.phone_verified_at:
        return False
    if channel == 'sms':
        return preferences.sms_enabled and preferences.sms_consent_at is not None
    return preferences.whatsapp_enabled and preferences.whatsapp_consent_at is not None


def _create_attempt(reminder, occurrence_at, channel, status='sending', **extra):
    now = india_now_naive()
    with transaction.atomic():
        delivery, created = ReminderNotificationDelivery.objects.get_or_create(
            reminder=reminder,
            occurrence_at=occurrence_at,
            channel=channel,
            defaults={
                'user_id': reminder.user_id,
                'status': 'sending',
                'created_at': now,
                'updated_at': now,
            },
        )
        delivery = ReminderNotificationDelivery.objects.select_for_update().get(pk=delivery.pk)

        if not created:
            if delivery.status == 'sending':
                if now - delivery.updated_at > STALE_SEND_AFTER:
                    delivery.status = 'unknown'
                    delivery.retryable = False
                    delivery.updated_at = now
                    delivery.save(update_fields=['status', 'retryable', 'updated_at'])
                    latest_attempt = ReminderNotificationLog.objects.filter(
                        reminder=reminder,
                        occurrence_at=occurrence_at,
                        channel=channel,
                    ).order_by('-attempt_number').first()
                    if latest_attempt and latest_attempt.status == 'sending':
                        latest_attempt.status = 'unknown'
                        latest_attempt.error_message = (
                            'Delivery outcome was not confirmed; retry stopped to prevent a duplicate.'
                        )
                        latest_attempt.updated_at = now
                        latest_attempt.save(update_fields=['status', 'error_message', 'updated_at'])
                return None
            if delivery.status in FINAL_STATUSES:
                return None
            if delivery.status in RETRYABLE_STATUSES and not delivery.retryable:
                return None
            if delivery.attempt_number >= MAX_DELIVERY_ATTEMPTS:
                return None

        attempt_number = delivery.attempt_number + 1
        delivery.attempt_number = attempt_number
        delivery.status = status
        delivery.retryable = False
        delivery.updated_at = now
        delivery.save(update_fields=[
            'attempt_number',
            'status',
            'retryable',
            'updated_at',
        ])
        return ReminderNotificationLog.objects.create(
            reminder=reminder,
            occurrence_at=occurrence_at,
            channel=channel,
            attempt_number=attempt_number,
            user_id=reminder.user_id,
            medicine_name=reminder.medicine_name,
            dosage=reminder.dosage,
            status=status,
            attempted_at=now,
            updated_at=now,
            **extra,
        )


def record_delivery_status(reminder_id, occurrence_at, channel, status, retryable=False):
    with transaction.atomic():
        delivery = ReminderNotificationDelivery.objects.select_for_update().filter(
            reminder_id=reminder_id,
            occurrence_at=occurrence_at,
            channel=channel,
        ).first()
        if delivery:
            delivery.status = status
            delivery.retryable = retryable
            delivery.updated_at = india_now_naive()
            delivery.save(update_fields=['status', 'retryable', 'updated_at'])


def _deliver_channel(reminder, occurrence_at, channel, dry_run=False):
    if reminder.medicine_id and not Medicine.objects.filter(
        id=reminder.medicine_id,
        user_id=reminder.user_id,
        is_active=True,
        is_archived=False,
    ).exists():
        return 'skipped'

    if dry_run:
        return 'dry_run'

    preferences = NotificationPreferences.objects.filter(user_id=reminder.user_id).first()
    if not _channel_is_enabled(preferences, channel):
        _create_attempt(
            reminder,
            occurrence_at,
            channel,
            status='skipped',
            error_message='A verified phone number and explicit channel consent are required.',
        )
        return 'skipped'

    if settings.TWILIO_TEST_MODE:
        attempt = _create_attempt(reminder, occurrence_at, channel, status='simulated')
        return 'simulated' if attempt else 'duplicate'

    attempt = _create_attempt(reminder, occurrence_at, channel)
    if not attempt:
        return 'duplicate'

    body = format_medicine_reminder(reminder, channel)
    content_variables = {}
    if channel == 'whatsapp':
        content_variables = {
            '1': reminder.medicine_name,
            '2': reminder.dosage,
            '3': reminder.reminder_time.strftime('%I:%M %p'),
            '4': dict(Medicine.FOOD_CHOICES).get(reminder.instructions, 'As directed'),
        }
    try:
        result = send_message(
            channel,
            preferences.phone_number,
            body,
            content_variables=content_variables,
        )
    except TwilioDeliveryError as exc:
        attempt.status = 'unknown' if exc.unknown else 'failed'
        attempt.retryable = exc.retryable
        attempt.error_code = exc.code[:30]
        attempt.error_message = str(exc)[:255]
        attempt.updated_at = india_now_naive()
        attempt.save(update_fields=[
            'status', 'retryable', 'error_code', 'error_message', 'updated_at',
        ])
        record_delivery_status(
            reminder.id,
            occurrence_at,
            channel,
            attempt.status,
            retryable=attempt.retryable,
        )
        if channel == 'sms' and exc.code == '21610':
            preferences.sms_enabled = False
            preferences.sms_revoked_at = india_now_naive()
            preferences.updated_at = india_now_naive()
            preferences.save(update_fields=['sms_enabled', 'sms_revoked_at', 'updated_at'])
        logger.warning(
            'Twilio reminder attempt failed: log_id=%s channel=%s error_code=%s status=%s',
            attempt.id,
            channel,
            attempt.error_code,
            attempt.status,
        )
        return attempt.status

    provider_status = result.status.lower()
    if provider_status in {'delivered', 'read'}:
        attempt.status = 'delivered'
    elif provider_status in {'queued', 'accepted', 'sending', 'sent'}:
        attempt.status = 'sent'
    elif provider_status in {'failed', 'undelivered', 'canceled'}:
        attempt.status = 'failed'
        attempt.error_message = 'Twilio reported that this message was not delivered.'
    else:
        attempt.status = 'unknown'
        attempt.error_message = 'Twilio returned an unrecognized delivery status; no retry was attempted.'
    attempt.twilio_message_sid = result.sid
    attempt.provider_status = provider_status[:30]
    attempt.error_code = result.error_code[:30]
    attempt.updated_at = india_now_naive()
    attempt.save(update_fields=[
        'status',
        'twilio_message_sid',
        'provider_status',
        'error_code',
        'error_message',
        'updated_at',
    ])
    record_delivery_status(reminder.id, occurrence_at, channel, attempt.status)
    return attempt.status


def process_due_reminders(now=None, dry_run=False):
    current_time = now or india_now()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=INDIA_TIME_ZONE)
    else:
        current_time = current_time.astimezone(INDIA_TIME_ZONE)
    today = current_time.date()
    local_now = current_time.replace(tzinfo=None)
    earliest_due = local_now - DELIVERY_GRACE
    summary = {
        'due': 0,
        'sent': 0,
        'failed': 0,
        'unknown': 0,
        'skipped': 0,
        'simulated': 0,
        'duplicate': 0,
        'dry_run': 0,
    }

    previous_date = today - timedelta(days=1)
    reminders = MedicineReminder.objects.filter(
        is_paused=False,
        is_deleted=False,
        start_date__lte=today,
    ).filter(Q(end_date__isnull=True) | Q(end_date__gte=previous_date)).filter(
        Q(medicine__isnull=True)
        | Q(
            medicine__user_id=F('user_id'),
            medicine__is_active=True,
            medicine__is_archived=False,
        )
    ).select_related('user', 'medicine')

    for reminder in reminders.iterator():
        for occurrence_date in (previous_date, today):
            if occurrence_date < reminder.start_date or (reminder.end_date and occurrence_date > reminder.end_date):
                continue
            if reminder.frequency == 'weekdays' and occurrence_date.weekday() not in reminder.weekdays:
                continue
            occurrence_at = datetime.combine(occurrence_date, reminder.reminder_time)
            if not earliest_due <= occurrence_at <= local_now:
                continue
            summary['due'] += 1
            for channel in _channels(reminder.notification_type):
                outcome = _deliver_channel(reminder, occurrence_at, channel, dry_run=dry_run)
                if outcome in summary:
                    summary[outcome] += 1

    return summary


def request_phone_verification(user, phone_number):
    now = india_now_naive()
    test_mode = settings.TWILIO_TEST_MODE and settings.DEBUG
    code = f'{secrets.randbelow(1_000_000):06d}' if test_mode else ''
    with transaction.atomic():
        User.objects.select_for_update().get(pk=user.pk)
        recent = PhoneVerification.objects.filter(
            user=user,
            created_at__gte=now - timedelta(hours=1),
        )
        recent_for_number = PhoneVerification.objects.filter(
            phone_number=phone_number,
            created_at__gte=now - timedelta(hours=1),
        )
        if (
            recent.count() >= VERIFICATION_HOURLY_LIMIT
            or recent_for_number.count() >= VERIFICATION_HOURLY_LIMIT
        ):
            raise VerificationError('Too many verification requests. Try again in an hour.')
        latest = recent.first()
        if latest and now - latest.created_at < VERIFICATION_RESEND_DELAY:
            raise VerificationError('Wait one minute before requesting another verification code.')

        PhoneVerification.objects.filter(user=user, verified_at__isnull=True).delete()
        verification = PhoneVerification.objects.create(
            user=user,
            phone_number=phone_number,
            code_hash=make_password(code) if test_mode else '',
            expires_at=now + VERIFICATION_TTL,
        )

    if settings.TWILIO_TEST_MODE:
        if not settings.DEBUG:
            verification.delivery_status = 'failed'
            verification.delivery_error_code = 'test_mode_not_allowed'
            verification.save(update_fields=['delivery_status', 'delivery_error_code'])
            raise VerificationError('Twilio test mode is only available in local DEBUG mode.')
        PhoneVerification.objects.filter(pk=verification.pk).update(delivery_status='simulated')
        verification.delivery_status = 'simulated'
        return verification, code

    try:
        result = start_phone_verification(phone_number)
    except TwilioDeliveryError as exc:
        verification.delivery_status = 'unknown' if exc.unknown else 'failed'
        verification.delivery_error_code = exc.code[:30]
        verification.save(update_fields=['delivery_status', 'delivery_error_code'])
        logger.warning(
            'Twilio phone verification failed: user_id=%s error_code=%s',
            user.pk,
            exc.code,
        )
        raise VerificationError(str(exc)) from exc

    verification.twilio_verification_sid = result.sid
    provider_status = result.status.lower()
    if provider_status in {'queued', 'accepted', 'sending', 'sent'}:
        verification.delivery_status = 'sent'
    elif provider_status == 'pending':
        verification.delivery_status = 'sent'
    elif provider_status == 'delivered':
        verification.delivery_status = 'delivered'
    elif provider_status in {'failed', 'undelivered', 'canceled'}:
        verification.delivery_status = 'failed'
    else:
        verification.delivery_status = 'unknown'
    verification.delivery_error_code = result.error_code[:30]
    verification.save(update_fields=[
        'twilio_verification_sid',
        'delivery_status',
        'delivery_error_code',
    ])
    if verification.delivery_status not in {'sent', 'delivered'}:
        raise VerificationError(
            'Twilio did not confirm delivery of the verification message. Please try again later.'
        )
    return verification, None


def verify_phone_number(user, phone_number, code):
    now = india_now_naive()
    verification = PhoneVerification.objects.filter(
        user=user,
        phone_number=phone_number,
        verified_at__isnull=True,
    ).order_by('-created_at').first()
    if not verification:
        raise VerificationError('Request a new verification code first.')
    if verification.delivery_status not in {'sent', 'delivered', 'simulated'}:
        raise VerificationError('The verification message was not confirmed. Request a new code.')

    with transaction.atomic():
        verification = PhoneVerification.objects.select_for_update().get(pk=verification.pk)
        if verification.verified_at:
            raise VerificationError('This phone number is already verified.')
        if verification.expires_at <= now:
            raise VerificationError('That verification code has expired. Request a new one.')
        if verification.attempt_count >= MAX_VERIFICATION_ATTEMPTS:
            raise VerificationError('Too many incorrect codes. Request a new one.')
        verification.attempt_count += 1
        verification.save(update_fields=['attempt_count'])

    if settings.TWILIO_TEST_MODE and settings.DEBUG:
        approved = check_password(code, verification.code_hash)
    else:
        try:
            result = check_phone_verification(phone_number, code)
        except TwilioDeliveryError as exc:
            logger.warning(
                'Twilio Verify code check failed: user_id=%s error_code=%s',
                user.pk,
                exc.code,
            )
            raise VerificationError(str(exc)) from exc
        approved = result.status.lower() == 'approved'
    if not approved:
        raise VerificationError('The verification code is incorrect.')

    with transaction.atomic():
        verification = PhoneVerification.objects.select_for_update().get(pk=verification.pk)
        if verification.verified_at:
            raise VerificationError('This phone number is already verified.')
        verification.verified_at = india_now_naive()
        verification.save(update_fields=['verified_at'])
        preferences, _ = NotificationPreferences.objects.get_or_create(user=user)
        now = india_now_naive()
        if preferences.phone_number != phone_number:
            if preferences.sms_enabled:
                preferences.sms_revoked_at = now
            if preferences.whatsapp_enabled:
                preferences.whatsapp_revoked_at = now
            preferences.sms_enabled = False
            preferences.whatsapp_enabled = False
        preferences.phone_number = phone_number
        preferences.phone_verified_at = now
        preferences.updated_at = now
        preferences.save()
    return preferences


def update_notification_preferences(preferences, sms_enabled, whatsapp_enabled):
    if (sms_enabled or whatsapp_enabled) and not preferences.phone_verified_at:
        raise VerificationError('Verify your phone number before enabling notifications.')
    now = india_now_naive()
    if sms_enabled and not preferences.sms_enabled:
        preferences.sms_consent_at = now
        preferences.sms_revoked_at = None
    elif not sms_enabled:
        if preferences.sms_enabled:
            preferences.sms_revoked_at = now
    if whatsapp_enabled and not preferences.whatsapp_enabled:
        preferences.whatsapp_consent_at = now
        preferences.whatsapp_revoked_at = None
    elif not whatsapp_enabled:
        if preferences.whatsapp_enabled:
            preferences.whatsapp_revoked_at = now
    preferences.sms_enabled = sms_enabled
    preferences.whatsapp_enabled = whatsapp_enabled
    preferences.updated_at = now
    preferences.save()
    return preferences
