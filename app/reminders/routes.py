from datetime import date, datetime, timedelta, timezone
from flask import Blueprint, render_template, redirect, url_for, flash, request, jsonify, abort
from flask_login import login_required, current_user
from app.extensions import db
from app.models import DoseRecord, Medicine, UserSettings
from app.reminders.scheduler import ensure_daily_dose_records, _notify_caregivers

reminders_bp = Blueprint('reminders', __name__, url_prefix='/reminders')


def _utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


@reminders_bp.route('/')
@login_required
def index():
    today = date.today()
    ensure_daily_dose_records(current_user.id, today)
    doses = (
        DoseRecord.query
        .filter_by(user_id=current_user.id, scheduled_date=today)
        .order_by(DoseRecord.scheduled_time.asc())
        .all()
    )
    return render_template('reminders/index.html', doses=doses, today=today)


@reminders_bp.route('/due')
@login_required
def due_api():
    """Return due/active reminders for the logged-in user as JSON for browser & voice alerts."""
    today = date.today()
    ensure_daily_dose_records(current_user.id, today)
    now_local = datetime.now()
    now_hhmm = now_local.strftime('%H:%M')
    now_utc = _utcnow()

    pending = (
        DoseRecord.query
        .join(Medicine)
        .filter(
            DoseRecord.user_id == current_user.id,
            DoseRecord.scheduled_date == today,
            DoseRecord.status == 'pending',
            DoseRecord.scheduled_time <= now_hhmm,
        )
        .order_by(DoseRecord.scheduled_time.asc())
        .all()
    )

    due_list = []
    for d in pending:
        if d.snoozed_until and now_utc < d.snoozed_until:
            continue
        due_list.append({
            'id': d.id,
            'medicine_name': d.medicine.medicine_name,
            'dosage': d.medicine.dosage,
            'scheduled_time': d.scheduled_time,
            'food_instruction': d.medicine.food_instruction,
        })
    return jsonify({'due': due_list, 'language': current_user.language})


@reminders_bp.route('/confirm/<int:dose_id>', methods=['POST'])
@login_required
def confirm_dose(dose_id):
    dose = DoseRecord.query.get_or_404(dose_id)
    if dose.user_id != current_user.id:
        abort(403)

    if dose.status in ('taken', 'not_taken'):
        flash('This dose has already been confirmed.', 'info')
        return redirect(request.referrer or url_for('dashboard.index'))

    action = request.form.get('action', '').strip().lower()
    if action not in ('taken', 'not_taken'):
        flash('Invalid confirmation action.', 'danger')
        return redirect(request.referrer or url_for('dashboard.index'))

    dose.status = action
    dose.response_time = _utcnow()

    settings = UserSettings.query.filter_by(user_id=current_user.id).first()
    if action == 'taken':
        if settings and settings.notify_caregiver_on_taken:
            _notify_caregivers(
                elder_id=current_user.id,
                medicine_id=dose.medicine_id,
                dose_record_id=dose.id,
                notification_type='dose_taken',
                message=f'{current_user.name} took {dose.medicine.medicine_name} ({dose.medicine.dosage}) scheduled at {dose.scheduled_time}.',
            )
        flash(f'Marked {dose.medicine.medicine_name} as TAKEN.', 'success')
    else:
        if not settings or settings.notify_caregiver_on_not_taken:
            _notify_caregivers(
                elder_id=current_user.id,
                medicine_id=dose.medicine_id,
                dose_record_id=dose.id,
                notification_type='dose_not_taken',
                message=f'{current_user.name} marked {dose.medicine.medicine_name} ({dose.medicine.dosage}) at {dose.scheduled_time} as NOT TAKEN.',
            )
        flash(f'Marked {dose.medicine.medicine_name} as NOT TAKEN.', 'warning')

    db.session.commit()
    return redirect(request.referrer or url_for('dashboard.index'))


@reminders_bp.route('/snooze/<int:dose_id>', methods=['POST'])
@login_required
def snooze_dose(dose_id):
    dose = DoseRecord.query.get_or_404(dose_id)
    if dose.user_id != current_user.id:
        abort(403)
    if dose.status != 'pending':
        flash('Only pending doses can be snoozed.', 'info')
        return redirect(request.referrer or url_for('reminders.index'))

    dose.snoozed_until = _utcnow() + timedelta(minutes=10)
    db.session.commit()
    flash(f'Snoozed {dose.medicine.medicine_name} for 10 minutes.', 'info')
    return redirect(request.referrer or url_for('reminders.index'))
