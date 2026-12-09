from datetime import date, datetime, timedelta
from apscheduler.schedulers.background import BackgroundScheduler
from core.models import Medicine, DoseRecord, CaregiverLink, Notification, UserSettings


def ensure_daily_dose_records(user_id: int, target_date: date) -> None:
    """Create pending DoseRecord rows for all active medicines scheduled on target_date."""
    active_meds = Medicine.objects.filter(user_id=user_id, is_active=True).prefetch_related('schedules')
    for med in active_meds:
        if med.start_date and target_date < med.start_date:
            continue
        if med.end_date and target_date > med.end_date:
            continue
        for sched in med.schedules.all():
            if not sched.reminder_enabled:
                continue
            DoseRecord.objects.get_or_create(
                user_id=user_id,
                medicine=med,
                scheduled_date=target_date,
                scheduled_time=sched.scheduled_time,
                defaults={'status': 'pending'},
            )


def notify_caregivers(elder_id: int, medicine_id: int, dose_record_id: int, notification_type: str, message: str) -> None:
    """Create a notification for each approved caregiver, avoiding duplicates for the same dose."""
    links = CaregiverLink.objects.filter(elderly_user_id=elder_id, status='approved', caregiver_user__isnull=False)
    for link in links:
        Notification.objects.get_or_create(
            recipient=link.caregiver_user,
            dose_record_id=dose_record_id,
            notification_type=notification_type,
            defaults={
                'related_user_id': elder_id,
                'medicine_id': medicine_id,
                'message': message,
            },
        )


def process_due_reminders() -> None:
    """Background job: mark due reminders and flag unacknowledged doses after grace period."""
    today = date.today()
    now_local = datetime.now()
    now_hhmm = now_local.strftime('%H:%M')

    active_user_ids = Medicine.objects.filter(is_active=True).values_list('user_id', flat=True).distinct()
    for uid in active_user_ids:
        ensure_daily_dose_records(uid, today)

    pending_doses = DoseRecord.objects.filter(scheduled_date=today, status='pending').select_related('user', 'medicine')
    for dose in pending_doses:
        if dose.scheduled_time <= now_hhmm and dose.reminder_sent_at is None:
            dose.reminder_sent_at = now_local
            dose.save(update_fields=['reminder_sent_at'])

        sched_dt = datetime.strptime(f'{today.isoformat()} {dose.scheduled_time}', '%Y-%m-%d %H:%M')
        settings = UserSettings.objects.filter(user_id=dose.user_id).first()
        grace_minutes = settings.reminder_grace_period if settings else 30
        if now_local >= sched_dt + timedelta(minutes=grace_minutes):
            dose.status = 'unacknowledged'
            dose.save(update_fields=['status'])
            if not settings or settings.notify_caregiver_on_missed:
                notify_caregivers(
                    elder_id=dose.user_id,
                    medicine_id=dose.medicine_id,
                    dose_record_id=dose.id,
                    notification_type='dose_unacknowledged',
                    message=(
                        f'{dose.user.name} did not acknowledge {dose.medicine.medicine_name} '
                        f'({dose.medicine.dosage}) scheduled at {dose.scheduled_time}.'
                    ),
                )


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
