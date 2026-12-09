from datetime import date, datetime
from flask import Blueprint, render_template, redirect, url_for, flash, request
from flask_login import login_required, current_user
from app.extensions import db
from app.models import Medicine, MedicineSchedule, DoseRecord, CaregiverLink, Notification, UserSettings, User
from app.reminders.scheduler import ensure_daily_dose_records

dashboard_bp = Blueprint('dashboard', __name__)


@dashboard_bp.route('/')
def landing():
    if current_user.is_authenticated:
        return redirect(url_for('dashboard.index'))
    return render_template('landing.html')


@dashboard_bp.route('/dashboard')
@login_required
def index():
    if current_user.is_caregiver:
        return redirect(url_for('dashboard.caregiver_dashboard'))

    today = date.today()
    ensure_daily_dose_records(current_user.id, today)

    active_medicines = Medicine.query.filter_by(user_id=current_user.id, is_active=True).all()
    today_doses = (
        DoseRecord.query
        .join(Medicine)
        .filter(DoseRecord.user_id == current_user.id, DoseRecord.scheduled_date == today)
        .order_by(DoseRecord.scheduled_time.asc())
        .all()
    )

    total_doses = len(today_doses)
    completed_doses = sum(1 for d in today_doses if d.status == 'taken')
    pending_doses = sum(1 for d in today_doses if d.status == 'pending')
    missed_doses = sum(1 for d in today_doses if d.status in ('missed', 'unacknowledged', 'not_taken'))

    now_hhmm = datetime.now().strftime('%H:%M')
    next_dose = next((d for d in today_doses if d.status == 'pending' and d.scheduled_time >= now_hhmm), None)
    if not next_dose:
        next_dose = next((d for d in today_doses if d.status == 'pending'), None)

    recent_activity = (
        DoseRecord.query
        .filter(DoseRecord.user_id == current_user.id, DoseRecord.response_time.isnot(None))
        .order_by(DoseRecord.response_time.desc())
        .limit(8)
        .all()
    )

    return render_template(
        'dashboard/elderly.html',
        today=today,
        total_medicines=len(active_medicines),
        total_doses=total_doses,
        completed_doses=completed_doses,
        pending_doses=pending_doses,
        missed_doses=missed_doses,
        next_dose=next_dose,
        today_doses=today_doses,
        recent_activity=recent_activity,
    )


@dashboard_bp.route('/caregiver-dashboard')
@login_required
def caregiver_dashboard():
    if not current_user.is_caregiver:
        return redirect(url_for('dashboard.index'))

    today = date.today()
    approved_links = CaregiverLink.query.filter_by(
        caregiver_user_id=current_user.id,
        status='approved'
    ).all()

    elder_summaries = []
    for link in approved_links:
        elder = link.elderly_user
        ensure_daily_dose_records(elder.id, today)
        doses = (
            DoseRecord.query
            .filter_by(user_id=elder.id, scheduled_date=today)
            .order_by(DoseRecord.scheduled_time.asc())
            .all()
        )
        elder_summaries.append({
            'elder': elder,
            'doses': doses,
            'taken': sum(1 for d in doses if d.status == 'taken'),
            'not_taken': sum(1 for d in doses if d.status == 'not_taken'),
            'missed': sum(1 for d in doses if d.status in ('missed', 'unacknowledged')),
            'pending': sum(1 for d in doses if d.status == 'pending'),
        })

    notifications = (
        Notification.query
        .filter_by(recipient_id=current_user.id)
        .order_by(Notification.created_at.desc())
        .limit(20)
        .all()
    )

    return render_template(
        'dashboard/caregiver.html',
        today=today,
        elder_summaries=elder_summaries,
        notifications=notifications,
    )


@dashboard_bp.route('/profile', methods=['GET', 'POST'])
@login_required
def profile():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        phone = request.form.get('phone', '').strip()
        if not name or not phone:
            flash('Name and phone number are required.', 'danger')
        else:
            current_user.name = name
            current_user.phone = phone
            db.session.commit()
            flash('Profile updated successfully.', 'success')
        return redirect(url_for('dashboard.profile'))
    return render_template('dashboard/profile.html')


@dashboard_bp.route('/settings', methods=['GET', 'POST'])
@login_required
def settings():
    user_settings = current_user.settings
    if not user_settings:
        user_settings = UserSettings(user_id=current_user.id, language=current_user.language)
        db.session.add(user_settings)
        db.session.commit()

    if request.method == 'POST':
        lang = request.form.get('language', 'en')
        if lang not in ('en', 'ml'):
            lang = 'en'
        current_user.language = lang
        user_settings.language = lang
        user_settings.voice_reminders_enabled = 'voice_reminders_enabled' in request.form
        user_settings.browser_notifications_enabled = 'browser_notifications_enabled' in request.form
        user_settings.notify_caregiver_on_taken = 'notify_caregiver_on_taken' in request.form
        user_settings.notify_caregiver_on_not_taken = 'notify_caregiver_on_not_taken' in request.form
        user_settings.notify_caregiver_on_missed = 'notify_caregiver_on_missed' in request.form
        try:
            grace = int(request.form.get('reminder_grace_period', 30))
            user_settings.reminder_grace_period = max(5, min(180, grace))
        except ValueError:
            user_settings.reminder_grace_period = 30

        db.session.commit()
        flash('Settings saved successfully.', 'success')
        return redirect(url_for('dashboard.settings'))

    return render_template('dashboard/settings.html', settings=user_settings)
