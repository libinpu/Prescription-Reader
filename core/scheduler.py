from datetime import date, datetime, timedelta
from apscheduler.schedulers.background import BackgroundScheduler
from django.db import transaction
from django.db.models import Q
from core.models import Medicine, DoseRecord, CaregiverLink, Notification, UserSettings
from core.time_utils import INDIA_TIME_ZONE, format_time_ampm, india_now_naive


def ensure_daily_dose_records(user_id: int, target_date: date) -> None:
    """Create pending DoseRecord rows for all active medicines scheduled on target_date."""
    active_meds = Medicine.objects.filter(
        user_id=user_id,
        is_active=True,
        is_archived=False,
    ).prefetch_related('schedules')
    for med in active_meds:
        if med.start_date and target_date < med.start_date:
            continue
        if med.end_date and target_date > med.end_date:
            continue
        for sched in med.schedules.all():
            if not sched.reminder_enabled:
                continue
            existing = DoseRecord.objects.filter(
                schedule=sched,
                scheduled_date=target_date,
            ).first()
            if existing:
                continue

            existing_at_time = DoseRecord.objects.filter(
                user_id=user_id,
                medicine=med,
                scheduled_date=target_date,
                scheduled_time=sched.scheduled_time,
            ).first()
            if existing_at_time:
                if existing_at_time.schedule_id is None:
                    existing_at_time.schedule = sched
                    existing_at_time.save(update_fields=['schedule'])
                continue

            DoseRecord.objects.get_or_create(
                user_id=user_id,
                medicine=med,
                schedule=sched,
                scheduled_date=target_date,
                defaults={
                    'scheduled_time': sched.scheduled_time,
                    'status': 'pending',
                },
            )


def notify_caregivers(
    elder_id: int,
    medicine_id: int,
    dose_record_id: int,
    notification_type: str,
    message: str,
) -> int:
    """Create a notification for each approved caregiver, avoiding duplicates for the same dose."""
    links = CaregiverLink.objects.filter(elderly_user_id=elder_id, status='approved', caregiver_user__isnull=False)
    created_count = 0
    for link in links:
        _, created = Notification.objects.get_or_create(
            recipient=link.caregiver_user,
            dose_record_id=dose_record_id,
            notification_type=notification_type,
            defaults={
                'related_user_id': elder_id,
                'medicine_id': medicine_id,
                'message': message,
            },
        )
        created_count += int(created)
    return created_count


def process_due_reminders(now=None) -> dict:
    """Mark due doses and notify consenting caregivers once after the grace period."""
    now_local = now or india_now_naive()
    if now_local.tzinfo is not None:
        now_local = now_local.astimezone(INDIA_TIME_ZONE).replace(tzinfo=None)
    today = now_local.date()
    summary = {
        'date': today.isoformat(),
        'doses_checked': 0,
        'reminder_timestamps_set': 0,
        'marked_unacknowledged': 0,
        'caregiver_notifications_created': 0,
    }

    active_user_ids = Medicine.objects.filter(
        is_active=True,
        is_archived=False,
    ).values_list('user_id', flat=True).distinct()
    for uid in active_user_ids:
        ensure_daily_dose_records(uid, today)

    pending_dose_ids = list(
        DoseRecord.objects.filter(
            scheduled_date=today,
            status='pending',
            medicine__is_active=True,
            medicine__is_archived=False,
        )
        .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
        .values_list('id', flat=True)
    )
    summary['doses_checked'] = len(pending_dose_ids)

    for dose_id in pending_dose_ids:
        with transaction.atomic():
            dose = (
                DoseRecord.objects.select_for_update()
                .select_related('user', 'medicine')
                .filter(
                    id=dose_id,
                    scheduled_date=today,
                    status='pending',
                    medicine__is_active=True,
                    medicine__is_archived=False,
                )
                .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
                .first()
            )
            if dose is None:
                continue

            if dose.snoozed_until and now_local < dose.snoozed_until:
                continue

            scheduled_time = datetime.strptime(dose.scheduled_time, '%H:%M').time()
            scheduled_at = datetime.combine(today, scheduled_time)
            user_settings = UserSettings.objects.filter(user_id=dose.user_id).first()
            grace_minutes = user_settings.reminder_grace_period if user_settings else 30
            update_fields = []

            if scheduled_at <= now_local and dose.reminder_sent_at is None:
                dose.reminder_sent_at = now_local
                update_fields.append('reminder_sent_at')
                summary['reminder_timestamps_set'] += 1

            if now_local >= scheduled_at + timedelta(minutes=grace_minutes):
                dose.status = 'unacknowledged'
                update_fields.append('status')
                dose.save(update_fields=update_fields)
                summary['marked_unacknowledged'] += 1

                if user_settings and user_settings.notify_caregiver_on_missed:
                    summary['caregiver_notifications_created'] += notify_caregivers(
                        elder_id=dose.user_id,
                        medicine_id=dose.medicine_id,
                        dose_record_id=dose.id,
                        notification_type='dose_unacknowledged',
                        message=(
                            f'{dose.user.name} did not acknowledge {dose.medicine.medicine_name} '
                            f'({dose.medicine.dosage}) scheduled at {format_time_ampm(dose.scheduled_time)}.'
                        ),
                    )
            elif update_fields:
                dose.save(update_fields=update_fields)

    return summary


_scheduler = None


def start_scheduler():
    global _scheduler
    if _scheduler is not None:
        return _scheduler
    _scheduler = BackgroundScheduler(daemon=True)
    _scheduler.add_job(
        func=process_due_reminders,
        trigger='interval',
        seconds=60,
        id='process_due_reminders',
        replace_existing=True,
    )
    _scheduler.start()
    return _scheduler
