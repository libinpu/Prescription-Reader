from datetime import date, datetime, timedelta, timezone
from apscheduler.schedulers.background import BackgroundScheduler
from app.extensions import db
from app.models import Medicine, MedicineSchedule, DoseRecord, CaregiverLink, Notification, UserSettings


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def ensure_daily_dose_records(user_id: int, target_date: date) -> None:
    """Create pending DoseRecord rows for all active medicines scheduled on target_date."""
    active_meds = Medicine.query.filter_by(user_id=user_id, is_active=True).all()
    created = False
    for med in active_meds:
        if med.start_date and target_date < med.start_date:
            continue
        if med.end_date and target_date > med.end_date:
            continue
        for sched in med.schedules:
            if not sched.reminder_enabled:
                continue
            exists = DoseRecord.query.filter_by(
                user_id=user_id,
                medicine_id=med.id,
                scheduled_date=target_date,
                scheduled_time=sched.scheduled_time,
            ).first()
            if not exists:
                db.session.add(DoseRecord(
                    user_id=user_id,
                    medicine_id=med.id,
                    scheduled_date=target_date,
                    scheduled_time=sched.scheduled_time,
                    status='pending',
                ))
                created = True
    if created:
        db.session.commit()


def process_due_reminders(app) -> None:
    """Background job: mark due reminders and flag unacknowledged doses after grace period."""
    with app.app_context():
        today = date.today()
        now_local = datetime.now()
        now_hhmm = now_local.strftime('%H:%M')

        # Ensure records exist for all active medicines
        active_user_ids = [
            row[0] for row in db.session.query(Medicine.user_id).filter_by(is_active=True).distinct().all()
        ]
        for uid in active_user_ids:
            ensure_daily_dose_records(uid, today)

        pending_doses = DoseRecord.query.filter_by(scheduled_date=today, status='pending').all()
        for dose in pending_doses:
            if dose.scheduled_time <= now_hhmm and dose.reminder_sent_at is None:
                dose.reminder_sent_at = _utcnow()
                db.session.commit()

            # Check grace period for unacknowledged doses
            sched_dt = datetime.strptime(f'{today.isoformat()} {dose.scheduled_time}', '%Y-%m-%d %H:%M')
            settings = UserSettings.query.filter_by(user_id=dose.user_id).first()
            grace_minutes = settings.reminder_grace_period if settings else 30
            if now_local >= sched_dt + timedelta(minutes=grace_minutes):
                dose.status = 'unacknowledged'
                if not settings or settings.notify_caregiver_on_missed:
                    _notify_caregivers(
                        elder_id=dose.user_id,
                        medicine_id=dose.medicine_id,
                        dose_record_id=dose.id,
                        notification_type='dose_unacknowledged',
                        message=(
                            f'{dose.user.name} did not acknowledge {dose.medicine.medicine_name} '
                            f'({dose.medicine.dosage}) scheduled at {dose.scheduled_time}.'
                        ),
                    )
                db.session.commit()


def _notify_caregivers(elder_id: int, medicine_id: int, dose_record_id: int, notification_type: str, message: str) -> None:
    """Create a notification for each approved caregiver, avoiding duplicates for the same dose."""
    links = CaregiverLink.query.filter_by(elderly_user_id=elder_id, status='approved').all()
    for link in links:
        if not link.caregiver_user_id:
            continue
        existing = Notification.query.filter_by(
            recipient_id=link.caregiver_user_id,
            dose_record_id=dose_record_id,
            notification_type=notification_type,
        ).first()
        if not existing:
            db.session.add(Notification(
                recipient_id=link.caregiver_user_id,
                related_user_id=elder_id,
                medicine_id=medicine_id,
                dose_record_id=dose_record_id,
                notification_type=notification_type,
                message=message,
            ))


def start_scheduler(app):
    scheduler = BackgroundScheduler(daemon=True)
    scheduler.add_job(
        func=process_due_reminders,
        args=[app],
        trigger='interval',
        seconds=60,
        id='process_due_reminders',
        replace_existing=True,
    )
    scheduler.start()
    return scheduler
