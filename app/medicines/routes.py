from datetime import datetime, date
from flask import Blueprint, render_template, redirect, url_for, flash, request, abort
from flask_login import login_required, current_user
from app.extensions import db
from app.models import Medicine, MedicineSchedule, Prescription

medicines_bp = Blueprint('medicines', __name__, url_prefix='/medicines')


def _parse_date(value: str, default=None):
    if not value:
        return default
    try:
        return datetime.strptime(value.strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


@medicines_bp.route('/')
@login_required
def index():
    meds = Medicine.query.filter_by(user_id=current_user.id).order_by(Medicine.is_active.desc(), Medicine.created_at.desc()).all()
    return render_template('medicines/index.html', medicines=meds)


@medicines_bp.route('/schedule')
@login_required
def schedule():
    meds = Medicine.query.filter_by(user_id=current_user.id, is_active=True).order_by(Medicine.medicine_name.asc()).all()
    return render_template('medicines/schedule.html', medicines=meds)


@medicines_bp.route('/add', methods=['GET', 'POST'])
@login_required
def add():
    prescriptions = Prescription.query.filter_by(user_id=current_user.id).order_by(Prescription.upload_date.desc()).all()
    if request.method == 'POST':
        name = request.form.get('medicine_name', '').strip()
        dosage = request.form.get('dosage', '').strip()
        frequency = request.form.get('frequency', '').strip()
        food_instruction = request.form.get('food_instruction', 'after_food')
        start_str = request.form.get('start_date', '')
        end_str = request.form.get('end_date', '')
        rx_id_str = request.form.get('prescription_id', '')
        notes = request.form.get('additional_instructions', '').strip()

        morning_time = request.form.get('morning_time', '').strip()
        afternoon_time = request.form.get('afternoon_time', '').strip()
        night_time = request.form.get('night_time', '').strip()

        if not name or not dosage or not frequency:
            flash('Medicine name, dosage, and frequency are required.', 'danger')
            return render_template('medicines/add.html', prescriptions=prescriptions)

        start_dt = _parse_date(start_str, default=date.today())
        end_dt = _parse_date(end_str) if end_str else None
        if start_dt is None or (end_str and end_dt is None):
            flash('Invalid date format.', 'danger')
            return render_template('medicines/add.html', prescriptions=prescriptions)
        if end_dt and end_dt < start_dt:
            flash('End date cannot be earlier than start date.', 'danger')
            return render_template('medicines/add.html', prescriptions=prescriptions)

        if not any([morning_time, afternoon_time, night_time]):
            flash('Please specify at least one scheduled time (Morning, Afternoon, or Night).', 'danger')
            return render_template('medicines/add.html', prescriptions=prescriptions)

        rx_id = int(rx_id_str) if rx_id_str.isdigit() else None
        if rx_id:
            rx = Prescription.query.filter_by(id=rx_id, user_id=current_user.id).first()
            if not rx:
                rx_id = None

        med = Medicine(
            user_id=current_user.id,
            prescription_id=rx_id,
            medicine_name=name,
            dosage=dosage,
            frequency=frequency,
            food_instruction=food_instruction,
            start_date=start_dt,
            end_date=end_dt,
            additional_instructions=notes,
            is_active=True,
        )
        db.session.add(med)
        db.session.flush()

        seen_times = set()
        for label, t_val in (('morning', morning_time), ('afternoon', afternoon_time), ('night', night_time)):
            if t_val and t_val not in seen_times:
                seen_times.add(t_val)
                db.session.add(MedicineSchedule(
                    medicine_id=med.id,
                    period_label=label,
                    scheduled_time=t_val,
                    reminder_enabled=True,
                ))

        db.session.commit()
        flash(f'{name} added to your medicine list.', 'success')
        return redirect(url_for('medicines.index'))

    return render_template('medicines/add.html', prescriptions=prescriptions, today=date.today().isoformat())


@medicines_bp.route('/<int:med_id>/edit', methods=['GET', 'POST'])
@login_required
def edit(med_id):
    med = Medicine.query.get_or_404(med_id)
    if med.user_id != current_user.id:
        abort(403)

    if request.method == 'POST':
        name = request.form.get('medicine_name', '').strip()
        dosage = request.form.get('dosage', '').strip()
        frequency = request.form.get('frequency', '').strip()
        food_instruction = request.form.get('food_instruction', 'after_food')
        start_str = request.form.get('start_date', '')
        end_str = request.form.get('end_date', '')
        notes = request.form.get('additional_instructions', '').strip()

        morning_time = request.form.get('morning_time', '').strip()
        afternoon_time = request.form.get('afternoon_time', '').strip()
        night_time = request.form.get('night_time', '').strip()

        if not name or not dosage or not frequency:
            flash('Medicine name, dosage, and frequency are required.', 'danger')
            return render_template('medicines/edit.html', med=med)

        start_dt = _parse_date(start_str, default=med.start_date)
        end_dt = _parse_date(end_str) if end_str else None
        if end_dt and end_dt < start_dt:
            flash('End date cannot be earlier than start date.', 'danger')
            return render_template('medicines/edit.html', med=med)

        med.medicine_name = name
        med.dosage = dosage
        med.frequency = frequency
        med.food_instruction = food_instruction
        med.start_date = start_dt
        med.end_date = end_dt
        med.additional_instructions = notes

        MedicineSchedule.query.filter_by(medicine_id=med.id).delete()
        seen_times = set()
        for label, t_val in (('morning', morning_time), ('afternoon', afternoon_time), ('night', night_time)):
            if t_val and t_val not in seen_times:
                seen_times.add(t_val)
                db.session.add(MedicineSchedule(
                    medicine_id=med.id,
                    period_label=label,
                    scheduled_time=t_val,
                    reminder_enabled=True,
                ))

        db.session.commit()
        flash(f'{name} updated successfully.', 'success')
        return redirect(url_for('medicines.index'))

    schedule_map = {s.period_label: s.scheduled_time for s in med.schedules}
    return render_template('medicines/edit.html', med=med, schedule_map=schedule_map)


@medicines_bp.route('/<int:med_id>/toggle', methods=['POST'])
@login_required
def toggle(med_id):
    med = Medicine.query.get_or_404(med_id)
    if med.user_id != current_user.id:
        abort(403)
    med.is_active = not med.is_active
    db.session.commit()
    state = 'activated' if med.is_active else 'deactivated'
    flash(f'{med.medicine_name} {state}.', 'info')
    return redirect(url_for('medicines.index'))


@medicines_bp.route('/<int:med_id>/delete', methods=['POST'])
@login_required
def delete(med_id):
    med = Medicine.query.get_or_404(med_id)
    if med.user_id != current_user.id:
        abort(403)
    db.session.delete(med)
    db.session.commit()
    flash('Medicine deleted.', 'info')
    return redirect(url_for('medicines.index'))
