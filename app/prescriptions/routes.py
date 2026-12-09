import os
import uuid
from datetime import date, timedelta
from flask import Blueprint, render_template, redirect, url_for, flash, request, current_app, send_from_directory, abort
from flask_login import login_required, current_user
from werkzeug.utils import secure_filename

from app.extensions import db
from app.models import Prescription, Medicine, MedicineSchedule
from app.prescriptions.ocr_service import extract_text_from_image, parse_prescription_text

prescriptions_bp = Blueprint('prescriptions', __name__, url_prefix='/prescriptions')


def allowed_file(filename: str) -> bool:
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in current_app.config['ALLOWED_EXTENSIONS']


@prescriptions_bp.route('/')
@login_required
def index():
    items = Prescription.query.filter_by(user_id=current_user.id).order_by(Prescription.upload_date.desc()).all()
    return render_template('prescriptions/index.html', prescriptions=items)


@prescriptions_bp.route('/upload', methods=['GET', 'POST'])
@login_required
def upload():
    if request.method == 'POST':
        if 'prescription_image' not in request.files:
            flash('No file part in the request.', 'danger')
            return redirect(url_for('prescriptions.upload'))

        file = request.files['prescription_image']
        if not file or file.filename == '':
            flash('Please select a prescription image to upload.', 'danger')
            return redirect(url_for('prescriptions.upload'))

        if not allowed_file(file.filename):
            flash('Unsupported file type. Please upload JPG, JPEG, PNG, WEBP, BMP, or TIFF.', 'danger')
            return redirect(url_for('prescriptions.upload'))

        os.makedirs(current_app.config['UPLOAD_FOLDER'], exist_ok=True)
        safe_name = secure_filename(file.filename)
        unique_name = f'{current_user.id}_{uuid.uuid4().hex[:12]}_{safe_name}'
        save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], unique_name)
        file.save(save_path)

        ocr_result = extract_text_from_image(save_path, current_app.config.get('TESSERACT_CMD'))
        status = 'processed' if ocr_result['success'] else 'failed'

        rx = Prescription(
            user_id=current_user.id,
            image_path=unique_name,
            original_filename=safe_name,
            extracted_text=ocr_result.get('text') or '',
            processing_status=status,
        )
        db.session.add(rx)
        db.session.commit()

        if ocr_result.get('warning'):
            flash(ocr_result['warning'], 'warning')
        if not ocr_result['success']:
            flash(ocr_result['error'], 'warning')
        else:
            flash('Prescription uploaded and text extracted. Please verify the details below.', 'success')

        return redirect(url_for('prescriptions.view_result', rx_id=rx.id))

    previous = Prescription.query.filter_by(user_id=current_user.id).order_by(Prescription.upload_date.desc()).all()
    return render_template('prescriptions/upload.html', prescriptions=previous)


@prescriptions_bp.route('/<int:rx_id>')
@login_required
def view_result(rx_id):
    rx = Prescription.query.get_or_404(rx_id)
    if rx.user_id != current_user.id:
        abort(403)
    candidates = parse_prescription_text(rx.extracted_text or '')
    return render_template('prescriptions/result.html', rx=rx, candidates=candidates)


@prescriptions_bp.route('/<int:rx_id>/verify', methods=['GET', 'POST'])
@login_required
def verify(rx_id):
    rx = Prescription.query.get_or_404(rx_id)
    if rx.user_id != current_user.id:
        abort(403)

    if request.method == 'POST':
        names = request.form.getlist('medicine_name')
        dosages = request.form.getlist('dosage')
        frequencies = request.form.getlist('frequency')
        food_instructions = request.form.getlist('food_instruction')
        mornings = request.form.getlist('morning_time')
        afternoons = request.form.getlist('afternoon_time')
        nights = request.form.getlist('night_time')
        notes_list = request.form.getlist('additional_instructions')

        saved_count = 0
        for idx, name in enumerate(names):
            med_name = name.strip()
            dosage = dosages[idx].strip() if idx < len(dosages) else ''
            if not med_name or not dosage:
                continue

            freq = frequencies[idx].strip() if idx < len(frequencies) and frequencies[idx].strip() else 'As directed'
            food = food_instructions[idx] if idx < len(food_instructions) else 'after_food'
            notes = notes_list[idx].strip() if idx < len(notes_list) else ''

            med = Medicine(
                user_id=current_user.id,
                prescription_id=rx.id,
                medicine_name=med_name,
                dosage=dosage,
                frequency=freq,
                food_instruction=food,
                start_date=date.today(),
                end_date=date.today() + timedelta(days=30),
                additional_instructions=notes,
                is_active=True,
            )
            db.session.add(med)
            db.session.flush()

            m_time = mornings[idx].strip() if idx < len(mornings) else ''
            a_time = afternoons[idx].strip() if idx < len(afternoons) else ''
            n_time = nights[idx].strip() if idx < len(nights) else ''

            for label, t_val in (('morning', m_time), ('afternoon', a_time), ('night', n_time)):
                if t_val:
                    db.session.add(MedicineSchedule(
                        medicine_id=med.id,
                        period_label=label,
                        scheduled_time=t_val,
                        reminder_enabled=True,
                    ))
            saved_count += 1

        if saved_count == 0:
            flash('Please provide at least one valid medicine name and dosage before confirming.', 'danger')
            return redirect(url_for('prescriptions.verify', rx_id=rx.id))

        rx.processing_status = 'verified'
        db.session.commit()
        flash(f'{saved_count} verified medicine(s) added to your schedule.', 'success')
        return redirect(url_for('medicines.index'))

    candidates = parse_prescription_text(rx.extracted_text or '')
    return render_template('prescriptions/verify.html', rx=rx, candidates=candidates)


@prescriptions_bp.route('/<int:rx_id>/delete', methods=['POST'])
@login_required
def delete(rx_id):
    rx = Prescription.query.get_or_404(rx_id)
    if rx.user_id != current_user.id:
        abort(403)

    file_path = os.path.join(current_app.config['UPLOAD_FOLDER'], rx.image_path)
    if os.path.isfile(file_path):
        try:
            os.remove(file_path)
        except OSError:
            pass

    db.session.delete(rx)
    db.session.commit()
    flash('Prescription deleted.', 'info')
    return redirect(url_for('prescriptions.upload'))


@prescriptions_bp.route('/image/<int:rx_id>')
@login_required
def serve_image(rx_id):
    rx = Prescription.query.get_or_404(rx_id)
    if rx.user_id != current_user.id:
        abort(403)
    return send_from_directory(current_app.config['UPLOAD_FOLDER'], rx.image_path)
