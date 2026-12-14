import calendar
import logging
import os
import re
import secrets
import shutil
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.html import format_html
from django.views.decorators.http import require_POST
from PIL import Image, UnidentifiedImageError

from core.forms import LoginForm, RegistrationForm
from core.dose_actions import (
    DoseActionError,
    confirm_dose_action,
    snooze_dose as snooze_dose_action,
    undo_taken_dose,
)
from core.models import (
    CaregiverLink,
    DoseRecord,
    Medicine,
    MedicineSchedule,
    MedicineReminder,
    Notification,
    NotificationPreferences,
    Prescription,
    User,
    UserSettings,
)
from core.scheduler import ensure_daily_dose_records
from core.time_utils import india_now_naive, india_today


def display_dose_status(dose, now=None):
    """Return a presentation label; never mutate the stored dose status."""
    if dose.status == 'taken':
        return 'taken'
    if dose.status == 'not_taken':
        return 'skipped'
    if dose.status in ('missed', 'unacknowledged'):
        return 'missed'
    now = now or india_now_naive()
    scheduled = datetime.combine(dose.scheduled_date, datetime.strptime(dose.scheduled_time, '%H:%M').time())
    delta = (scheduled - now).total_seconds()
    if delta > 30 * 60:
        return 'upcoming'
    if delta >= -30 * 60:
        return 'due_now'
    return 'overdue'


def add_display_status(doses, now=None):
    for dose in doses:
        dose.display_status = display_dose_status(dose, now)
    return doses

logger = logging.getLogger(__name__)
OCR_REVIEW_CONFIDENCE_THRESHOLD = 80.0


def _parse_date(value: str, default=None):
    if not value:
        return default
    try:
        return datetime.strptime(value.strip(), '%Y-%m-%d').date()
    except ValueError:
        return None


def landing(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    return render(request, 'landing.html')


def register_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    form = RegistrationForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        User.objects.create_user(
            email=form.cleaned_data['email'],
            name=form.cleaned_data['name'].strip(),
            phone=form.cleaned_data['phone'].strip(),
            password=form.cleaned_data['password'],
            role=form.cleaned_data['role'],
            language=form.cleaned_data['language'],
        )
        messages.success(request, 'Account created successfully. You can now log in.')
        return redirect('login')
    return render(request, 'auth/register.html', {'form': form})


def login_view(request):
    if request.user.is_authenticated:
        return redirect('dashboard')
    form = LoginForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        email = form.cleaned_data['email'].strip().lower()
        user = authenticate(request, username=email, password=form.cleaned_data['password'])
        if user is None:
            messages.error(request, 'Invalid email or password.')
            return render(request, 'auth/login.html', {'form': form})
        login(request, user)
        request.session['lang'] = user.language
        next_url = request.GET.get('next')
        if next_url and next_url.startswith('/'):
            return redirect(next_url)
        return redirect('dashboard')
    return render(request, 'auth/login.html', {'form': form})


@login_required
@require_POST
def logout_view(request):
    logout(request)
    messages.info(request, 'You have been logged out.')
    return redirect('landing')


def set_language(request, lang_code):
    if lang_code not in ('en', 'ml'):
        lang_code = 'en'
    request.session['lang'] = lang_code
    if request.user.is_authenticated:
        request.user.language = lang_code
        request.user.save(update_fields=['language'])
        UserSettings.objects.update_or_create(user=request.user, defaults={'language': lang_code})
    referer = request.META.get('HTTP_REFERER')
    if referer:
        return redirect(referer)
    return redirect('dashboard' if request.user.is_authenticated else 'landing')


@login_required
def dashboard(request):
    if request.user.is_caregiver:
        return redirect('caregiver_dashboard')

    today = india_today()
    ensure_daily_dose_records(request.user.id, today)

    active_medicines = Medicine.objects.filter(
        user=request.user,
        is_active=True,
        is_archived=False,
    )
    today_doses = list(
        DoseRecord.objects.filter(
            user=request.user,
            scheduled_date=today,
            medicine__is_active=True,
            medicine__is_archived=False,
        )
        .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
        .select_related('medicine')
        .order_by('scheduled_time')
    )

    total_doses = len(today_doses)
    add_display_status(today_doses)
    for dose in today_doses:
        period = getattr(dose.schedule, 'period_label', '') if dose.schedule_id else ''
        if period == 'morning':
            dose.display_period = 'Morning'
        elif period == 'afternoon':
            dose.display_period = 'Afternoon'
        elif period == 'night':
            dose.display_period = 'Night'
        else:
            hour = int(dose.scheduled_time.split(':')[0])
            dose.display_period = 'Morning' if 5 <= hour < 12 else 'Afternoon' if 12 <= hour < 17 else 'Evening' if 17 <= hour < 21 else 'Night'
    period_order = {'Morning': 0, 'Afternoon': 1, 'Evening': 2, 'Night': 3}
    today_doses.sort(key=lambda dose: (period_order[dose.display_period], dose.scheduled_time))
    completed_doses = sum(1 for d in today_doses if d.status == 'taken')
    pending_doses = sum(1 for d in today_doses if d.status == 'pending')
    missed_doses = sum(1 for d in today_doses if d.status in ('missed', 'unacknowledged'))

    now_hhmm = india_now_naive().strftime('%H:%M')
    next_dose = next((d for d in today_doses if d.status == 'pending' and d.scheduled_time >= now_hhmm), None)
    if not next_dose:
        next_dose = next((d for d in today_doses if d.status == 'pending'), None)

    recent_activity = (
        DoseRecord.objects.filter(user=request.user, response_time__isnull=False)
        .select_related('medicine')
        .order_by('-response_time')[:8]
    )

    from core.inventory_services import inventory_summary, refresh_inventory_alerts

    dashboard_context = {
        'today': today,
        'total_medicines': active_medicines.count(),
        'total_doses': total_doses,
        'completed_doses': completed_doses,
        'pending_doses': pending_doses,
        'missed_doses': missed_doses,
        'next_dose': next_dose,
        'today_doses': today_doses,
        'recent_activity': recent_activity,
        'inventory_alerts': refresh_inventory_alerts(request.user, today),
        'notification_preferences': NotificationPreferences.objects.filter(
            user=request.user
        ).first(),
    }
    dashboard_context.update(inventory_summary(request.user, today))
    return render(request, 'dashboard/elderly.html', dashboard_context)


@login_required
def caregiver_dashboard(request):
    if not request.user.is_caregiver:
        return redirect('dashboard')

    today = india_today()
    approved_links = CaregiverLink.objects.filter(caregiver_user=request.user, status='approved').select_related('elderly_user')

    elder_summaries = []
    for link in approved_links:
        elder = link.elderly_user
        ensure_daily_dose_records(elder.id, today)
        doses = list(
            DoseRecord.objects.filter(
                user=elder,
                scheduled_date=today,
                medicine__is_active=True,
                medicine__is_archived=False,
            )
            .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
            .select_related('medicine')
            .order_by('scheduled_time')
        )
        elder_summaries.append({
            'elder': elder,
            'doses': doses,
            'taken': sum(1 for d in doses if d.status == 'taken'),
            'not_taken': sum(1 for d in doses if d.status == 'not_taken'),
            'missed': sum(1 for d in doses if d.status in ('missed', 'unacknowledged')),
            'pending': sum(1 for d in doses if d.status == 'pending'),
        })

    notifications = Notification.objects.filter(recipient=request.user).order_by('-created_at')[:20]
    from core.inventory_services import inventory_summary, refresh_inventory_alerts

    dashboard_context = {
        'today': today,
        'elder_summaries': elder_summaries,
        'notifications': notifications,
        'inventory_alerts': refresh_inventory_alerts(request.user, today),
        'notification_preferences': NotificationPreferences.objects.filter(
            user=request.user
        ).first(),
    }
    dashboard_context.update(inventory_summary(request.user, today))
    return render(request, 'dashboard/caregiver.html', dashboard_context)


@login_required
def profile_view(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        phone = request.POST.get('phone', '').strip()
        if not name or not phone:
            messages.error(request, 'Name and phone number are required.')
        else:
            request.user.name = name
            request.user.phone = phone
            request.user.save(update_fields=['name', 'phone'])
            messages.success(request, 'Profile updated successfully.')
        return redirect('profile')
    return render(request, 'dashboard/profile.html')


@login_required
def settings_view(request):
    user_settings, _ = UserSettings.objects.get_or_create(
        user=request.user, defaults={'language': request.user.language}
    )
    if request.method == 'POST':
        lang = request.POST.get('language', 'en')
        if lang not in ('en', 'ml'):
            lang = 'en'
        request.user.language = lang
        request.user.save(update_fields=['language'])
        user_settings.language = lang
        user_settings.voice_reminders_enabled = 'voice_reminders_enabled' in request.POST
        voice_language = request.POST.get('voice_language', 'off')
        user_settings.voice_language = voice_language if voice_language in {'off', 'en', 'ml'} else 'off'
        user_settings.voice_reminders_enabled = user_settings.voice_language != 'off'
        user_settings.browser_notifications_enabled = 'browser_notifications_enabled' in request.POST
        user_settings.notify_caregiver_on_taken = 'notify_caregiver_on_taken' in request.POST
        user_settings.notify_caregiver_on_not_taken = 'notify_caregiver_on_not_taken' in request.POST
        user_settings.notify_caregiver_on_missed = 'notify_caregiver_on_missed' in request.POST
        try:
            grace = int(request.POST.get('reminder_grace_period', 30))
            user_settings.reminder_grace_period = max(5, min(180, grace))
        except ValueError:
            user_settings.reminder_grace_period = 30
        user_settings.save()
        messages.success(request, 'Settings saved successfully.')
        return redirect('settings')
    return render(request, 'dashboard/settings.html', {'settings': user_settings})


@login_required
def prescriptions_index(request):
    items = Prescription.objects.filter(user=request.user).order_by('-upload_date')
    return render(request, 'prescriptions/index.html', {'prescriptions': items})


@login_required
def prescription_upload(request):
    from core.ocr_service import (
        MAX_OCR_IMAGE_PIXELS,
        check_tesseract_status,
        extract_text_from_image,
    )

    if request.method == 'POST':
        uploaded = request.FILES.get('prescription_image')
        if not uploaded:
            messages.error(request, 'Please select a prescription image to upload.')
            return redirect('prescription_upload')

        ext = uploaded.name.rsplit('.', 1)[-1].lower() if '.' in uploaded.name else ''
        if ext not in settings.ALLOWED_IMAGE_EXTENSIONS:
            messages.error(request, 'Unsupported file type. Please upload JPG, JPEG, PNG, WEBP, BMP, or TIFF.')
            return redirect('prescription_upload')

        if uploaded.size > settings.MAX_PRESCRIPTION_UPLOAD_SIZE:
            messages.error(request, 'Prescription images must be 10 MB or smaller.')
            return redirect('prescription_upload')

        try:
            with Image.open(uploaded) as image:
                width, height = image.size
                image.verify()
        except (Image.DecompressionBombError, OSError, UnidentifiedImageError, ValueError):
            messages.error(request, 'The uploaded file is not a valid, readable image.')
            return redirect('prescription_upload')
        finally:
            uploaded.seek(0)

        if width < 50 or height < 50:
            messages.error(request, 'The image is too small to read. Please upload a clearer photo.')
            return redirect('prescription_upload')
        if width * height > MAX_OCR_IMAGE_PIXELS:
            messages.error(request, 'Image resolution is too large to process. Please upload an image with fewer pixels.')
            return redirect('prescription_upload')

        rx = Prescription.objects.create(
            user=request.user,
            image=uploaded,
            original_filename=uploaded.name,
            processing_status='pending',
        )
        crop_dir = os.path.join(settings.MEDIA_ROOT, 'prescriptions', 'crops')
        local_image_path = settings.TEMP_DIR / f'prescription-{secrets.token_hex(12)}{Path(rx.image.name).suffix}'
        try:
            with rx.image.open('rb') as stored_image, local_image_path.open('wb') as local_image:
                shutil.copyfileobj(stored_image, local_image)
            ocr_result = extract_text_from_image(
                str(local_image_path),
                settings.TESSERACT_CMD,
                crop_dir=crop_dir,
                ocr_engine=settings.OCR_ENGINE,
            )
        except MemoryError:
            logger.critical('Prescription OCR exhausted process memory.', exc_info=True)
            raise
        except Exception as exc:
            logger.exception('Prescription OCR pipeline failed (exception_type=%s)', type(exc).__name__)
            ocr_result = {
                'success': False,
                'text': '',
                'error': 'We could not process this prescription image. Please try another photo or enter medicines manually.',
            }
        finally:
            try:
                local_image_path.unlink(missing_ok=True)
            except OSError:
                logger.warning('Could not remove temporary OCR image.', exc_info=True)
        rx.extracted_text = ocr_result.get('text') or ''
        rx.processing_status = 'processed' if ocr_result['success'] else 'failed'
        rx.save(update_fields=['extracted_text', 'processing_status'])
        request.session[f'rx_meta_{rx.id}'] = {
            'providers': ocr_result.get('providers', []),
            'tesseract_text': ocr_result.get('tesseract_text', ''),
            'handwriting_text': ocr_result.get('handwriting_text', ''),
            'trocr_text': ocr_result.get('trocr_text', ''),
            'quality_indicator': ocr_result.get('quality_indicator', ''),
            'line_crops': ocr_result.get('line_crops', []),
        }

        if ocr_result.get('warning'):
            messages.warning(request, ocr_result['warning'])
        if not ocr_result['success']:
            messages.error(request, ocr_result.get('error') or 'OCR could not read this image. You can enter medicines manually.')
        else:
            messages.success(request, 'Prescription uploaded and text extracted. Please verify the details below.')
        return redirect('prescription_result', rx_id=rx.id)

    previous = Prescription.objects.filter(user=request.user).order_by('-upload_date')
    ocr_status = check_tesseract_status(settings.TESSERACT_CMD)
    return render(request, 'prescriptions/upload.html', {'prescriptions': previous, 'ocr_status': ocr_status})


@login_required
def prescription_result(request, rx_id):
    from core.ocr_service import parse_prescription_text

    rx = get_object_or_404(Prescription, id=rx_id, user=request.user)
    candidates = parse_prescription_text(rx.extracted_text or '')
    ocr_meta = request.session.get(f'rx_meta_{rx.id}', {})
    return render(request, 'prescriptions/result.html', {'rx': rx, 'candidates': candidates, 'ocr_meta': ocr_meta})


def _duration_end_date(value, start_date):
    if not value:
        return None, None

    match = re.fullmatch(
        r'\s*(?:for\s+)?(\d+)\s*(days?|weeks?|months?)\s*',
        value,
        re.IGNORECASE,
    )
    if not match:
        return None, 'Enter a duration such as 10 days, 2 weeks, or 1 month.'

    amount_text = match.group(1)
    if len(amount_text) > 4:
        return None, 'Duration must be between 1 day and 10 years.'
    amount = int(amount_text)
    unit = match.group(2).lower()
    if amount < 1 or amount > 3650:
        return None, 'Duration must be between 1 day and 10 years.'
    if unit.startswith('day'):
        return start_date + timedelta(days=amount), None
    if unit.startswith('week'):
        return start_date + timedelta(weeks=amount), None

    month_index = start_date.month - 1 + amount
    year = start_date.year + month_index // 12
    month = month_index % 12 + 1
    day = min(start_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day), None


def _prescription_time_suggestion(frequency):
    normalized = re.sub(r'\s+', ' ', (frequency or '').strip().casefold())
    compact = re.sub(r'\s+', '', normalized)
    parts = re.fullmatch(r'(\d+)-(\d+)-(\d+)', compact)
    if parts:
        morning, afternoon, night = (int(value) > 0 for value in parts.groups())
    elif normalized in {'twice daily', 'twice a day', 'bid', 'bd'}:
        morning, afternoon, night = True, False, True
    elif normalized in {'once daily', 'once a day', 'daily', 'od'}:
        morning, afternoon, night = True, False, False
    elif normalized in {'at night', 'nightly', 'every night'}:
        morning, afternoon, night = False, False, True
    elif normalized in {'three times daily', 'thrice daily', 'tid', 'tds'}:
        morning, afternoon, night = True, True, True
    else:
        return None
    if not (morning or afternoon or night):
        return None

    suggestion = {
        'morning_time': '08:00' if morning else '',
        'afternoon_time': '14:00' if afternoon else '',
        'night_time': '21:00' if night else '',
    }
    suggestion['summary'] = ', '.join(
        f'{label} {suggestion[field]}'
        for label, field in (
            ('Morning', 'morning_time'),
            ('Afternoon', 'afternoon_time'),
            ('Night', 'night_time'),
        )
        if suggestion[field]
    )
    return suggestion


@login_required
def prescription_verify(request, rx_id):
    from core.medicine_matcher import match_medicine_candidates
    from core.ocr_service import parse_prescription_text

    ocr_meta = request.session.get(f'rx_meta_{rx_id}', {})
    candidates = parse_prescription_text(
        Prescription.objects.filter(id=rx_id, user=request.user)
        .values_list('extracted_text', flat=True)
        .first()
        or ''
    )

    def candidate_for_index(value):
        try:
            index = int(value)
        except (TypeError, ValueError):
            return None
        return candidates[index] if 0 <= index < len(candidates) else None

    def build_row(values, index, kind='manual', errors=None):
        candidate = candidate_for_index(index)
        match_info = match_medicine_candidates(
            values.get('medicine_name', ''),
            values.get('dosage', ''),
        )
        suggestions = match_info['suggestions']
        uncertain_fields = list(candidate['uncertain_fields']) if candidate is not None else []
        verification_status = match_info['verification_status']
        confidence = None
        if candidate is not None:
            for line in ocr_meta.get('line_crops', []):
                if line.get('text', '').strip() == candidate['raw_line']:
                    confidence = line.get('confidence')
                    break
        low_confidence = (
            isinstance(confidence, (int, float))
            and confidence < OCR_REVIEW_CONFIDENCE_THRESHOLD
        )
        if low_confidence:
            for field in ('medicine_name', 'dosage', 'frequency', 'duration'):
                if field not in uncertain_fields:
                    uncertain_fields.append(field)
        if verification_status != 'READY FOR REVIEW' and 'medicine_name' not in uncertain_fields:
            uncertain_fields.append('medicine_name')
        return {
            **values,
            'row_kind': kind,
            'candidate_index': str(index) if candidate is not None else '',
            'raw_line': candidate['raw_line'] if candidate is not None else '',
            'uncertain_fields': uncertain_fields,
            'verification_status': verification_status,
            'ocr_confidence': confidence,
            'low_confidence': low_confidence,
            'suggestions': suggestions,
            'errors': errors or {},
            'time_suggestion': _prescription_time_suggestion(values.get('frequency', '')),
        }

    if request.method == 'POST':
        with transaction.atomic():
            rx = get_object_or_404(
                Prescription.objects.select_for_update(),
                id=rx_id,
                user=request.user,
            )
            if rx.processing_status == 'verified':
                messages.info(request, 'This prescription has already been confirmed.')
                return redirect('medicines_index')

            submitted_fields = (
                'medicine_name',
                'dosage',
                'frequency',
                'duration',
                'food_instruction',
                'morning_time',
                'afternoon_time',
                'night_time',
                'additional_instructions',
                'send_sms_reminders',
                'row_kind',
                'candidate_index',
            )
            submitted = {
                field: request.POST.getlist(field)
                for field in submitted_fields
            }
            row_count = max((len(values) for values in submitted.values()), default=0)
            rows = []
            general_errors = []
            validated_rows = []
            start_date = india_today()

            if row_count == 0:
                general_errors.append('Add at least one medicine row before confirming.')

            for index in range(row_count):
                values = {
                    field: submitted[field][index].strip()
                    if index < len(submitted[field])
                    else ''
                    for field in submitted_fields
                    if field not in {'row_kind', 'candidate_index'}
                }
                kind = submitted['row_kind'][index] if index < len(submitted['row_kind']) else 'manual'
                candidate_index = (
                    submitted['candidate_index'][index]
                    if index < len(submitted['candidate_index'])
                    else ''
                )
                field_errors = {}

                for field, label, max_length in (
                    ('medicine_name', 'Medicine name', 150),
                    ('dosage', 'Strength / dosage', 80),
                    ('frequency', 'Frequency', 80),
                ):
                    if not values[field]:
                        field_errors[field] = f'{label} is required.'
                    elif len(values[field]) > max_length:
                        field_errors[field] = f'{label} must be {max_length} characters or fewer.'

                if values['food_instruction'] not in dict(Medicine.FOOD_CHOICES):
                    field_errors['food_instruction'] = 'Choose a valid food instruction.'

                values['send_sms_reminders'] = 'on' if values['send_sms_reminders'] == 'on' else 'off'

                parsed_times = {}
                for field in ('morning_time', 'afternoon_time', 'night_time'):
                    value = values[field]
                    if value:
                        try:
                            parsed_time = datetime.strptime(value, '%H:%M')
                            if parsed_time.strftime('%H:%M') != value:
                                raise ValueError
                        except ValueError:
                            field_errors[field] = 'Enter a valid time.'
                        else:
                            parsed_times[field] = value

                if values['send_sms_reminders'] == 'on' and not parsed_times:
                    field_errors['send_sms_reminders'] = 'Choose at least one reminder time before enabling SMS reminders.'

                end_date, duration_error = _duration_end_date(values['duration'], start_date)
                if duration_error:
                    field_errors['duration'] = duration_error

                rows.append(build_row(values, candidate_index, kind, field_errors))
                if not field_errors:
                    validated_rows.append({
                        **values,
                        'end_date': end_date,
                        'parsed_times': parsed_times,
                    })

            if general_errors or any(row['errors'] for row in rows):
                return render(
                    request,
                    'prescriptions/verify.html',
                    {
                        'rx': get_object_or_404(Prescription, id=rx_id, user=request.user),
                        'rows': rows,
                        'general_errors': general_errors,
                        'ocr_meta': ocr_meta,
                    },
                )

            wants_sms_reminders = any(
                row['send_sms_reminders'] == 'on' for row in validated_rows
            )
            preferences = None
            if wants_sms_reminders:
                preferences = NotificationPreferences.objects.select_for_update().filter(
                    user=request.user
                ).first()
            can_create_sms_reminders = bool(
                preferences
                and preferences.phone_number
                and preferences.phone_verified_at
                and preferences.sms_enabled
                and preferences.sms_consent_at
                and not preferences.sms_revoked_at
            )

            for row in validated_rows:
                medicine = Medicine.objects.create(
                    user=request.user,
                    prescription=rx,
                    medicine_name=row['medicine_name'],
                    dosage=row['dosage'],
                    frequency=row['frequency'],
                    food_instruction=row['food_instruction'],
                    start_date=start_date,
                    end_date=row['end_date'],
                    additional_instructions=row['additional_instructions'],
                    is_active=True,
                )
                seen_times = set()
                for label, field in (
                    ('morning', 'morning_time'),
                    ('afternoon', 'afternoon_time'),
                    ('night', 'night_time'),
                ):
                    scheduled_time = row['parsed_times'].get(field, '')
                    if scheduled_time and scheduled_time not in seen_times:
                        seen_times.add(scheduled_time)
                        MedicineSchedule.objects.create(
                            medicine=medicine,
                            period_label=label,
                            scheduled_time=scheduled_time,
                            reminder_enabled=True,
                        )
                if row['send_sms_reminders'] == 'on' and can_create_sms_reminders:
                    for scheduled_time in dict.fromkeys(row['parsed_times'].values()):
                        MedicineReminder.objects.create(
                            user=request.user,
                            medicine=medicine,
                            medicine_name=medicine.medicine_name,
                            dosage=medicine.dosage,
                            reminder_time=datetime.strptime(scheduled_time, '%H:%M').time(),
                            start_date=start_date,
                            end_date=row['end_date'],
                            instructions=medicine.food_instruction,
                            notification_type='sms',
                        )

            rx.processing_status = 'verified'
            rx.save(update_fields=['processing_status'])
            from core.models import AuditLog
            AuditLog.objects.create(
                user=request.user,
                action='medicine_verified_and_saved',
                target_type='Prescription',
                target_id=str(rx.id),
                ip_address=request.META.get('REMOTE_ADDR'),
            )

        messages.success(request, f'{len(validated_rows)} verified medicine(s) added to your schedule.')
        if wants_sms_reminders and not can_create_sms_reminders:
            messages.info(
                request,
                format_html(
                    'SMS reminders were not created. Verify your number and enable SMS consent in '
                    '<a href="{}">Phone &amp; consent</a>.',
                    reverse('notification_preferences'),
                ),
            )
        return redirect('medicines_index')

    rx = get_object_or_404(Prescription, id=rx_id, user=request.user)
    if rx.processing_status == 'verified':
        messages.info(request, 'This prescription has already been confirmed.')
        return redirect('medicines_index')

    rows = []
    for index, candidate in enumerate(candidates):
        rows.append(build_row({
            'medicine_name': candidate['medicine_name'],
            'dosage': candidate['dosage'],
            'frequency': candidate['frequency'],
            'duration': candidate['duration'],
            'food_instruction': candidate['food_instruction'],
            'morning_time': '',
            'afternoon_time': '',
            'night_time': '',
            'additional_instructions': '',
            'send_sms_reminders': 'off',
        }, index, 'ocr'))

    return render(request, 'prescriptions/verify.html', {
        'rx': rx,
        'rows': rows,
        'general_errors': [],
        'ocr_meta': ocr_meta,
    })


@login_required
@require_POST
def prescription_delete(request, rx_id):
    rx = get_object_or_404(Prescription, id=rx_id, user=request.user)
    if rx.image:
        rx.image.delete(save=False)
    rx.delete()
    messages.info(request, 'Prescription deleted.')
    return redirect('prescription_upload')


@login_required
def prescription_image(request, rx_id):
    rx = get_object_or_404(Prescription, id=rx_id, user=request.user)
    if not rx.image or not rx.image.storage.exists(rx.image.name):
        raise Http404('Image not found')
    return FileResponse(rx.image.open('rb'))


@login_required
def medicines_index(request):
    show_archived = request.GET.get('archived') == '1'
    meds = (
        Medicine.objects.filter(user=request.user, is_archived=show_archived)
        .prefetch_related('schedules')
        .order_by('-is_active', '-created_at')
    )
    return render(request, 'medicines/index.html', {
        'medicines': meds,
        'show_archived': show_archived,
    })


@login_required
def check_medicine(request):
    from datetime import datetime
    from core.ocr_service import extract_text_from_image

    result = None
    extracted_text = ''
    expiry_date = None
    if request.method == 'POST':
        photo = request.FILES.get('medicine_photo')
        if not photo:
            result = 'I could not read it clearly. Please move closer, use more light and try again.'
        elif not photo.content_type.startswith('image/') or photo.size > 12 * 1024 * 1024:
            result = 'I could not read it clearly. Please move closer, use more light and try again.'
        else:
            temporary_path = settings.TEMP_DIR / f'medicine-check-{secrets.token_hex(12)}{Path(photo.name).suffix or ".img"}'
            try:
                with temporary_path.open('wb') as target:
                    for chunk in photo.chunks():
                        target.write(chunk)
                ocr = extract_text_from_image(str(temporary_path), settings.TESSERACT_CMD, ocr_engine='tesseract')
                extracted_text = (ocr.get('tesseract_text') or ocr.get('text') or '').strip()
            except Exception:
                logger.exception('Medicine text check OCR failed.')
                extracted_text = ''
            finally:
                try:
                    temporary_path.unlink(missing_ok=True)
                except OSError:
                    logger.warning('Could not remove temporary medicine-check image.', exc_info=True)

            if extracted_text:
                expiry_match = re.search(r'\b(?:EXP\.?\s*)?(\d{1,2})[/-](\d{2,4})\b', extracted_text, re.IGNORECASE)
                if expiry_match:
                    month, year = int(expiry_match.group(1)), int(expiry_match.group(2))
                    if year < 100:
                        year += 2000
                    if 1 <= month <= 12:
                        expiry_date = date(year, month, calendar.monthrange(year, month)[1])
                normalized_ocr = re.sub(r'[^a-z0-9]+', ' ', extracted_text.casefold())
                active_medicines = Medicine.objects.filter(user=request.user, is_active=True, is_archived=False).prefetch_related('schedules')
                name_matches = []
                for medicine in active_medicines:
                    normalized_name = re.sub(r'[^a-z0-9]+', ' ', medicine.medicine_name.casefold()).strip()
                    if normalized_name and re.search(r'(?<![a-z0-9])' + re.escape(normalized_name) + r'(?![a-z0-9])', normalized_ocr):
                        name_matches.append(medicine)
                if not name_matches:
                    result = 'Not in your list.'
                else:
                    ocr_strengths = re.findall(r'\b(\d+(?:\.\d+)?)\s*(mg|mcg|µg|g|ml|%)\b', extracted_text.casefold())
                    medicine = name_matches[0]
                    medicine_strengths = []
                    strength_matches = False
                    for candidate in name_matches:
                        candidate_strengths = re.findall(r'\b(\d+(?:\.\d+)?)\s*(mg|mcg|µg|g|ml|%)\b', candidate.dosage.casefold())
                        candidate_matches = bool(candidate_strengths and any((a, b.replace('µg', 'mcg')) in [(x, y.replace('µg', 'mcg')) for x, y in ocr_strengths] for a, b in candidate_strengths))
                        if candidate_matches:
                            medicine, medicine_strengths, strength_matches = candidate, candidate_strengths, True
                            break
                        if not medicine_strengths:
                            medicine_strengths = candidate_strengths
                    if medicine_strengths and not strength_matches:
                        result = f'Possible match: {medicine.medicine_name}, {medicine.dosage}. Please check the strength.'
                    elif not medicine_strengths:
                        result = f'Possible match: {medicine.medicine_name}. Please check the strength.'
                    else:
                        schedule = medicine.schedules.filter(reminder_enabled=True).order_by('scheduled_time').first()
                        if schedule:
                            hour, minute = map(int, schedule.scheduled_time.split(':'))
                            clock = f"{hour % 12 or 12} o'clock" + (' in the morning' if hour < 12 else ' in the afternoon' if hour < 17 else ' in the evening')
                            result = f'Match: {medicine.medicine_name}, {medicine.dosage.replace("mg", "milligrams")}, is in your list. Scheduled at {clock}.'
                        else:
                            result = f'Match: {medicine.medicine_name}, {medicine.dosage.replace("mg", "milligrams")}, is in your list.'
            else:
                result = 'I could not read it clearly. Please move closer, use more light and try again.'
    if result:
        if expiry_date and expiry_date < india_today():
            result += f' Warning: the printed expiry date {expiry_date.strftime("%m/%Y")} has passed.'
        result += ' Please confirm with your pharmacist or doctor if unsure.'
    return render(request, 'medicines/check.html', {'result': result, 'extracted_text': extracted_text, 'expiry_date': expiry_date})


@login_required
def medicines_schedule(request):
    meds = Medicine.objects.filter(
        user=request.user,
        is_active=True,
        is_archived=False,
    ).prefetch_related('schedules').order_by('medicine_name')
    return render(request, 'medicines/schedule.html', {'medicines': meds})


def _sync_medicine_schedules(medicine, schedule_values):
    desired = []
    seen_times = set()
    for label, scheduled_time in schedule_values:
        if scheduled_time and scheduled_time not in seen_times:
            desired.append((label, scheduled_time))
            seen_times.add(scheduled_time)

    existing = list(
        medicine.schedules.select_for_update().order_by('id')
    )
    by_period = {}
    obsolete = []
    for schedule in existing:
        if schedule.period_label in by_period:
            obsolete.append(schedule)
        else:
            by_period[schedule.period_label] = schedule
    desired_labels = {label for label, _ in desired}

    for label in list(by_period):
        if label not in desired_labels:
            obsolete.append(by_period.pop(label))

    for label, _ in desired:
        if label not in by_period and obsolete:
            schedule = obsolete.pop(0)
            schedule.period_label = label
            schedule.save(update_fields=['period_label'])
            by_period[label] = schedule

    for schedule in obsolete:
        if schedule.dose_records.exists():
            schedule.reminder_enabled = False
            schedule.save(update_fields=['reminder_enabled'])
        else:
            schedule.delete()

    changing = [
        by_period[label]
        for label, scheduled_time in desired
        if label in by_period and by_period[label].scheduled_time != scheduled_time
    ]
    current_times = set(
        medicine.schedules.values_list('scheduled_time', flat=True)
    )
    desired_times = {scheduled_time for _, scheduled_time in desired}
    disabled_conflicts = list(
        medicine.schedules.filter(
            reminder_enabled=False,
            scheduled_time__in=desired_times,
        )
    )
    to_move = list(dict.fromkeys(changing + disabled_conflicts))
    reserved_times = current_times | desired_times
    temporary_times = []
    if to_move:
        for hour in range(24):
            for minute in range(60):
                candidate = f'{hour:02d}:{minute:02d}'
                if candidate not in reserved_times:
                    temporary_times.append(candidate)
                    reserved_times.add(candidate)
                    if len(temporary_times) == len(to_move):
                        break
            if len(temporary_times) == len(to_move):
                break
    if len(temporary_times) != len(to_move):
        raise ValueError('Could not safely update the medicine schedule.')

    for schedule, temporary_time in zip(to_move, temporary_times):
        schedule.scheduled_time = temporary_time
        schedule.save(update_fields=['scheduled_time'])

    for label, scheduled_time in desired:
        schedule = by_period.get(label)
        if schedule is None:
            MedicineSchedule.objects.create(
                medicine=medicine,
                period_label=label,
                scheduled_time=scheduled_time,
                reminder_enabled=True,
            )
        else:
            schedule.scheduled_time = scheduled_time
            schedule.reminder_enabled = True
            schedule.save(update_fields=['scheduled_time', 'reminder_enabled'])


@login_required
def medicines_add(request):
    prescriptions = Prescription.objects.filter(user=request.user).order_by('-upload_date')
    if request.method == 'POST':
        name = request.POST.get('medicine_name', '').strip()
        dosage = request.POST.get('dosage', '').strip()
        frequency = request.POST.get('frequency', '').strip()
        food_instruction = request.POST.get('food_instruction', 'after_food')
        start_str = request.POST.get('start_date', '')
        end_str = request.POST.get('end_date', '')
        rx_id_str = request.POST.get('prescription_id', '')
        notes = request.POST.get('additional_instructions', '').strip()
        morning_time = request.POST.get('morning_time', '').strip()
        afternoon_time = request.POST.get('afternoon_time', '').strip()
        night_time = request.POST.get('night_time', '').strip()

        if not name or not dosage or not frequency:
            messages.error(request, 'Medicine name, dosage, and frequency are required.')
            return render(request, 'medicines/add.html', {'prescriptions': prescriptions, 'today': date.today().isoformat()})

        start_dt = _parse_date(start_str, default=date.today())
        end_dt = _parse_date(end_str) if end_str else None
        if start_dt is None or (end_str and end_dt is None):
            messages.error(request, 'Invalid date format.')
            return render(request, 'medicines/add.html', {'prescriptions': prescriptions, 'today': date.today().isoformat()})
        if end_dt and end_dt < start_dt:
            messages.error(request, 'End date cannot be earlier than start date.')
            return render(request, 'medicines/add.html', {'prescriptions': prescriptions, 'today': date.today().isoformat()})
        if not any([morning_time, afternoon_time, night_time]):
            messages.error(request, 'Please specify at least one scheduled time (Morning, Afternoon, or Night).')
            return render(request, 'medicines/add.html', {'prescriptions': prescriptions, 'today': date.today().isoformat()})

        rx = Prescription.objects.filter(id=int(rx_id_str), user=request.user).first() if rx_id_str.isdigit() else None
        with transaction.atomic():
            med = Medicine.objects.create(
                user=request.user,
                prescription=rx,
                medicine_name=name,
                dosage=dosage,
                frequency=frequency,
                food_instruction=food_instruction,
                start_date=start_dt,
                end_date=end_dt,
                additional_instructions=notes,
                is_active=True,
            )
            _sync_medicine_schedules(
                med,
                (
                    ('morning', morning_time),
                    ('afternoon', afternoon_time),
                    ('night', night_time),
                ),
            )
        messages.success(request, f'{name} added to your medicine list.')
        return redirect('medicines_index')

    return render(request, 'medicines/add.html', {'prescriptions': prescriptions, 'today': date.today().isoformat()})


@login_required
def medicines_edit(request, med_id):
    med = get_object_or_404(Medicine, id=med_id, user=request.user)
    if request.method == 'POST':
        name = request.POST.get('medicine_name', '').strip()
        dosage = request.POST.get('dosage', '').strip()
        frequency = request.POST.get('frequency', '').strip()
        food_instruction = request.POST.get('food_instruction', 'after_food')
        start_str = request.POST.get('start_date', '')
        end_str = request.POST.get('end_date', '')
        notes = request.POST.get('additional_instructions', '').strip()
        morning_time = request.POST.get('morning_time', '').strip()
        afternoon_time = request.POST.get('afternoon_time', '').strip()
        night_time = request.POST.get('night_time', '').strip()

        if not name or not dosage or not frequency:
            messages.error(request, 'Medicine name, dosage, and frequency are required.')
            return redirect('medicines_edit', med_id=med.id)

        start_dt = _parse_date(start_str, default=med.start_date)
        end_dt = _parse_date(end_str) if end_str else None
        if start_dt is None or (end_str and end_dt is None):
            messages.error(request, 'Invalid date format.')
            return redirect('medicines_edit', med_id=med.id)
        if end_dt and end_dt < start_dt:
            messages.error(request, 'End date cannot be earlier than start date.')
            return redirect('medicines_edit', med_id=med.id)

        if not any([morning_time, afternoon_time, night_time]):
            messages.error(request, 'Please specify at least one scheduled time.')
            return redirect('medicines_edit', med_id=med.id)

        with transaction.atomic():
            med = Medicine.objects.select_for_update().get(id=med_id, user=request.user)
            if med.is_active and not med.is_archived:
                ensure_daily_dose_records(med.user_id, india_today())
            med.medicine_name = name
            med.dosage = dosage
            med.frequency = frequency
            med.food_instruction = food_instruction
            med.start_date = start_dt
            med.end_date = end_dt
            med.additional_instructions = notes
            med.save()
            _sync_medicine_schedules(
                med,
                (
                    ('morning', morning_time),
                    ('afternoon', afternoon_time),
                    ('night', night_time),
                )
            )
        messages.success(request, f'{name} updated successfully.')
        return redirect('medicines_index')

    schedule_map = {
        s.period_label: s.scheduled_time
        for s in med.schedules.filter(reminder_enabled=True)
    }
    return render(request, 'medicines/edit.html', {'med': med, 'schedule_map': schedule_map})


@login_required
@require_POST
def medicines_toggle(request, med_id):
    with transaction.atomic():
        med = get_object_or_404(
            Medicine.objects.select_for_update(),
            id=med_id,
            user=request.user,
        )
        if med.is_archived:
            messages.error(request, 'Restore this medicine before changing its active status.')
            return redirect('medicines_index')
        med.is_active = not med.is_active
        med.save(update_fields=['is_active'])
    state = 'activated' if med.is_active else 'deactivated'
    messages.info(request, f'{med.medicine_name} {state}.')
    return redirect('medicines_index')


@login_required
@require_POST
def medicines_delete(request, med_id):
    with transaction.atomic():
        med = get_object_or_404(
            Medicine.objects.select_for_update(),
            id=med_id,
            user=request.user,
        )
        med.is_archived = True
        med.save(update_fields=['is_archived'])
    messages.info(request, 'Medicine archived. Its dose history has been retained.')
    return redirect(f'{reverse("medicines_index")}?archived=1')


@login_required
@require_POST
def medicines_restore(request, med_id):
    with transaction.atomic():
        med = get_object_or_404(
            Medicine.objects.select_for_update(),
            id=med_id,
            user=request.user,
        )
        med.is_archived = False
        med.save(update_fields=['is_archived'])
    messages.success(request, 'Medicine restored.')
    return redirect('medicines_index')


@login_required
def reminders_index(request):
    today = india_today()
    ensure_daily_dose_records(request.user.id, today)
    doses = (
        DoseRecord.objects.filter(
            user=request.user,
            scheduled_date=today,
            medicine__is_active=True,
            medicine__is_archived=False,
        )
        .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
        .select_related('medicine')
        .order_by('scheduled_time')
    )
    doses = add_display_status(list(doses))
    return render(request, 'reminders/index.html', {'doses': doses, 'today': today})


@login_required
def reminders_due_api(request):
    today = india_today()
    ensure_daily_dose_records(request.user.id, today)
    now_local = india_now_naive()
    now_hhmm = now_local.strftime('%H:%M')

    pending = (
        DoseRecord.objects.filter(
            user=request.user,
            scheduled_date=today,
            status='pending',
            scheduled_time__lte=now_hhmm,
            medicine__is_active=True,
            medicine__is_archived=False,
        )
        .filter(Q(schedule__isnull=True) | Q(schedule__reminder_enabled=True))
        .select_related('medicine')
        .order_by('scheduled_time')
    )
    due_list = []
    for d in pending:
        if d.snoozed_until and now_local < d.snoozed_until:
            continue
        due_list.append({
            'id': d.id,
            'medicine_name': d.medicine.medicine_name,
            'dosage': d.medicine.dosage,
            'scheduled_time': d.scheduled_time,
            'food_instruction': d.medicine.food_instruction,
        })
    return JsonResponse({'due': due_list, 'language': request.user.language})


@login_required
@require_POST
def confirm_dose(request, dose_id):
    action = request.POST.get('action', '').strip().lower()
    try:
        dose, changed = confirm_dose_action(request.user.id, dose_id, action)
    except DoseRecord.DoesNotExist:
        raise Http404
    except DoseActionError as exc:
        messages.error(request, str(exc))
        return redirect(request.META.get('HTTP_REFERER') or 'dashboard')

    if not changed:
        messages.info(request, 'This dose has already been confirmed.')
    elif action == 'taken':
        messages.success(request, f'Marked {dose.medicine.medicine_name} as TAKEN.')
    else:
        messages.warning(request, f'Marked {dose.medicine.medicine_name} as SKIPPED.')

    return redirect(request.META.get('HTTP_REFERER') or 'dashboard')


@login_required
@require_POST
def undo_dose(request, dose_id):
    dose, changed = undo_taken_dose(request.user.id, dose_id)
    if dose is None:
        get_object_or_404(DoseRecord, id=dose_id, user=request.user)
        messages.info(request, 'Only a Taken dose can be undone.')
    elif changed:
        messages.success(
            request,
            'Taken status undone. The dose is pending again; stock was not changed.',
        )
    else:
        messages.info(request, 'This dose is not currently marked Taken.')
    return redirect(request.META.get('HTTP_REFERER') or 'dashboard')


@login_required
@require_POST
def snooze_dose(request, dose_id):
    try:
        dose = snooze_dose_action(request.user.id, dose_id)
    except DoseRecord.DoesNotExist:
        raise Http404
    except DoseActionError as exc:
        messages.info(request, str(exc))
        return redirect(request.META.get('HTTP_REFERER') or 'reminders_index')
    messages.info(
        request,
        f'Snoozed {dose.medicine.medicine_name} for 10 minutes. '
        'The in-app reminder will reappear after snooze; no follow-up SMS is sent.',
    )
    return redirect(request.META.get('HTTP_REFERER') or 'reminders_index')


@login_required
def caregivers_index(request):
    if request.user.is_elderly:
        links = CaregiverLink.objects.filter(elderly_user=request.user).select_related('caregiver_user').order_by('-created_at')
    else:
        links = CaregiverLink.objects.filter(caregiver_user=request.user).select_related('elderly_user').order_by('-created_at')
    return render(request, 'caregivers/index.html', {'links': links})


@login_required
@require_POST
def caregivers_generate_code(request):
    if not request.user.is_elderly:
        messages.warning(request, 'Only elderly users can generate caregiver invitation codes.')
        return redirect('caregivers_index')
    code = secrets.token_hex(4).upper()
    CaregiverLink.objects.create(elderly_user=request.user, invitation_code=code, status='pending_code')
    messages.success(request, f'Invitation code generated: {code}')
    return redirect('caregivers_index')


@login_required
@require_POST
def caregivers_request_link(request):
    if not request.user.is_caregiver:
        messages.warning(request, 'Only caregivers can enter an invitation code.')
        return redirect('caregivers_index')

    code = request.POST.get('invitation_code', '').strip().upper()
    if not code:
        messages.error(request, 'Please enter an invitation code.')
        return redirect('caregivers_index')

    link = CaregiverLink.objects.filter(invitation_code=code, status='pending_code').first()
    if not link:
        messages.error(request, 'Invalid or already used invitation code.')
        return redirect('caregivers_index')

    existing = CaregiverLink.objects.filter(
        elderly_user=link.elderly_user,
        caregiver_user=request.user,
        status__in=['pending_approval', 'approved'],
    ).exists()
    if existing:
        messages.info(request, 'You already have an active or pending link with this user.')
        return redirect('caregivers_index')

    link.caregiver_user = request.user
    link.status = 'pending_approval'
    link.save(update_fields=['caregiver_user', 'status'])

    Notification.objects.create(
        recipient=link.elderly_user,
        related_user=request.user,
        notification_type='caregiver_request',
        message=f'Caregiver {request.user.name} ({request.user.email}) requested to link with your account.',
    )
    messages.success(request, 'Link request sent. Waiting for the elderly user to approve.')
    return redirect('caregivers_index')


@login_required
@require_POST
def caregivers_approve(request, link_id):
    link = get_object_or_404(CaregiverLink, id=link_id, elderly_user=request.user)
    if link.status != 'pending_approval':
        messages.warning(request, 'This request is not awaiting approval.')
        return redirect('caregivers_index')
    link.status = 'approved'
    link.save(update_fields=['status'])
    if link.caregiver_user:
        Notification.objects.create(
            recipient=link.caregiver_user,
            related_user=request.user,
            notification_type='caregiver_request',
            message=f'{request.user.name} approved your caregiver link request.',
        )
    messages.success(request, 'Caregiver access approved.')
    return redirect('caregivers_index')


@login_required
@require_POST
def caregivers_revoke(request, link_id):
    link = get_object_or_404(CaregiverLink, id=link_id)
    if link.elderly_user != request.user and link.caregiver_user != request.user:
        raise Http404('Not found')
    link.status = 'revoked'
    link.save(update_fields=['status'])
    messages.info(request, 'Caregiver link removed.')
    return redirect('caregivers_index')


@login_required
def notifications_view(request):
    notifs = Notification.objects.filter(recipient=request.user).order_by('-created_at')[:100]
    return render(request, 'caregivers/notifications.html', {'notifications': notifs})


@login_required
@require_POST
def notifications_mark_read(request):
    Notification.objects.filter(recipient=request.user, is_read=False).update(is_read=True)
    messages.success(request, 'All notifications marked as read.')
    return redirect('notifications')


@login_required
def history_index(request):
    status_filter = request.GET.get('status', '').strip()
    medicine_filter = request.GET.get('medicine_id', '').strip()
    date_filter = request.GET.get('date', '').strip()
    search_query = request.GET.get('q', '').strip()

    qs = DoseRecord.objects.filter(user=request.user).select_related('medicine')
    if status_filter:
        qs = qs.filter(status=status_filter)
    if medicine_filter.isdigit():
        qs = qs.filter(medicine_id=int(medicine_filter))
    if date_filter:
        dt = _parse_date(date_filter)
        if dt:
            qs = qs.filter(scheduled_date=dt)
    if search_query:
        qs = qs.filter(medicine__medicine_name__icontains=search_query)

    qs = qs.order_by('-scheduled_date', '-scheduled_time')
    paginator = Paginator(qs, 20)
    page_obj = paginator.get_page(request.GET.get('page', 1))
    medicines = Medicine.objects.filter(user=request.user).order_by('medicine_name')

    return render(request, 'history/index.html', {
        'records': page_obj.object_list,
        'page_obj': page_obj,
        'medicines': medicines,
        'status_filter': status_filter,
        'medicine_filter': medicine_filter,
        'date_filter': date_filter,
        'search_query': search_query,
    })
