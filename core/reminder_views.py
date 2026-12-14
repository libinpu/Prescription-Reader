from datetime import datetime, timedelta

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import OuterRef, Subquery
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.models import (
    MedicineReminder,
    NotificationPreferences,
    PhoneVerification,
    ReminderNotificationLog,
)
from core.reminder_forms import (
    MedicineReminderForm,
    NotificationConsentForm,
    PhoneNumberForm,
    VerificationCodeForm,
)
from core.reminder_services import (
    VerificationError,
    record_delivery_status,
    request_phone_verification,
    update_notification_preferences,
    verify_phone_number,
)
from core.translations import TRANSLATIONS
from core.time_utils import format_time_ampm, india_now, india_now_naive
from core.reminder_services import DELIVERY_GRACE
from core.twilio_service import (
    TwilioDeliveryError,
    send_message,
    validate_twilio_signature,
    fetch_message_status,
)


def _reminder_matches_date(reminder, target_date):
    if target_date < reminder.start_date or (reminder.end_date and target_date > reminder.end_date):
        return False
    return reminder.frequency == 'daily' or target_date.weekday() in reminder.weekdays


def _next_occurrence(reminder, now, max_days=7):
    for day_offset in range(max_days + 1):
        candidate_date = now.date() + timedelta(days=day_offset)
        if not _reminder_matches_date(reminder, candidate_date):
            continue
        occurrence = datetime.combine(candidate_date, reminder.reminder_time)
        if occurrence > now.replace(tzinfo=None):
            return occurrence
    return None


def reminder_send_status(reminder, now, preferences, latest_status='', latest_occurrence=None, latest_error=''):
    """Human readable status for the next/local occurrence in Asia/Kolkata."""
    now_local = now.astimezone(india_now().tzinfo).replace(tzinfo=None) if now.tzinfo else now
    occurrence = datetime.combine(now_local.date(), reminder.reminder_time)
    occurs_today = _reminder_matches_date(reminder, now_local.date())
    if occurs_today and latest_occurrence == occurrence:
        if latest_status in {'sent', 'delivered'}:
            return 'Sent'
        if latest_status == 'skipped':
            if not preferences or not preferences.phone_verified_at:
                return 'Not sent: number not verified'
            return 'Not sent: no consent'
        if latest_status in {'failed', 'unknown'}:
            return f'Not sent: delivery {latest_status}'
    if not preferences or not preferences.phone_verified_at:
        return 'Not sent: number not verified'
    if not preferences.sms_enabled or not preferences.sms_consent_at:
        return 'Not sent: no consent'
    if occurs_today and occurrence <= now_local and now_local - occurrence > DELIVERY_GRACE:
        return 'Missed the 5-minute window'
    return f'Sends at {format_time_ampm(reminder.reminder_time)}'


@login_required
def reminder_dashboard(request):
    now = india_now()
    today = now.date()
    latest_sms_log = ReminderNotificationLog.objects.filter(
        reminder_id=OuterRef('pk'),
        channel='sms',
    ).order_by('-attempted_at', '-id')
    reminders = list(
        MedicineReminder.objects.filter(user=request.user, is_deleted=False)
        .select_related('medicine')
        .annotate(
            last_sms_at=Subquery(latest_sms_log.values('attempted_at')[:1]),
            last_sms_status=Subquery(latest_sms_log.values('status')[:1]),
            last_sms_occurrence_at=Subquery(latest_sms_log.values('occurrence_at')[:1]),
        )
        .order_by('reminder_time', 'medicine_name')
    )
    todays_reminders = [
        reminder for reminder in reminders
        if (
            not reminder.is_paused
            and _linked_medicine_is_active(reminder, request.user.id)
            and _reminder_matches_date(reminder, today)
        )
    ]
    upcoming = []
    reminder_rows = []
    status_labels = dict(ReminderNotificationLog.STATUS_CHOICES)
    preferences, _ = NotificationPreferences.objects.get_or_create(user=request.user)
    for reminder in reminders:
        linked_medicine_active = _linked_medicine_is_active(reminder, request.user.id)
        linked_medicine_owned = (
            reminder.medicine_id is not None
            and reminder.medicine.user_id == request.user.id
        )
        occurrence = (
            None
            if reminder.is_paused or not linked_medicine_active
            else _next_occurrence(reminder, now)
        )
        reminder_rows.append({
            'reminder': reminder,
            'next_occurrence': occurrence,
            'linked_medicine_archived': bool(
                linked_medicine_owned and reminder.medicine.is_archived
            ),
            'linked_medicine_inactive': bool(
                linked_medicine_owned
                and reminder.medicine.is_active is False
                and not reminder.medicine.is_archived
            ),
            'linked_medicine_name': (
                reminder.medicine.medicine_name if linked_medicine_owned else ''
            ),
            'linked_medicine_invalid': bool(
                reminder.medicine_id and not linked_medicine_owned
            ),
            'last_sms_at': reminder.last_sms_at,
            'last_sms_occurrence_at': reminder.last_sms_occurrence_at,
            'send_status': reminder_send_status(
                reminder, now, preferences, reminder.last_sms_status,
                reminder.last_sms_occurrence_at,
            ),
            'last_sms_status': status_labels.get(
                reminder.last_sms_status,
                reminder.last_sms_status or '',
            ),
        })
        reminder.send_status = reminder_rows[-1]['send_status']
        reminder.next_send_at = occurrence
        if occurrence:
            upcoming.append((occurrence, reminder))
    upcoming.sort(key=lambda item: item[0])

    logs = list(
        ReminderNotificationLog.objects.filter(user=request.user)
        .select_related('reminder')
        .order_by('-attempted_at', '-id')[:50]
    )
    return render(request, 'reminders/automatic.html', {
        'today': today,
        'todays_reminders': todays_reminders,
        'upcoming_reminders': upcoming[:10],
        'reminder_rows': reminder_rows,
        'sms_logs': [log for log in logs if log.channel == 'sms'],
        'whatsapp_logs': [log for log in logs if log.channel == 'whatsapp'],
        'notification_preferences': preferences,
        'test_mode': settings.TWILIO_TEST_MODE,
        'server_now': now,
    })


@login_required
@require_POST
def test_medicine_reminder_sms(request):
    language = request.user.language if request.user.language in TRANSLATIONS else 'en'
    text = TRANSLATIONS[language]
    now = india_now_naive()

    with transaction.atomic():
        preferences = NotificationPreferences.objects.select_for_update().filter(
            user_id=request.user.id
        ).first()
        if not preferences or not preferences.phone_number or not preferences.phone_verified_at:
            messages.error(request, text['test_sms_needs_verified_phone'])
            return redirect('automatic_reminders')
        if not preferences.sms_enabled or not preferences.sms_consent_at:
            messages.error(request, text['test_sms_needs_consent'])
            return redirect('automatic_reminders')
        if ReminderNotificationLog.objects.filter(
            user_id=request.user.id,
            channel='sms',
            is_test=True,
            attempted_at__gte=now - timedelta(minutes=1),
        ).exists():
            messages.error(request, text['test_sms_rate_limited'])
            return redirect('automatic_reminders')

        log = ReminderNotificationLog.objects.create(
            user_id=request.user.id,
            medicine_name='Test SMS',
            dosage='',
            occurrence_at=now,
            channel='sms',
            status='simulated' if settings.TWILIO_TEST_MODE else 'sending',
            is_test=True,
            attempted_at=now,
            updated_at=now,
        )
        phone_number = preferences.phone_number

    if settings.TWILIO_TEST_MODE:
        messages.info(request, text['test_sms_test_mode'])
        return redirect('automatic_reminders')

    try:
        result = send_message('sms', phone_number, text['sms_test_body'])
    except TwilioDeliveryError as exc:
        log.status = 'unknown' if exc.unknown else 'failed'
        log.error_code = exc.code[:30]
        log.error_message = str(exc)[:255]
        log.updated_at = india_now_naive()
        log.save(update_fields=[
            'status', 'error_code', 'error_message', 'updated_at',
        ])
        messages.error(request, f"{text['test_sms_failed']}: {log.error_message}")
        return redirect('automatic_reminders')

    provider_status = result.status.lower()
    if provider_status in {'delivered', 'read'}:
        log.status = 'delivered'
    elif provider_status in {'queued', 'accepted', 'sending', 'sent'}:
        log.status = 'sent'
    elif provider_status in {'failed', 'undelivered', 'canceled'}:
        log.status = 'failed'
        log.error_message = 'Twilio reported that this message was not delivered.'
    else:
        log.status = 'unknown'
        log.error_message = 'Twilio returned an unrecognized delivery status.'
    log.twilio_message_sid = result.sid
    log.provider_status = provider_status[:30]
    log.error_code = result.error_code[:30]
    log.updated_at = india_now_naive()
    log.save(update_fields=[
        'status',
        'twilio_message_sid',
        'provider_status',
        'error_code',
        'error_message',
        'updated_at',
    ])

    if log.status in {'sent', 'delivered'}:
        messages.success(request, text['test_sms_sent'])
    elif log.status == 'unknown':
        messages.error(request, text['test_sms_unknown'])
    else:
        messages.error(request, f"{text['test_sms_failed']}: {log.error_message}")
    return redirect('automatic_reminders')


def _linked_medicine_is_active(reminder, user_id):
    return (
        reminder.medicine_id is None
        or (
            reminder.medicine.user_id == user_id
            and reminder.medicine.is_active
            and not reminder.medicine.is_archived
        )
    )


@login_required
def reminder_history(request):
    history = ReminderNotificationLog.objects.filter(
        user=request.user,
        channel='sms',
    ).select_related('reminder').order_by('-attempted_at', '-id')
    page_obj = Paginator(history, 50).get_page(request.GET.get('page'))
    return render(request, 'reminders/history.html', {
        'page_obj': page_obj,
        'logs': page_obj.object_list,
    })


@login_required
@require_POST
def refresh_sms_delivery_status(request):
    logs = ReminderNotificationLog.objects.filter(user=request.user, channel='sms').exclude(twilio_message_sid='').order_by('-attempted_at')[:50]
    for log in logs:
        try:
            result = fetch_message_status(log.twilio_message_sid)
        except TwilioDeliveryError as exc:
            log.error_code = exc.code[:30]
            log.error_message = str(exc)[:255]
        else:
            status = result.status.lower()
            log.provider_status = status[:30]
            log.error_code = result.error_code[:30]
            log.status = 'delivered' if status == 'delivered' else 'failed' if status in {'undelivered', 'failed', 'canceled'} else 'sent' if status in {'queued', 'accepted', 'sending', 'sent'} else 'unknown'
            log.error_message = 'Twilio reported that this message was not delivered.' if log.status == 'failed' else ''
        log.updated_at = india_now_naive()
        log.save(update_fields=['provider_status', 'error_code', 'error_message', 'status', 'updated_at'])
    messages.success(request, 'SMS delivery statuses refreshed.')
    return redirect('medicine_reminder_history')


@login_required
def reminder_add(request):
    form = MedicineReminderForm(request.POST or None, user=request.user)
    if request.method == 'POST' and form.is_valid():
        reminder = form.save(commit=False)
        reminder.user = request.user
        reminder.save()
        messages.success(request, 'Medicine reminder added.')
        return redirect('automatic_reminders')
    return render(request, 'reminders/form.html', {'form': form, 'page_title': 'Add medicine reminder'})


@login_required
def reminder_edit(request, reminder_id):
    reminder = get_object_or_404(
        MedicineReminder, id=reminder_id, user=request.user, is_deleted=False
    )
    form = MedicineReminderForm(
        request.POST or None,
        instance=reminder,
        user=request.user,
    )
    if request.method == 'POST' and form.is_valid():
        updated_reminder = form.save(commit=False)
        updated_reminder.updated_at = india_now_naive()
        updated_reminder.save()
        messages.success(request, 'Medicine reminder updated.')
        return redirect('automatic_reminders')
    return render(request, 'reminders/form.html', {
        'form': form,
        'page_title': 'Edit medicine reminder',
        'reminder': reminder,
    })


@login_required
@require_POST
def reminder_set_pause(request, reminder_id, action):
    reminder = get_object_or_404(
        MedicineReminder, id=reminder_id, user=request.user, is_deleted=False
    )
    if action not in ('pause', 'resume'):
        messages.error(request, 'Invalid reminder action.')
    elif (
        action == 'resume'
        and reminder.medicine_id
        and not _linked_medicine_is_active(reminder, request.user.id)
    ):
        messages.error(request, 'Restore or activate the linked medicine before resuming this reminder.')
    else:
        reminder.is_paused = action == 'pause'
        reminder.updated_at = india_now_naive()
        reminder.save(update_fields=['is_paused', 'updated_at'])
        messages.success(request, f'Reminder {action}d.')
    return redirect('automatic_reminders')


@login_required
@require_POST
def reminder_delete(request, reminder_id):
    reminder = get_object_or_404(
        MedicineReminder, id=reminder_id, user=request.user, is_deleted=False
    )
    reminder.is_deleted = True
    reminder.updated_at = india_now_naive()
    reminder.save(update_fields=['is_deleted', 'updated_at'])
    messages.success(request, 'Reminder deleted. Its notification history was retained.')
    return redirect('automatic_reminders')


@login_required
def notification_preferences(request):
    preferences, _ = NotificationPreferences.objects.get_or_create(user=request.user)
    context = {
        'preferences': preferences,
        'phone_form': PhoneNumberForm(initial={'phone_number': preferences.phone_number}),
        'verification_form': VerificationCodeForm(),
        'consent_form': NotificationConsentForm(initial={
            'sms_enabled': preferences.sms_enabled,
            'whatsapp_enabled': preferences.whatsapp_enabled,
            'include_medicine_name_in_sms': preferences.include_medicine_name_in_sms,
        }),
        'test_mode': settings.TWILIO_TEST_MODE,
    }

    if request.method == 'POST':
        action = request.POST.get('action', '')
        if action == 'send_verification':
            phone_form = PhoneNumberForm(request.POST)
            if phone_form.is_valid():
                try:
                    verification, test_code = request_phone_verification(
                        request.user, phone_form.cleaned_data['phone_number']
                    )
                    context['pending_phone'] = verification.phone_number
                    if test_code:
                        messages.info(
                            request,
                            f'Test mode only: verification code is {test_code}. No SMS was sent.',
                        )
                    else:
                        messages.success(request, 'Verification code sent by SMS.')
                except VerificationError as exc:
                    messages.error(request, str(exc))
            else:
                context['phone_form'] = phone_form
        elif action == 'verify_phone':
            phone_form = PhoneNumberForm({'phone_number': request.POST.get('phone_number', '')})
            verification_form = VerificationCodeForm(request.POST)
            if phone_form.is_valid() and verification_form.is_valid():
                try:
                    preferences = verify_phone_number(
                        request.user,
                        phone_form.cleaned_data['phone_number'],
                        verification_form.cleaned_data['code'],
                    )
                    context['preferences'] = preferences
                    context['consent_form'] = NotificationConsentForm(initial={
                        'sms_enabled': preferences.sms_enabled,
                        'whatsapp_enabled': preferences.whatsapp_enabled,
                    })
                    messages.success(request, 'Phone number verified.')
                except VerificationError as exc:
                    messages.error(request, str(exc))
                    context['pending_phone'] = phone_form.cleaned_data['phone_number']
            else:
                context['phone_form'] = phone_form
                context['verification_form'] = verification_form
                context['pending_phone'] = request.POST.get('phone_number', '')
        elif action == 'save_consent':
            consent_form = NotificationConsentForm(request.POST)
            if consent_form.is_valid():
                try:
                    preferences = update_notification_preferences(
                        preferences,
                        sms_enabled=consent_form.cleaned_data['sms_enabled'],
                        whatsapp_enabled=consent_form.cleaned_data['whatsapp_enabled'],
                    )
                    preferences.include_medicine_name_in_sms = consent_form.cleaned_data['include_medicine_name_in_sms']
                    preferences.save(update_fields=['include_medicine_name_in_sms', 'updated_at'])
                    context['preferences'] = preferences
                    messages.success(request, 'Notification preferences saved.')
                except VerificationError as exc:
                    messages.error(request, str(exc))
            context['consent_form'] = consent_form
        else:
            messages.error(request, 'Invalid notification settings action.')

    return render(request, 'reminders/notification_preferences.html', context)


@csrf_exempt
@require_POST
def twilio_status_callback(request):
    signature = request.META.get('HTTP_X_TWILIO_SIGNATURE', '')
    if not validate_twilio_signature(request.build_absolute_uri(), request.POST, signature):
        return HttpResponseForbidden('Invalid Twilio signature.')

    message_sid = request.POST.get('MessageSid', '')
    provider_status = request.POST.get('MessageStatus', '').lower()
    status_map = {
        'delivered': 'delivered',
        'read': 'delivered',
        'failed': 'failed',
        'undelivered': 'failed',
        'queued': 'sent',
        'accepted': 'sent',
        'sending': 'sent',
        'sent': 'sent',
    }
    mapped_status = status_map.get(provider_status)
    if not message_sid or not mapped_status:
        return HttpResponse(status=400)

    with transaction.atomic():
        log = ReminderNotificationLog.objects.select_for_update().filter(
            twilio_message_sid=message_sid
        ).first()
        if log and log.status not in {'delivered', 'failed'}:
            log.status = mapped_status
            log.provider_status = provider_status[:30]
            log.error_code = request.POST.get('ErrorCode', '')[:30]
            if mapped_status == 'failed':
                log.error_message = 'Twilio reported that this message was not delivered.'
            log.updated_at = india_now_naive()
            log.save(update_fields=[
                'status', 'provider_status', 'error_code', 'error_message', 'updated_at',
            ])
            if log.reminder_id:
                record_delivery_status(
                    log.reminder_id,
                    log.occurrence_at,
                    log.channel,
                    mapped_status,
                )
            if log.channel == 'sms' and log.error_code == '21610':
                preferences = NotificationPreferences.objects.filter(user_id=log.user_id).first()
                if preferences and preferences.sms_enabled:
                    preferences.sms_enabled = False
                    preferences.sms_revoked_at = india_now_naive()
                    preferences.updated_at = india_now_naive()
                    preferences.save(update_fields=['sms_enabled', 'sms_revoked_at', 'updated_at'])
        else:
            verification = PhoneVerification.objects.select_for_update().filter(
                twilio_message_sid=message_sid
            ).first()
            if verification and verification.delivery_status not in {'delivered', 'failed', 'unknown'}:
                verification.delivery_status = mapped_status
                verification.delivery_error_code = request.POST.get('ErrorCode', '')[:30]
                verification.save(update_fields=['delivery_status', 'delivery_error_code'])
    return HttpResponse(status=204)
