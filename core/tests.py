import io
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import StringIO
from threading import Barrier
from unittest import skipUnless
from types import SimpleNamespace
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.db import IntegrityError, connection, transaction
from django.db import close_old_connections
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw, ImageFont

from core.models import (
    CaregiverLink,
    DoseRecord,
    InventoryAlert,
    InventoryBatch,
    InventoryTransaction,
    Medicine,
    MedicineReminder,
    MedicineSchedule,
    Notification,
    NotificationPreferences,
    PhoneVerification,
    ReminderNotificationDelivery,
    Prescription,
    ReminderNotificationLog,
    User,
    UserSettings,
)
from core.ocr_service import check_tesseract_status, extract_text_from_image, parse_prescription_text
from core.reminder_services import (
    VerificationError,
    process_due_reminders,
    request_phone_verification,
    update_notification_preferences,
    verify_phone_number,
)
from core.dose_actions import confirm_dose_action
from core.scheduler import ensure_daily_dose_records, process_due_reminders as process_missed_doses
from core.time_utils import INDIA_TIME_ZONE, format_time_ampm, format_time_spoken, india_now, india_now_naive, india_today
from core.twilio_service import (
    TwilioDeliveryError,
    TwilioMessageResult,
    TwilioVerificationResult,
    check_phone_verification,
    send_message,
    start_phone_verification,
)


class TimeDisplayFormattingTests(SimpleTestCase):
    def test_24_hour_values_render_as_ascii_12_hour_values(self):
        expected = {
            '08:00': '8:00 AM',
            '21:00': '9:00 PM',
            '00:00': '12:00 AM',
            '12:00': '12:00 PM',
            '12:30': '12:30 PM',
        }
        for stored, displayed in expected.items():
            with self.subTest(stored=stored):
                self.assertEqual(format_time_ampm(stored), displayed)

    def test_spoken_sms_time_keeps_minutes_and_clear_am_pm_period(self):
        self.assertEqual(format_time_spoken(time(8, 0)), "8 o'clock in the morning")
        self.assertEqual(format_time_spoken(time(8, 30)), '8:30 in the morning')
        self.assertEqual(format_time_spoken(time(21, 0)), "9 o'clock in the evening")

class MediCareDjangoTests(TestCase):
    def test_voice_setting_accepts_and_saves_each_supported_value(self):
        self._register('Voice User', 'voice-user@example.com', '9876543291', 'secret123')
        self._login('voice-user@example.com', 'secret123')
        user = User.objects.get(email='voice-user@example.com')
        for language in ('off', 'en', 'ml'):
            with self.subTest(voice_language=language):
                response = self.client.post(reverse('settings'), {
                    'language': 'en',
                    'voice_language': language,
                    'reminder_grace_period': '30',
                })
                self.assertEqual(response.status_code, 302)
                self.assertEqual(UserSettings.objects.get(user=user).voice_language, language)

    def test_settings_page_shows_voice_option_and_dashboard_voice_controls(self):
        self._register('Voice UI User', 'voice-ui@example.com', '9876543292', 'secret123')
        self._login('voice-ui@example.com', 'secret123')

        settings_page = self.client.get(reverse('settings'))
        self.assertContains(settings_page, 'Voice reminders')
        self.assertContains(settings_page, 'name="voice_language"')
        self.assertContains(settings_page, 'English')
        self.assertContains(settings_page, 'Malayalam')
        self.assertContains(settings_page, 'Off')

        user = User.objects.get(email='voice-ui@example.com')
        medicine = Medicine.objects.create(
            user=user, medicine_name='Voice Test medicine', dosage='10 mg',
            frequency='Daily', start_date=india_today(),
        )
        MedicineSchedule.objects.create(medicine=medicine, period_label='morning', scheduled_time='08:00')
        dashboard = self.client.get(reverse('dashboard'))
        self.assertContains(dashboard, 'Turn on voice')
        self.assertContains(dashboard, 'onclick="readTodaysMedicines()"')
        self.assertContains(dashboard, 'Read aloud')
        self.assertContains(dashboard, 'id="voiceLiveStatus"')
        self.assertContains(dashboard, 'aria-live="polite"')

    def test_voice_setting_update_only_changes_logged_in_user(self):
        self._register('Voice Owner', 'voice-owner@example.com', '9876543293', 'secret123')
        self._register('Other Owner', 'other-owner@example.com', '9876543294', 'secret123')
        first = User.objects.get(email='voice-owner@example.com')
        second = User.objects.get(email='other-owner@example.com')
        UserSettings.objects.update_or_create(user=first, defaults={'voice_language': 'en'})
        UserSettings.objects.update_or_create(user=second, defaults={'voice_language': 'ml'})

        self._login('voice-owner@example.com', 'secret123')
        response = self.client.post(reverse('settings'), {
            'language': 'en', 'voice_language': 'off', 'reminder_grace_period': '30',
        })

        self.assertEqual(response.status_code, 302)
        self.assertEqual(UserSettings.objects.get(user=first).voice_language, 'off')
        self.assertEqual(UserSettings.objects.get(user=second).voice_language, 'ml')

    def test_public_pages_render_page_content(self):
        public_page_text = {
            'landing': 'എല്ലാവർക്കും പ്രാപ്യമായ ആരോഗ്യ സാങ്കേതികവിദ്യ',
            'login': 'name="email"',
            'register': 'name="name"',
            'features': 'Features',
        }
        for url_name, expected_text in public_page_text.items():
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_text)
                if url_name == 'landing':
                    self.assertNotContains(response, 'Accessible Healthcare Technology')

    def _register(self, name, email, phone, password, role='elderly', language='en'):
        return self.client.post(reverse('register'), {
            'name': name,
            'email': email,
            'phone': phone,
            'role': role,
            'language': language,
            'password': password,
            'confirm_password': password,
        }, follow=True)

    def _login(self, email, password):
        return self.client.post(reverse('login'), {
            'email': email,
            'password': password,
        }, follow=True)

    def test_auth_and_role_protection(self):
        resp = self.client.get(reverse('dashboard'))
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/auth/login/', resp.url)

        resp = self._register('Ravi Kumar', 'ravi@example.com', '9876543210', 'secret123', role='elderly')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Account created successfully')

        resp = self._login('ravi@example.com', 'wrongpass')
        self.assertContains(resp, 'Invalid email or password')

        resp = self._login('ravi@example.com', 'secret123')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Ravi Kumar')

        resp = self.client.post(reverse('logout'), follow=True)
        self.assertContains(resp, 'You have been logged out')

    @override_settings(
        DEBUG=False,
        ALLOWED_HOSTS=['prescription-reader-xtma.onrender.com'],
        CSRF_TRUSTED_ORIGINS=['https://prescription-reader-xtma.onrender.com'],
        SECURE_PROXY_SSL_HEADER=('HTTP_X_FORWARDED_PROTO', 'https'),
        SECURE_SSL_REDIRECT=True,
        CSRF_COOKIE_SECURE=True,
        CSRF_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_SAMESITE='Lax',
    )
    def test_render_https_login_csrf_cookie_and_post(self):
        User.objects.create_user(
            email='render-login@example.com',
            name='Render Login User',
            phone='9876543217',
            password='secret123',
        )
        client = Client(enforce_csrf_checks=True)
        host = 'prescription-reader-xtma.onrender.com'
        origin = f'https://{host}'

        response = client.get(
            reverse('login'),
            secure=True,
            HTTP_HOST=host,
            HTTP_X_FORWARDED_PROTO='https',
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)
        self.assertTrue(response.cookies['csrftoken']['secure'])
        self.assertEqual(response.cookies['csrftoken']['samesite'], 'Lax')
        token_match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', response.content)
        self.assertIsNotNone(token_match)

        response = client.post(
            reverse('login'),
            {'email': 'render-login@example.com', 'password': 'secret123', 'csrfmiddlewaretoken': 'invalid'},
            secure=True,
            HTTP_HOST=host,
            HTTP_ORIGIN=origin,
            HTTP_X_FORWARDED_PROTO='https',
        )
        self.assertEqual(response.status_code, 403)

        response = client.post(
            reverse('login'),
            {
                'email': 'render-login@example.com',
                'password': 'secret123',
                'csrfmiddlewaretoken': token_match.group(1).decode(),
            },
            secure=True,
            HTTP_HOST=host,
            HTTP_ORIGIN=origin,
            HTTP_X_FORWARDED_PROTO='https',
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.cookies['sessionid']['secure'])
        self.assertEqual(response.cookies['sessionid']['samesite'], 'Lax')

    def test_hybrid_ocr_mode_keeps_rapidocr_fallback(self):
        handwriting_result = {
            'available': True,
            'provider': 'RapidOCR (ONNXRuntime)',
            'text': 'Tab. Metformin 500 mg 1-0-1',
            'lines': [],
            'error': None,
        }
        with patch('core.ocr_service.run_handwriting_ocr', return_value=handwriting_result) as rapidocr:
            with patch(
                'core.ocr_service.check_tesseract_status',
                return_value={'available': False, 'error': 'Tesseract unavailable'},
            ):
                result = extract_text_from_image('unused.png', ocr_engine='hybrid')

        rapidocr.assert_called_once_with('unused.png')
        self.assertTrue(result['success'])
        self.assertIn('Metformin', result['text'])
        self.assertEqual(result['providers'], ['RapidOCR (ONNXRuntime)'])

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
        'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
    })
    def test_prescription_upload_and_ocr_parsing(self):
        self._register('Asha Devi', 'asha@example.com', '9876543211', 'secret123')
        self._login('asha@example.com', 'secret123')

        bad_file = SimpleUploadedFile('malware.exe', b'not an image', content_type='application/octet-stream')
        resp = self.client.post(reverse('prescription_upload'), {'prescription_image': bad_file}, follow=True)
        self.assertContains(resp, 'Unsupported file type')

        invalid_image = SimpleUploadedFile('not_an_image.png', b'not an image', content_type='image/png')
        resp = self.client.post(reverse('prescription_upload'), {'prescription_image': invalid_image}, follow=True)
        self.assertContains(resp, 'not a valid, readable image')

        img_bytes = io.BytesIO()
        Image.new('RGB', (200, 100), color='white').save(img_bytes, format='PNG')
        img_bytes.seek(0)
        image_data = img_bytes.read()
        good_file = SimpleUploadedFile('rx_sample.png', image_data, content_type='image/png')
        resp = self.client.post(reverse('prescription_upload'), {'prescription_image': good_file}, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'OCR Extraction Result')

        prescription = Prescription.objects.latest('upload_date')
        image_response = self.client.get(reverse('prescription_image', args=[prescription.id]))
        self.assertEqual(image_response.status_code, 200)
        self.assertEqual(b''.join(image_response.streaming_content), image_data)

        self.client.post(reverse('prescription_delete', args=[prescription.id]), follow=True)
        self.assertFalse(Prescription.objects.filter(id=prescription.id).exists())

        sample_text = (
            "Dr. Menon Clinic\n"
            "Tab. Metformin 500mg 1-0-1 after food for 30 days\n"
            "Cap. Atorvastatin 10mg OD before food\n"
        )
        candidates = parse_prescription_text(sample_text)
        self.assertEqual(len(candidates), 2)
        self.assertEqual(candidates[0]['medicine_name'], 'Metformin')
        self.assertEqual(candidates[0]['dosage'], '500mg')
        self.assertTrue(candidates[0]['morning'])
        self.assertFalse(candidates[0]['afternoon'])
        self.assertTrue(candidates[0]['night'])
        self.assertEqual(candidates[1]['food_instruction'], 'before_food')

    @override_settings(MAX_PRESCRIPTION_UPLOAD_SIZE=10)
    def test_prescription_upload_rejects_files_over_limit(self):
        self._register('Upload User', 'upload@example.com', '9876543220', 'secret123')
        self._login('upload@example.com', 'secret123')
        img_bytes = io.BytesIO()
        Image.new('RGB', (100, 100), color='white').save(img_bytes, format='PNG')
        uploaded = SimpleUploadedFile('large.png', img_bytes.getvalue(), content_type='image/png')

        response = self.client.post(reverse('prescription_upload'), {'prescription_image': uploaded}, follow=True)

        self.assertContains(response, 'must be 10 MB or smaller')
        self.assertFalse(Prescription.objects.exists())

    @override_settings(STORAGES={
        'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
        'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
    })
    def test_ocr_exception_marks_upload_failed_and_shows_manual_fallback(self):
        self._register('OCR User', 'ocr@example.com', '9876543221', 'secret123')
        self._login('ocr@example.com', 'secret123')
        img_bytes = io.BytesIO()
        Image.new('RGB', (200, 100), color='white').save(img_bytes, format='PNG')
        uploaded = SimpleUploadedFile('rx_failure.png', img_bytes.getvalue(), content_type='image/png')

        with self.assertLogs('core.views', level='ERROR') as logged:
            with patch('core.ocr_service.extract_text_from_image', side_effect=RuntimeError('test pipeline failure')):
                response = self.client.post(
                    reverse('prescription_upload'),
                    {'prescription_image': uploaded},
                    follow=True,
                )

        prescription = Prescription.objects.get()
        self.assertEqual(prescription.processing_status, 'failed')
        self.assertIn('Prescription OCR pipeline failed', logged.output[0])
        self.assertContains(response, 'We could not process this prescription image')
        self.assertNotContains(response, 'test pipeline failure')

    @override_settings(
        OCR_ENGINE='tesseract',
        STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.InMemoryStorage'},
            'staticfiles': {'BACKEND': 'whitenoise.storage.CompressedManifestStaticFilesStorage'},
        },
    )
    def test_upload_ocr_extracts_and_displays_medicine(self):
        if not check_tesseract_status(settings.TESSERACT_CMD)['available']:
            self.skipTest('Tesseract is not installed.')

        self._register('OCR Integration User', 'ocr-integration@example.com', '9876543222', 'secret123')
        self._login('ocr-integration@example.com', 'secret123')
        image = Image.new('RGB', (1800, 600), color='white')
        ImageDraw.Draw(image).text(
            (70, 70),
            'Tab. Metformin 500 mg 1-0-1 after food',
            font=ImageFont.load_default(size=90),
            fill='black',
        )
        image_bytes = io.BytesIO()
        image.save(image_bytes, format='PNG')
        uploaded = SimpleUploadedFile('metformin.png', image_bytes.getvalue(), content_type='image/png')

        with patch('core.ocr_service.run_handwriting_ocr') as rapidocr:
            response = self.client.post(
                reverse('prescription_upload'),
                {'prescription_image': uploaded},
                follow=True,
            )
        rapidocr.assert_not_called()

        prescription = Prescription.objects.get()
        self.assertEqual(prescription.processing_status, 'processed')
        self.assertIn('Metformin', prescription.extracted_text)
        self.assertContains(response, 'Metformin')

    def test_medicine_crud_and_dose_confirmation(self):
        self._register('Gopal Nair', 'gopal@example.com', '9876543212', 'secret123')
        self._login('gopal@example.com', 'secret123')

        resp = self.client.post(reverse('medicines_add'), {
            'medicine_name': 'Amlodipine',
            'dosage': '5mg',
            'frequency': 'Once daily',
            'food_instruction': 'after_food',
            'start_date': date.today().isoformat(),
            'morning_time': '08:00',
        }, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Amlodipine')

        user = User.objects.get(email='gopal@example.com')
        ensure_daily_dose_records(user.id, date.today())
        dose = DoseRecord.objects.get(user=user)
        self.assertEqual(dose.status, 'pending')

        resp = self.client.post(reverse('confirm_dose', args=[dose.id]), {'action': 'taken'}, follow=True)
        self.assertContains(resp, 'TAKEN')

        resp = self.client.post(reverse('confirm_dose', args=[dose.id]), {'action': 'not_taken'}, follow=True)
        self.assertContains(resp, 'already been confirmed')

        dose.refresh_from_db()
        self.assertEqual(dose.status, 'taken')
        self.assertIsNotNone(dose.response_time)

    def test_caregiver_linking_and_language_switch(self):
        self._register('Elder User', 'elder@example.com', '9876543213', 'secret123', role='elderly')
        self._login('elder@example.com', 'secret123')
        self.client.post(reverse('caregivers_generate_code'), follow=True)
        link = CaregiverLink.objects.first()
        self.assertIsNotNone(link)
        code = link.invitation_code
        self.client.post(reverse('logout'), follow=True)

        self._register('Care Giver', 'cg@example.com', '9876543214', 'secret123', role='caregiver')
        self._login('cg@example.com', 'secret123')
        resp = self.client.post(reverse('caregivers_request_link'), {'invitation_code': code}, follow=True)
        self.assertContains(resp, 'Link request sent')
        self.client.post(reverse('logout'), follow=True)

        self._login('elder@example.com', 'secret123')
        resp = self.client.post(reverse('caregivers_approve', args=[link.id]), follow=True)
        self.assertContains(resp, 'Caregiver access approved')
        link.refresh_from_db()
        self.assertEqual(link.status, 'approved')

        resp = self.client.get(reverse('set_language', args=['ml']), follow=True)
        self.assertEqual(resp.status_code, 200)
        elder = User.objects.get(email='elder@example.com')
        self.assertEqual(elder.language, 'ml')

    def test_public_website_pages(self):
        for route_name in ('landing', 'about', 'features', 'pricing', 'how_it_works', 'faq', 'contact', 'privacy_policy', 'terms'):
            resp = self.client.get(reverse(route_name))
            self.assertEqual(resp.status_code, 200, f'{route_name} failed')

    def test_tenant_isolation_appointments_reports_subscriptions_support_export(self):
        # User A creates patient & appointment
        self._register('Alice', 'alice@example.com', '9876543215', 'secret123')
        self._login('alice@example.com', 'secret123')
        self.client.post(reverse('patients_add'), {'full_name': 'Alice Elder'}, follow=True)
        from core.models import PatientProfile, PaymentRecord, Subscription
        patient_a = PatientProfile.objects.get(full_name='Alice Elder')

        # Schedule appointment
        resp = self.client.post(reverse('appointments_add'), {
            'doctor_name': 'Meera',
            'specialty': 'Geriatrics',
            'appointment_datetime': '2026-12-20T10:30',
            'patient_id': patient_a.id,
        }, follow=True)
        self.assertContains(resp, 'Dr. Meera')

        # Reports & CSV export
        self.assertEqual(self.client.get(reverse('reports_index')).status_code, 200)
        csv_resp = self.client.get(reverse('reports_export_csv'))
        self.assertEqual(csv_resp.status_code, 200)
        self.assertIn('text/csv', csv_resp['Content-Type'])

        # Support ticket
        resp = self.client.post(reverse('support_create'), {
            'subject': 'Need help',
            'priority': 'high',
            'message': 'Testing support ticket',
        }, follow=True)
        self.assertContains(resp, 'Support ticket created')

        # Data export
        exp_resp = self.client.get(reverse('export_account_data'))
        self.assertEqual(exp_resp.status_code, 200)
        self.assertIn(b'alice@example.com', exp_resp.content)

        # Free & Paid subscription order creation
        resp = self.client.post(reverse('subscriptions_select', args=['family-premium']), {'billing_cycle': 'monthly'}, follow=True)
        self.assertContains(resp, 'server-verified payment gateway webhook')
        sub = Subscription.objects.filter(plan__slug='family-premium').first()
        self.assertEqual(sub.status, 'pending_payment')
        self.assertTrue(PaymentRecord.objects.filter(subscription=sub, status='pending').exists())
        self.client.post(reverse('logout'), follow=True)

        # User B cannot access User A's patient profile (tenant isolation)
        self._register('Bob', 'bob@example.com', '9876543216', 'secret123')
        self._login('bob@example.com', 'secret123')
        resp = self.client.get(reverse('patients_detail', args=[patient_a.id]))
        self.assertEqual(resp.status_code, 404)

    def test_medicine_matcher_and_malayalam_default(self):
        from core.medicine_matcher import match_medicine_candidates
        # Close match -> READY FOR REVIEW
        res_good = match_medicine_candidates('Betaloc', '100mg')
        self.assertEqual(res_good['verification_status'], 'READY FOR REVIEW')
        self.assertEqual(res_good['suggestions'][0]['matched_name'], 'Betaloc')
        self.assertIn('blood pressure', res_good['suggestions'][0]['description'].lower())

        # Unknown/ambiguous -> NEEDS MANUAL REVIEW
        res_unknown = match_medicine_candidates('XyzUnknownDrug', '10mg')
        self.assertEqual(res_unknown['verification_status'], 'NEEDS MANUAL REVIEW')

        # Default anonymous language is Malayalam ('ml')
        resp = self.client.get(reverse('landing'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'മെഡികെയർ എൽഡർ')

    def test_emergency_sos_alert(self):
        self._register('SOS Elder', 'sos@example.com', '9876543219', 'secret123', role='elderly')
        self._login('sos@example.com', 'secret123')
        resp = self.client.get(reverse('sos_view'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Emergency SOS')
        resp = self.client.post(reverse('sos_trigger'), follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'SOS')


class MedicineArchiveAndDoseActionTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='phase3-a@example.com',
            name='Phase 3 User',
            phone='9876543022',
            password='secret123',
        )
        self.client.force_login(self.user)
        self.today = india_today()
        self.now = india_now().replace(second=0, microsecond=0)
        self.medicine = Medicine.objects.create(
            user=self.user,
            medicine_name='Test medicine',
            dosage='1 tablet',
            frequency='Daily',
            start_date=self.today,
        )
        self.schedule = MedicineSchedule.objects.create(
            medicine=self.medicine,
            period_label='morning',
            scheduled_time='08:00',
        )
        ensure_daily_dose_records(self.user.id, self.today)
        self.dose = DoseRecord.objects.get(user=self.user, scheduled_date=self.today)

    def _post_medicine_check(self, recognized_text):
        medicine = Medicine.objects.create(
            user=self.user, medicine_name='Betaloc', dosage='100 mg',
            frequency='Daily', start_date=self.today,
        )
        MedicineSchedule.objects.create(medicine=medicine, period_label='morning', scheduled_time='08:00')
        image_bytes = io.BytesIO()
        Image.new('RGB', (40, 30), color='white').save(image_bytes, format='PNG')
        photo = SimpleUploadedFile('strip.png', image_bytes.getvalue(), content_type='image/png')
        with patch('core.ocr_service.extract_text_from_image', return_value={
            'success': bool(recognized_text), 'text': recognized_text,
            'tesseract_text': recognized_text,
        }):
            return self.client.post(reverse('check_medicine'), {'medicine_photo': photo})

    def test_medicine_check_exact_name_and_strength_matches_active_medicine(self):
        response = self._post_medicine_check('Betaloc 100 mg EXP 12/2030')
        self.assertContains(response, 'Match: Betaloc, 100 milligrams')
        self.assertIn("Scheduled at 8 o'clock", response.context['result'])
        self.assertContains(response, 'Please confirm with your pharmacist or doctor if unsure.')

    def test_medicine_check_different_strength_is_possible_match(self):
        response = self._post_medicine_check('Betaloc 50 mg')
        self.assertContains(response, 'Possible match: Betaloc')
        self.assertContains(response, 'Please check the strength.')

    def test_medicine_check_not_in_list(self):
        response = self._post_medicine_check('Aspirin 100 mg')
        self.assertContains(response, 'Not in your list.')

    def test_medicine_check_unreadable_image(self):
        response = self._post_medicine_check('')
        self.assertContains(response, 'I could not read it clearly.')

    def test_medicine_check_warns_for_expired_printed_expiry(self):
        response = self._post_medicine_check('Betaloc 100 mg EXP 01/2020')
        self.assertContains(response, 'Warning: the printed expiry date 01/2020 has passed.')

    def test_display_status_boundaries_and_india_midnight(self):
        from core.views import display_dose_status
        from datetime import datetime

        self.dose.scheduled_date = date(2026, 12, 15)
        self.dose.scheduled_time = '08:00'
        self.dose.status = 'pending'
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 7, 29)), 'upcoming')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 7, 30)), 'due_now')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 8, 30)), 'due_now')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 8, 31)), 'overdue')

        # Asia/Kolkata midnight: a 00:10 dose is upcoming before midnight,
        # due at midnight, and overdue after the following 00:40 boundary.
        self.dose.scheduled_date = date(2026, 12, 15)
        self.dose.scheduled_time = '00:10'
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 14, 23, 39)), 'upcoming')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 14, 23, 40)), 'due_now')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 0, 40)), 'due_now')
        self.assertEqual(display_dose_status(self.dose, datetime(2026, 12, 15, 0, 41)), 'overdue')

    @override_settings(CSRF_COOKIE_HTTPONLY=True)
    def test_dose_actions_accept_csrf_token_from_loaded_page(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        for language in ('en', 'ml'):
            self.user.language = language
            self.user.save(update_fields=['language'])
            for page_name in ('dashboard', 'reminders_index'):
                page = client.get(reverse(page_name))
                self.assertEqual(page.status_code, 200)
                token_match = re.search(
                    rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content
                )
                self.assertIsNotNone(token_match, page_name)
                form_token_data = {
                    'csrfmiddlewaretoken': token_match.group(1).decode()
                }

                for action in ('taken', 'not_taken'):
                    with self.subTest(language=language, page=page_name, action=action):
                        response = client.post(
                            reverse('confirm_dose', args=[self.dose.id]),
                            {**form_token_data, 'action': action},
                        )
                        self.assertEqual(response.status_code, 302)
                        self.dose.refresh_from_db()
                        self.assertEqual(self.dose.status, action)
                        self.dose.status = 'pending'
                        self.dose.response_time = None
                        self.dose.save(update_fields=['status', 'response_time'])

                with self.subTest(language=language, page=page_name, action='snooze'):
                    response = client.post(
                        reverse('snooze_dose', args=[self.dose.id]), form_token_data
                    )
                    self.assertEqual(response.status_code, 302)
                    self.dose.refresh_from_db()
                    self.assertEqual(self.dose.status, 'pending')
                    self.assertIsNotNone(self.dose.snoozed_until)
                    self.dose.snoozed_until = None
                    self.dose.save(update_fields=['snoozed_until'])

            # The popup reads this page token, so it still works if JS cannot
            # read the CSRF cookie (for example when CSRF_COOKIE_HTTPONLY=True).
            page = client.get(reverse('dashboard'))
            popup_token_match = re.search(
                rb'<meta name="csrf-token" content="([^"]+)"', page.content
            )
            self.assertIsNotNone(popup_token_match)
            popup_token_data = {
                'csrfmiddlewaretoken': popup_token_match.group(1).decode()
            }
            for action in ('taken', 'not_taken'):
                with self.subTest(language=language, page='popup', action=action):
                    response = client.post(
                        reverse('confirm_dose', args=[self.dose.id]),
                        {**popup_token_data, 'action': action},
                    )
                    self.assertEqual(response.status_code, 302)
                    self.dose.refresh_from_db()
                    self.assertEqual(self.dose.status, action)
                    self.dose.status = 'pending'
                    self.dose.response_time = None
                    self.dose.save(update_fields=['status', 'response_time'])
            with self.subTest(language=language, page='popup', action='snooze'):
                response = client.post(
                    reverse('snooze_dose', args=[self.dose.id]), popup_token_data
                )
                self.assertEqual(response.status_code, 302)
                self.dose.refresh_from_db()
                self.assertIsNotNone(self.dose.snoozed_until)
                self.dose.snoozed_until = None
                self.dose.save(update_fields=['snoozed_until'])

        popup_script = (settings.BASE_DIR / 'static' / 'js' / 'reminders.js').read_text(
            encoding='utf-8'
        )
        self.assertEqual(popup_script.count('name="csrfmiddlewaretoken"'), 3)
        self.assertEqual(popup_script.count('name="csrf_token"'), 0)
        self.assertEqual(popup_script.count('action="/reminders/confirm/${dose.id}/"'), 2)
        self.assertEqual(popup_script.count('action="/reminders/snooze/${dose.id}/"'), 1)
        self.assertIn('document.querySelector(\'meta[name="csrf-token"]\')', popup_script)
        self.assertIn('submittedDoseForms', popup_script)
        self.assertNotIn('form.submit(', popup_script)
        self.assertNotIn('requestSubmit(', popup_script)

    def test_archive_and_restore_preserve_medicine_and_dose_history(self):
        confirm_dose_action(self.user.id, self.dose.id, 'taken')

        response = self.client.post(
            reverse('medicines_delete', args=[self.medicine.id]),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Archived medicines')
        self.medicine.refresh_from_db()
        self.dose.refresh_from_db()
        self.assertTrue(self.medicine.is_archived)
        self.assertEqual(self.dose.status, 'taken')
        self.assertTrue(Medicine.objects.filter(pk=self.medicine.pk).exists())
        self.assertEqual(DoseRecord.objects.filter(pk=self.dose.pk).count(), 1)

        self.client.post(reverse('medicines_restore', args=[self.medicine.id]))
        self.medicine.refresh_from_db()
        self.assertFalse(self.medicine.is_archived)
        ensure_daily_dose_records(self.user.id, self.today)
        self.assertEqual(
            DoseRecord.objects.filter(
                user=self.user,
                medicine=self.medicine,
                scheduled_date=self.today,
            ).count(),
            1,
        )

    def test_taken_deducts_oldest_unexpired_stock_once_and_undo_restores_once(self):
        self.medicine.units_per_dose = Decimal('2')
        self.medicine.save(update_fields=['units_per_dose'])
        expired = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('10'), current_quantity=Decimal('10'), unit='tablets',
            purchase_date=self.today - timedelta(days=30), expiry_date=self.today - timedelta(days=1),
        )
        earliest = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('1'), current_quantity=Decimal('1'), unit='tablets',
            purchase_date=self.today, expiry_date=self.today + timedelta(days=10),
        )
        later = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('5'), current_quantity=Decimal('5'), unit='tablets',
            purchase_date=self.today, expiry_date=self.today + timedelta(days=30),
        )

        dose, changed = confirm_dose_action(self.user.id, self.dose.id, 'taken')
        self.assertTrue(changed)
        self.assertIsNone(dose.stock_warning)
        earliest.refresh_from_db()
        later.refresh_from_db()
        expired.refresh_from_db()
        self.assertEqual(earliest.current_quantity, Decimal('0'))
        self.assertEqual(later.current_quantity, Decimal('4'))
        self.assertEqual(expired.current_quantity, Decimal('10'))
        self.assertEqual(InventoryTransaction.objects.filter(batch__medicine=self.medicine, transaction_type='usage').count(), 2)

        confirm_dose_action(self.user.id, self.dose.id, 'taken')
        earliest.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual(earliest.current_quantity, Decimal('0'))
        self.assertEqual(later.current_quantity, Decimal('4'))

        from core.dose_actions import undo_taken_dose
        undone, changed = undo_taken_dose(self.user.id, self.dose.id)
        self.assertTrue(changed)
        self.assertEqual(undone.status, 'pending')
        earliest.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual(earliest.current_quantity, Decimal('1'))
        self.assertEqual(later.current_quantity, Decimal('5'))
        undo_taken_dose(self.user.id, self.dose.id)
        earliest.refresh_from_db()
        later.refresh_from_db()
        self.assertEqual(earliest.current_quantity, Decimal('1'))
        self.assertEqual(later.current_quantity, Decimal('5'))

    def test_skipped_and_snoozed_doses_never_change_stock(self):
        self.medicine.units_per_dose = Decimal('1')
        self.medicine.save(update_fields=['units_per_dose'])
        batch = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('5'), current_quantity=Decimal('5'), unit='tablets',
            purchase_date=self.today,
        )
        confirm_dose_action(self.user.id, self.dose.id, 'not_taken')
        self.dose.status = 'pending'
        self.dose.save(update_fields=['status'])
        from core.dose_actions import snooze_dose
        snooze_dose(self.user.id, self.dose.id)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('5'))
        self.assertFalse(InventoryTransaction.objects.filter(batch=batch, transaction_type='usage').exists())

    def test_taken_without_units_per_dose_records_dose_and_shows_stock_warning(self):
        batch = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('5'), current_quantity=Decimal('5'), unit='tablets',
            purchase_date=self.today,
        )
        response = self.client.post(
            reverse('confirm_dose', args=[self.dose.id]), {'action': 'taken'}, follow=True,
        )
        self.dose.refresh_from_db()
        batch.refresh_from_db()
        self.assertEqual(self.dose.status, 'taken')
        self.assertEqual(batch.current_quantity, Decimal('5'))
        self.assertContains(response, 'units per dose are not set')

    def test_taken_with_missing_or_insufficient_stock_warns_without_negative_stock(self):
        self.medicine.units_per_dose = Decimal('2')
        self.medicine.save(update_fields=['units_per_dose'])
        response = self.client.post(
            reverse('confirm_dose', args=[self.dose.id]), {'action': 'taken'}, follow=True,
        )
        self.assertContains(response, 'no usable stock is linked')
        self.dose.status = 'pending'
        self.dose.response_time = None
        self.dose.save(update_fields=['status', 'response_time'])

        batch = InventoryBatch.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            quantity_purchased=Decimal('1'), current_quantity=Decimal('1'), unit='tablets',
            purchase_date=self.today,
        )
        response = self.client.post(
            reverse('confirm_dose', args=[self.dose.id]), {'action': 'taken'}, follow=True,
        )
        batch.refresh_from_db()
        self.dose.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('1'))
        self.assertEqual(self.dose.status, 'taken')
        self.assertContains(response, 'not enough usable stock')


    def test_permanent_delete_reports_counts_and_keeps_stock_history_unlinked(self):
        batch = InventoryBatch.objects.create(
            user=self.user,
            medicine=self.medicine,
            medicine_name=self.medicine.medicine_name,
            current_quantity=Decimal('12'),
            quantity_purchased=Decimal('12'),
            unit='tablets',
            purchase_date=self.today,
            low_stock_threshold=Decimal('5'),
        )
        transaction_record = InventoryTransaction.objects.create(
            batch=batch, transaction_type='purchase', quantity=Decimal('12'),
            quantity_before=Decimal('0'), quantity_after=Decimal('12'), reason='Initial stock',
        )
        reminder = MedicineReminder.objects.create(
            user=self.user, medicine=self.medicine, medicine_name=self.medicine.medicine_name,
            dosage=self.medicine.dosage, reminder_time='08:00', start_date=self.today,
        )
        sms_log = ReminderNotificationLog.objects.create(
            user=self.user, reminder=reminder, medicine_name=self.medicine.medicine_name,
            dosage=self.medicine.dosage, occurrence_at=india_now_naive(), channel='sms',
        )

        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        confirm_url = reverse('medicine_delete_permanently', args=[self.medicine.id])
        page = client.get(confirm_url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, '1 dose records')
        self.assertContains(page, '1 SMS reminders')
        csrf_match = re.search(rb'name="csrfmiddlewaretoken" value="([^"]+)"', page.content)
        self.assertIsNotNone(csrf_match)

        response = client.post(confirm_url, {
            'confirm_delete': 'yes',
            'csrfmiddlewaretoken': csrf_match.group(1).decode(),
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Medicine.objects.filter(pk=self.medicine.pk).exists())
        self.assertFalse(DoseRecord.objects.filter(pk=self.dose.pk).exists())
        self.assertFalse(MedicineSchedule.objects.filter(pk=self.schedule.pk).exists())
        self.assertFalse(MedicineReminder.objects.filter(pk=reminder.pk).exists())
        batch.refresh_from_db()
        transaction_record.refresh_from_db()
        sms_log.refresh_from_db()
        self.assertIsNone(batch.medicine_id)
        self.assertEqual(transaction_record.batch_id, batch.id)
        self.assertIsNone(sms_log.reminder_id)

    def test_permanent_delete_confirmation_is_owner_only(self):
        other = User.objects.create_user(
            email='medicine-delete-other@example.com', name='Other User',
            phone='9876543023', password='secret123',
        )
        self.client.force_login(other)
        url = reverse('medicine_delete_permanently', args=[self.medicine.id])
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {'confirm_delete': 'yes'}).status_code, 404)
        self.assertTrue(Medicine.objects.filter(pk=self.medicine.pk).exists())

    def test_archived_medicine_is_not_processed_or_created_again(self):
        self.medicine.is_archived = True
        self.medicine.save(update_fields=['is_archived'])
        later = self.now.replace(hour=23, minute=0)

        with patch('core.scheduler.india_now_naive', return_value=later):
            process_missed_doses()
            ensure_daily_dose_records(self.user.id, self.today)

        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'pending')
        self.assertEqual(
            DoseRecord.objects.filter(
                user=self.user,
                medicine=self.medicine,
                scheduled_date=self.today,
            ).count(),
            1,
        )
        self.assertIsNone(self.dose.reminder_sent_at)

    def test_edit_preserves_schedule_identity_and_taken_dose_for_today(self):
        schedule_id = self.schedule.id
        confirm_dose_action(self.user.id, self.dose.id, 'taken')

        response = self.client.post(
            reverse('medicines_edit', args=[self.medicine.id]),
            {
                'medicine_name': 'Test medicine updated',
                'dosage': '1 tablet',
                'frequency': 'Daily',
                'food_instruction': 'after_food',
                'start_date': self.today.isoformat(),
                'end_date': '',
                'additional_instructions': '',
                'morning_time': '09:15',
                'afternoon_time': '',
                'night_time': '',
            },
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            MedicineSchedule.objects.get(medicine=self.medicine, period_label='morning').id,
            schedule_id,
        )
        ensure_daily_dose_records(self.user.id, self.today)
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'taken')
        self.assertEqual(
            DoseRecord.objects.filter(
                user=self.user,
                medicine=self.medicine,
                scheduled_date=self.today,
            ).count(),
            1,
        )

    def test_edit_moving_taken_slot_to_another_period_does_not_create_second_dose(self):
        schedule_id = self.schedule.id
        confirm_dose_action(self.user.id, self.dose.id, 'taken')

        self.client.post(
            reverse('medicines_edit', args=[self.medicine.id]),
            {
                'medicine_name': self.medicine.medicine_name,
                'dosage': self.medicine.dosage,
                'frequency': self.medicine.frequency,
                'food_instruction': self.medicine.food_instruction,
                'start_date': self.today.isoformat(),
                'end_date': '',
                'additional_instructions': '',
                'morning_time': '',
                'afternoon_time': '13:00',
                'night_time': '',
            },
        )
        ensure_daily_dose_records(self.user.id, self.today)

        self.assertEqual(
            MedicineSchedule.objects.get(medicine=self.medicine).id,
            schedule_id,
        )
        self.assertEqual(
            MedicineSchedule.objects.get(medicine=self.medicine).period_label,
            'afternoon',
        )
        self.assertEqual(
            DoseRecord.objects.filter(
                user=self.user,
                medicine=self.medicine,
                scheduled_date=self.today,
            ).count(),
            1,
        )
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'taken')

    def test_undo_taken_only_restores_status_and_is_idempotent(self):
        caregiver = User.objects.create_user(
            email='phase3-caregiver@example.com',
            name='Caregiver',
            phone='9876543025',
            password='secret123',
            role='caregiver',
        )
        CaregiverLink.objects.create(
            elderly_user=self.user,
            caregiver_user=caregiver,
            invitation_code='PHASE3UNDO',
            status='approved',
        )
        preferences = UserSettings.objects.get(user=self.user)
        preferences.notify_caregiver_on_taken = True
        preferences.save(update_fields=['notify_caregiver_on_taken'])

        confirm_dose_action(self.user.id, self.dose.id, 'taken')
        notification_filter = {
            'recipient': caregiver,
            'dose_record': self.dose,
            'notification_type': 'dose_taken',
        }
        self.assertEqual(Notification.objects.filter(**notification_filter).count(), 1)

        first = self.client.post(reverse('undo_dose', args=[self.dose.id]))
        second = self.client.post(reverse('undo_dose', args=[self.dose.id]))

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'pending')
        self.assertIsNone(self.dose.response_time)
        self.assertEqual(InventoryTransaction.objects.count(), 0)

        self.client.post(
            reverse('confirm_dose', args=[self.dose.id]),
            {'action': 'taken'},
        )
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'taken')
        self.assertEqual(Notification.objects.filter(**notification_filter).count(), 1)

    def test_skipped_dose_is_terminal_and_uses_skipped_label(self):
        response = self.client.post(
            reverse('confirm_dose', args=[self.dose.id]),
            {'action': 'not_taken'},
        )

        self.assertEqual(response.status_code, 302)
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'not_taken')
        self.assertEqual(self.dose.get_status_display(), 'Skipped')
        self.client.post(
            reverse('confirm_dose', args=[self.dose.id]),
            {'action': 'taken'},
        )
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'not_taken')

    def test_snooze_keeps_dose_pending_and_archived_medicine_cannot_be_snoozed(self):
        response = self.client.post(reverse('snooze_dose', args=[self.dose.id]))
        self.assertEqual(response.status_code, 302)
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'pending')
        self.assertIsNotNone(self.dose.snoozed_until)

        self.medicine.is_archived = True
        self.medicine.save(update_fields=['is_archived'])
        self.dose.snoozed_until = None
        self.dose.save(update_fields=['snoozed_until'])
        self.client.post(reverse('snooze_dose', args=[self.dose.id]))
        self.dose.refresh_from_db()
        self.assertIsNone(self.dose.snoozed_until)

    def test_snoozed_dose_reappears_in_app_after_ten_minutes_without_sms(self):
        self.dose.snoozed_until = self.now.replace(tzinfo=None) + timedelta(minutes=10)
        self.dose.save(update_fields=['snoozed_until'])

        with patch('core.views.india_now_naive', return_value=self.now.replace(tzinfo=None)):
            before_expiry = self.client.get(reverse('reminders_due_api')).json()
        with patch(
            'core.views.india_now_naive',
            return_value=self.now.replace(tzinfo=None) + timedelta(minutes=11),
        ):
            after_expiry = self.client.get(reverse('reminders_due_api')).json()

        self.assertEqual(before_expiry['due'], [])
        self.assertEqual([dose['id'] for dose in after_expiry['due']], [self.dose.id])
        self.assertContains(self.client.get(reverse('reminders_index')), 'no follow-up SMS is sent')

    def test_missed_dose_command_honors_snooze_and_marks_once_after_expiry(self):
        self.dose.snoozed_until = self.now.replace(tzinfo=None) + timedelta(minutes=5)
        self.dose.save(update_fields=['snoozed_until'])

        with patch('core.scheduler.india_now_naive', return_value=self.now.replace(tzinfo=None)):
            process_missed_doses()
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'pending')

        after_snooze = self.now.replace(tzinfo=None) + timedelta(minutes=6)
        with patch('core.scheduler.india_now_naive', return_value=after_snooze):
            process_missed_doses()
            process_missed_doses()
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'unacknowledged')

    @override_settings(TWILIO_TEST_MODE=False)
    def test_snooze_does_not_send_an_extra_sms_after_expiry(self):
        NotificationPreferences.objects.create(
            user=self.user,
            phone_number='+919876543210',
            phone_verified_at=self.now.replace(tzinfo=None),
            sms_enabled=True,
            sms_consent_at=self.now.replace(tzinfo=None),
        )
        MedicineReminder.objects.create(
            user=self.user,
            medicine=self.medicine,
            medicine_name=self.medicine.medicine_name,
            dosage=self.medicine.dosage,
            reminder_time=self.now.time(),
            start_date=self.today,
            frequency='daily',
            weekdays=[],
            instructions='after_food',
            notification_type='sms',
        )
        sent = TwilioMessageResult(sid='SM' + 'y' * 32, status='queued')

        with patch('core.reminder_services.send_message', return_value=sent) as send_mock:
            first = process_due_reminders(now=self.now)
            self.dose.snoozed_until = self.now.replace(tzinfo=None) + timedelta(minutes=10)
            self.dose.save(update_fields=['snoozed_until'])
            after_snooze = process_due_reminders(now=self.now + timedelta(minutes=11))

        self.assertEqual(first['sent'], 1)
        self.assertEqual(after_snooze['due'], 0)
        self.assertEqual(send_mock.call_count, 1)

    def test_another_user_cannot_archive_or_restore_medicine(self):
        other_user = User.objects.create_user(
            email='phase3-a-other@example.com',
            name='Other User',
            phone='9876543023',
            password='secret123',
        )
        self.client.force_login(other_user)

        self.assertEqual(
            self.client.post(reverse('medicines_delete', args=[self.medicine.id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('medicines_restore', args=[self.medicine.id])).status_code,
            404,
        )

        self.medicine.refresh_from_db()
        self.assertFalse(self.medicine.is_archived)

    def test_another_user_cannot_confirm_or_undo_a_dose(self):
        other_user = User.objects.create_user(
            email='phase3-dose-other@example.com',
            name='Other Dose User',
            phone='9876543026',
            password='secret123',
        )
        self.client.force_login(other_user)

        self.assertEqual(
            self.client.post(
                reverse('confirm_dose', args=[self.dose.id]),
                {'action': 'taken'},
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('undo_dose', args=[self.dose.id])).status_code,
            404,
        )
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'pending')


@skipUnless(connection.vendor == 'postgresql', 'Requires PostgreSQL row-level locking.')
class PostgreSQLDoseActionConcurrencyTests(TransactionTestCase):
    reset_sequences = True

    def setUp(self):
        self.user = User.objects.create_user(
            email='phase3-concurrency@example.com',
            name='Concurrency User',
            phone='9876543024',
            password='secret123',
        )
        medicine = Medicine.objects.create(
            user=self.user,
            medicine_name='Concurrency medicine',
            dosage='1 tablet',
            frequency='Daily',
            start_date=india_today(),
        )
        MedicineSchedule.objects.create(
            medicine=medicine,
            period_label='morning',
            scheduled_time='08:00',
        )
        ensure_daily_dose_records(self.user.id, india_today())
        self.dose_id = DoseRecord.objects.get(user=self.user).id

    def test_concurrent_taken_posts_transition_and_notify_once(self):
        barrier = Barrier(2)

        def mark_taken():
            close_old_connections()
            try:
                barrier.wait(timeout=10)
                _, changed = confirm_dose_action(
                    self.user.id,
                    self.dose_id,
                    'taken',
                )
                return changed
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(lambda _: mark_taken(), range(2)))

        self.assertEqual(sum(results), 1)
        self.assertEqual(
            DoseRecord.objects.get(pk=self.dose_id).status,
            'taken',
        )


class MedicineReminderAndDailyInventoryAlertTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='daily-alert@example.com', name='Alert User', phone='9876543210', password='secret123'
        )
        self.client.force_login(self.user)
        self.medicine = Medicine.objects.create(
            user=self.user, medicine_name='Betaloc', dosage='100 mg', frequency='Daily',
            start_date=india_today(), units_per_dose=Decimal('1'),
        )
        self.schedule = MedicineSchedule.objects.create(
            medicine=self.medicine, period_label='morning', scheduled_time='08:00'
        )

    def _batch(self, **kwargs):
        values = {
            'user': self.user, 'medicine': self.medicine, 'medicine_name': 'Betaloc',
            'quantity_purchased': Decimal('2'), 'current_quantity': Decimal('2'),
            'unit': 'tablets', 'low_stock_threshold': Decimal('5'),
            'purchase_date': india_today(),
        }
        values.update(kwargs)
        return InventoryBatch.objects.create(**values)

    def _consent(self, **overrides):
        values = {
            'phone_number': '+919876543210', 'phone_verified_at': india_now_naive(),
            'sms_enabled': True, 'sms_consent_at': india_now_naive(),
        }
        values.update(overrides)
        return NotificationPreferences.objects.create(user=self.user, **values)

    def test_medicine_edit_lists_and_manages_linked_reminder_without_deleting_history(self):
        reminder = MedicineReminder.objects.create(
            user=self.user, medicine=self.medicine, medicine_name='Betaloc', dosage='100 mg',
            reminder_time='08:00', start_date=india_today(),
        )
        history = ReminderNotificationLog.objects.create(
            user=self.user, reminder=reminder, medicine_name='Betaloc', dosage='100 mg',
            occurrence_at=india_now_naive(), channel='sms', status='sent',
        )
        response = self.client.get(reverse('medicines_edit', args=[self.medicine.id]))
        self.assertContains(response, 'Reminder times')
        self.assertContains(response, 'value="08:00"')
        detail = self.client.get(reverse('medicines_detail', args=[self.medicine.id]))
        self.assertContains(detail, '8:00 AM')
        self.client.post(reverse('medicines_edit', args=[self.medicine.id]), {
            'reminder_action': 'save', 'reminder_id': reminder.id, 'reminder_time': '09:15',
        })
        reminder.refresh_from_db()
        self.assertEqual(reminder.reminder_time.strftime('%H:%M'), '09:15')
        self.client.post(reverse('medicines_edit', args=[self.medicine.id]), {
            'reminder_action': 'pause', 'reminder_id': reminder.id,
        })
        reminder.refresh_from_db()
        self.assertTrue(reminder.is_paused)
        self.client.post(reverse('medicines_edit', args=[self.medicine.id]), {
            'reminder_action': 'remove', 'reminder_id': reminder.id,
        })
        reminder.refresh_from_db()
        self.assertTrue(reminder.is_deleted)
        self.assertTrue(ReminderNotificationLog.objects.filter(pk=history.pk).exists())

    def test_main_schedule_time_changes_update_linked_reminder_and_prevent_duplicates(self):
        reminder = MedicineReminder.objects.create(
            user=self.user, medicine=self.medicine, medicine_name='Betaloc', dosage='100 mg',
            reminder_time='08:00', start_date=india_today(),
        )
        self.client.post(reverse('medicines_edit', args=[self.medicine.id]), {
            'medicine_name': 'Betaloc', 'dosage': '100 mg', 'frequency': 'Daily',
            'food_instruction': 'after_food', 'start_date': india_today().isoformat(), 'end_date': '',
            'additional_instructions': '', 'morning_time': '08:30', 'afternoon_time': '', 'night_time': '',
        })
        reminder.refresh_from_db()
        self.assertEqual(reminder.reminder_time.strftime('%H:%M'), '08:30')
        self.assertEqual(MedicineReminder.objects.filter(medicine=self.medicine, is_deleted=False).count(), 1)

    @override_settings(TWILIO_TEST_MODE=True)
    def test_daily_low_stock_sms_is_test_logged_once_per_medicine_per_day(self):
        self._consent()
        self._batch()
        from core.inventory_alert_services import run_daily_inventory_checks
        today = india_today()
        first = run_daily_inventory_checks(today)
        second = run_daily_inventory_checks(today)
        self.assertEqual(first['simulated'], 1)
        self.assertEqual(second['duplicate'], 1)
        log = ReminderNotificationLog.objects.get(event_type='low_stock')
        self.assertEqual(log.status, 'simulated')
        self.assertEqual(log.medicine_name, 'Betaloc')
        self.assertFalse(log.twilio_message_sid)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_low_stock_sms_uses_exact_private_default_text_and_stores_sid(self):
        self._consent()
        self._batch()
        from core.twilio_service import TwilioMessageResult
        with patch('core.inventory_alert_services.send_message', return_value=TwilioMessageResult(
            sid='SM' + 'z' * 32, status='queued'
        )) as sender:
            from core.inventory_alert_services import run_daily_inventory_checks
            result = run_daily_inventory_checks(india_today())
        self.assertEqual(result['sent'], 1)
        self.assertEqual(sender.call_args.args[1], '+919876543210')
        self.assertEqual(sender.call_args.args[2], 'Medicine stock is low. Please refill soon.')
        log = ReminderNotificationLog.objects.get(event_type='low_stock')
        self.assertEqual(log.twilio_message_sid, 'SM' + 'z' * 32)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_low_stock_sms_includes_medicine_name_only_when_opted_in(self):
        self._consent(include_medicine_name_in_sms=True)
        self._batch()
        from core.twilio_service import TwilioMessageResult
        with patch('core.inventory_alert_services.send_message', return_value=TwilioMessageResult(
            sid='SM' + 'y' * 32, status='queued'
        )) as sender:
            from core.inventory_alert_services import run_daily_inventory_checks
            run_daily_inventory_checks(india_today())
        self.assertIn('Betaloc', sender.call_args.args[2])

    @override_settings(TWILIO_TEST_MODE=True)
    def test_daily_command_records_expiry_alert_once(self):
        self._consent()
        self._batch(current_quantity=Decimal('20'), low_stock_threshold=Decimal('1'),
                    expiry_date=india_today() + timedelta(days=10))
        from core.inventory_alert_services import run_daily_inventory_checks
        first = run_daily_inventory_checks(india_today())
        second = run_daily_inventory_checks(india_today())
        self.assertEqual(first['expiry'], 1)
        self.assertEqual(first['simulated'], 1)
        self.assertEqual(second['duplicate'], 1)
        log = ReminderNotificationLog.objects.get(event_type='expiry')
        self.assertEqual(log.status, 'simulated')

    @override_settings(TWILIO_TEST_MODE=True)
    def test_daily_alert_requires_verified_number_and_consent_and_archived_medicine_is_paused(self):
        self._batch()
        reminder = MedicineReminder.objects.create(
            user=self.user, medicine=self.medicine, medicine_name='Betaloc', dosage='100 mg',
            reminder_time='08:00', start_date=india_today(),
        )
        from core.inventory_alert_services import run_daily_inventory_checks
        self.assertEqual(run_daily_inventory_checks(india_today())['skipped'], 1)
        self._consent()
        self.client.post(reverse('medicines_delete', args=[self.medicine.id]))
        self.medicine.refresh_from_db()
        reminder.refresh_from_db()
        # Archive pauses existing reminders and the sender excludes archived medicines.
        self.assertTrue(self.medicine.is_archived)
        self.assertTrue(reminder.is_paused)
        self.assertEqual(run_daily_inventory_checks(india_today())['simulated'], 0)

    def test_dashboard_shows_refill_soon_days_remaining(self):
        self._batch()
        response = self.client.get(reverse('dashboard'))
        self.assertContains(response, 'Refill soon')
        self.assertContains(response, 'Betaloc')
        self.assertContains(response, 'days left')


class MedicineInventoryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='inventory@example.com',
            name='Inventory User',
            phone='9876543000',
            password='secret123',
        )
        self.other_user = User.objects.create_user(
            email='other-inventory@example.com',
            name='Other Inventory User',
            phone='9876543001',
            password='secret123',
        )
        self.client.force_login(self.user)

    def _add_batch(
        self,
        name='Metformin',
        batch_number='M-001',
        quantity='100',
        threshold='10',
        expiry_date=None,
        prescription_id='',
    ):
        creation_key = uuid.uuid4()
        purchase_date = date.today()
        response = self.client.post(reverse('inventory_add'), {
            'medicine_name': name,
            'generic_name': 'Metformin hydrochloride',
            'batch_number': batch_number,
            'medicine_form': 'tablet',
            'unit': 'tablets',
            'initial_quantity': quantity,
            'purchase_date': purchase_date.isoformat(),
            'expiry_date': expiry_date.isoformat() if expiry_date else '',
            'low_stock_threshold': threshold,
            'notes': '',
            'creation_key': str(creation_key),
            'prescription_id': str(prescription_id),
        })
        self.assertEqual(response.status_code, 302)
        return InventoryBatch.objects.get(user=self.user, creation_key=creation_key)

    def _direct_batch(self, **kwargs):
        values = {
            'user': self.user,
            'medicine_name': 'Test medicine',
            'medicine_form': 'tablet',
            'quantity_purchased': Decimal('20'),
            'current_quantity': Decimal('20'),
            'unit': 'tablets',
            'purchase_date': date.today() - timedelta(days=60),
            'low_stock_threshold': Decimal('5'),
        }
        values.update(kwargs)
        return InventoryBatch.objects.create(**values)

    def test_create_edit_archive_and_retain_transaction_history(self):
        expiry = date.today() + timedelta(days=90)
        batch = self._add_batch(expiry_date=expiry)
        self.assertEqual(batch.current_quantity, Decimal('100'))
        self.assertEqual(batch.quantity_purchased, Decimal('100'))
        self.assertEqual(batch.transactions.get().transaction_type, 'purchase')

        response = self.client.post(reverse('inventory_edit', args=[batch.id]), {
            'medicine_name': 'Metformin XR',
            'generic_name': 'Metformin hydrochloride',
            'batch_number': batch.batch_number,
            'medicine_form': 'tablet',
            'unit': 'ml',
            'purchase_date': date.today().isoformat(),
            'expiry_date': expiry.isoformat(),
            'low_stock_threshold': '12',
            'notes': 'Keep dry',
        })
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.medicine_name, 'Metformin XR')
        self.assertEqual(batch.current_quantity, Decimal('100'))
        self.assertEqual(batch.unit, 'tablets')

        response = self.client.post(reverse('inventory_delete', args=[batch.id]))
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertTrue(batch.is_archived)
        self.assertEqual(batch.transactions.count(), 1)
        self.assertContains(self.client.get(reverse('inventory_index') + '?status=archived'), 'Metformin XR')

    def test_inventory_form_rejects_negative_quantities_and_invalid_dates(self):
        base_payload = {
            'medicine_name': 'Invalid medicine',
            'generic_name': '',
            'batch_number': 'BAD-001',
            'medicine_form': 'tablet',
            'unit': 'tablets',
            'initial_quantity': '10',
            'purchase_date': date.today().isoformat(),
            'expiry_date': (date.today() + timedelta(days=90)).isoformat(),
            'low_stock_threshold': '2',
            'notes': '',
            'prescription_id': '',
        }
        cases = [
            ({'initial_quantity': '-1'}, None),
            ({'low_stock_threshold': '-2'}, None),
            ({'expiry_date': ''}, None),
            (
                {'expiry_date': (date.today() - timedelta(days=1)).isoformat()},
                'Expiry date cannot be earlier than purchase date.',
            ),
        ]
        for overrides, expected_error in cases:
            response = self.client.post(reverse('inventory_add'), {
                **base_payload,
                **overrides,
                'creation_key': str(uuid.uuid4()),
            })
            self.assertEqual(response.status_code, 200)
            if expected_error:
                self.assertContains(response, expected_error)
        self.assertFalse(InventoryBatch.objects.filter(user=self.user).exists())

    def test_stock_usage_replay_and_negative_stock_protection(self):
        batch = self._add_batch(expiry_date=date.today() + timedelta(days=90))
        key = str(uuid.uuid4())
        payload = {
            'transaction_type': 'usage',
            'quantity': '10',
            'reason': 'Taken as directed',
            'idempotency_key': key,
        }
        response = self.client.post(reverse('inventory_detail', args=[batch.id]), payload)
        self.assertEqual(response.status_code, 302)
        response = self.client.post(reverse('inventory_detail', args=[batch.id]), payload)
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('90'))
        self.assertEqual(batch.transactions.count(), 2)

        response = self.client.post(
            reverse('inventory_detail', args=[batch.id]),
            {**payload, 'quantity': '9'},
        )
        self.assertEqual(response.status_code, 400)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('90'))

        for transaction_type, quantity in (
            ('purchase', '20'),
            ('adjustment_out', '5'),
            ('adjustment_in', '2'),
        ):
            response = self.client.post(reverse('inventory_detail', args=[batch.id]), {
                'transaction_type': transaction_type,
                'quantity': quantity,
                'reason': 'Stock count',
                'idempotency_key': str(uuid.uuid4()),
            })
            self.assertEqual(response.status_code, 302)
            batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('107'))
        self.assertEqual(batch.quantity_purchased, Decimal('120'))
        self.assertEqual(batch.transactions.count(), 5)

        response = self.client.post(reverse('inventory_detail', args=[batch.id]), {
            'transaction_type': 'usage',
            'quantity': '108',
            'reason': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 400)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('107'))

    def test_expired_batches_cannot_be_used_or_presented_as_available(self):
        batch = self._direct_batch(
            batch_number='EXPIRED-001',
            expiry_date=date.today() - timedelta(days=1),
        )
        response = self.client.post(reverse('inventory_detail', args=[batch.id]), {
            'transaction_type': 'usage',
            'quantity': '1',
            'reason': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 400)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('20'))
        available_response = self.client.get(reverse('inventory_index') + '?status=available')
        self.assertNotContains(available_response, batch.batch_number)
        expired_response = self.client.get(reverse('inventory_index') + '?status=expired')
        self.assertContains(expired_response, batch.batch_number)

    def test_batch_without_expiry_is_not_available_for_use(self):
        batch = self._direct_batch(batch_number='UNKNOWN-001', expiry_date=None)
        response = self.client.get(reverse('inventory_index') + '?status=available')
        self.assertNotContains(response, 'UNKNOWN-001')
        response = self.client.post(reverse('inventory_detail', args=[batch.id]), {
            'transaction_type': 'usage',
            'quantity': '1',
            'reason': '',
            'idempotency_key': str(uuid.uuid4()),
        })
        self.assertEqual(response.status_code, 400)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('20'))

    def test_low_stock_and_expiry_alerts_are_deduplicated(self):
        today = date.today()
        self._direct_batch(
            medicine_name='Low stock drug',
            batch_number='LOW',
            current_quantity=Decimal('2'),
            low_stock_threshold=Decimal('5'),
            expiry_date=today + timedelta(days=60),
        )
        self._direct_batch(
            medicine_name='Seven day drug',
            batch_number='7D',
            current_quantity=Decimal('20'),
            low_stock_threshold=Decimal('2'),
            expiry_date=today + timedelta(days=7),
        )
        self._direct_batch(
            medicine_name='Thirty day drug',
            batch_number='30D',
            current_quantity=Decimal('20'),
            low_stock_threshold=Decimal('2'),
            expiry_date=today + timedelta(days=30),
        )
        self._direct_batch(
            medicine_name='Expired drug',
            batch_number='OLD',
            current_quantity=Decimal('20'),
            low_stock_threshold=Decimal('2'),
            expiry_date=today - timedelta(days=1),
        )

        dashboard = self.client.get(reverse('dashboard'))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, 'Low stock drug')
        self.assertContains(dashboard, 'Seven day drug')
        self.assertEqual(InventoryAlert.objects.filter(batch__user=self.user, is_active=True).count(), 4)
        self.client.get(reverse('dashboard'))
        self.assertEqual(InventoryAlert.objects.filter(batch__user=self.user).count(), 4)

    def test_multiple_batches_have_independent_expiry_filters(self):
        today = date.today()
        first = self._direct_batch(
            medicine_name='Amlodipine',
            batch_number='AM-7',
            expiry_date=today + timedelta(days=5),
        )
        second = self._direct_batch(
            medicine_name='Amlodipine',
            batch_number='AM-30',
            expiry_date=today + timedelta(days=20),
        )
        response = self.client.get(reverse('inventory_index') + '?q=Amlodipine&status=expiring_7')
        self.assertContains(response, first.batch_number)
        self.assertNotContains(response, second.batch_number)
        response = self.client.get(reverse('inventory_index') + '?q=Amlodipine')
        self.assertContains(response, first.batch_number)
        self.assertContains(response, second.batch_number)

    def test_inventory_routes_are_scoped_to_the_authenticated_user(self):
        batch = self._direct_batch()
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse('inventory_detail', args=[batch.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('inventory_edit', args=[batch.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse('inventory_delete', args=[batch.id])).status_code, 404)
        response = self.client.get(reverse('inventory_index'))
        self.assertNotContains(response, 'Test medicine')

    def test_medicine_page_adds_and_corrects_stock_with_history_and_days_estimate(self):
        medicine = Medicine.objects.create(
            user=self.user, medicine_name='Stock medicine', dosage='1 tablet',
            frequency='Daily', start_date=india_today(),
        )
        MedicineSchedule.objects.create(medicine=medicine, scheduled_time='08:00')
        page = self.client.get(reverse('medicines_detail', args=[medicine.id]))
        self.assertContains(page, 'Estimate unavailable')

        creation_key = uuid.uuid4()
        expiry = india_today() + timedelta(days=120)
        response = self.client.post(reverse('medicines_detail', args=[medicine.id]), {
            'action': 'add_stock', 'quantity': '10', 'unit': 'tablets',
            'expiry_date': expiry.isoformat(), 'reason': 'Received new pack',
            'creation_key': str(creation_key),
        })
        self.assertEqual(response.status_code, 302)
        batch = InventoryBatch.objects.get(user=self.user, medicine=medicine)
        self.assertEqual(batch.current_quantity, Decimal('10'))
        self.assertEqual(batch.transactions.get().transaction_type, 'purchase')

        self.client.post(reverse('medicines_detail', args=[medicine.id]), {
            'action': 'save_units_per_dose', 'units_per_dose': '2',
        })
        page = self.client.get(reverse('medicines_detail', args=[medicine.id]))
        self.assertContains(page, 'Days left:</strong> 5.0')

        correction_key = uuid.uuid4()
        response = self.client.post(reverse('medicines_detail', args=[medicine.id]), {
            'action': 'correct_stock', 'batch_id': str(batch.id), 'quantity': '4',
            'reason': 'Counted package contents', 'idempotency_key': str(correction_key),
        })
        self.assertEqual(response.status_code, 302)
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('4'))
        adjustment = batch.transactions.order_by('-id').first()
        self.assertEqual(adjustment.transaction_type, 'adjustment_out')
        self.assertEqual(adjustment.reason, 'Counted package contents')

        self.client.post(reverse('medicines_detail', args=[medicine.id]), {
            'action': 'correct_stock', 'batch_id': str(batch.id), 'quantity': '4',
            'reason': 'Counted package contents', 'idempotency_key': str(correction_key),
        })
        self.assertEqual(batch.transactions.count(), 2)
        batch.low_stock_threshold = Decimal('1')
        batch.save(update_fields=['low_stock_threshold', 'updated_at'])
        dashboard = self.client.get(reverse('dashboard'))
        self.assertContains(dashboard, 'stock estimate is under 3 days')

    def test_medicine_stock_page_is_owner_scoped(self):
        medicine = Medicine.objects.create(
            user=self.user, medicine_name='Private stock medicine', dosage='1 tablet', frequency='Daily',
        )
        self.client.force_login(self.other_user)
        self.assertEqual(self.client.get(reverse('medicines_detail', args=[medicine.id])).status_code, 404)

    def test_confirmed_prescription_creates_reminders_for_verified_consented_user(self):
        prescription = Prescription.objects.create(
            user=self.user, image='prescriptions/test-reminders.png',
            original_filename='test-reminders.png',
            extracted_text='Tab. Betaloc 100 mg 1-0-1 after food',
            processing_status='processed',
        )
        NotificationPreferences.objects.create(
            user=self.user, phone_number='+919876543210',
            phone_verified_at=india_now_naive(), sms_enabled=True,
            sms_consent_at=india_now_naive(),
        )
        review = self.client.get(reverse('prescription_verify', args=[prescription.id]))
        self.assertTrue(review.context['sms_reminder_default'])
        self.assertEqual(review.context['rows'][0]['morning_time'], '08:00')
        self.assertEqual(review.context['rows'][0]['night_time'], '21:00')
        self.assertContains(review, 'Send SMS reminders for this medicine')
        self.assertContains(review, 'data-sms-reminder-toggle checked')
        response = self.client.post(reverse('prescription_verify', args=[prescription.id]), {
            'medicine_name': ['Betaloc'], 'dosage': ['100 mg'], 'frequency': ['1-0-1'],
            'duration': [''], 'quantity_received': [''], 'stock_unit': [''],
            'units_per_dose': [''], 'stock_expiry_date': [''],
            'food_instruction': ['after_food'], 'morning_time': ['08:00'],
            'afternoon_time': [''], 'night_time': ['21:00'],
            'additional_instructions': [''], 'send_sms_reminders': ['on'],
            'row_kind': ['ocr'], 'candidate_index': ['0'],
        }, follow=True)
        self.assertEqual(response.status_code, 200)
        medicine = Medicine.objects.get(user=self.user, medicine_name='Betaloc')
        self.assertEqual(MedicineReminder.objects.filter(medicine=medicine, is_deleted=False).count(), 2)
        self.assertTrue(any('2 SMS reminders created' == str(message) for message in response.context['messages']))

    def test_existing_medicine_can_create_missing_reminders_from_schedule_once(self):
        medicine = Medicine.objects.create(
            user=self.user, medicine_name='Amlodipine', dosage='5 mg', frequency='1-0-1',
            start_date=india_today(),
        )
        MedicineSchedule.objects.create(medicine=medicine, period_label='morning', scheduled_time='08:00')
        MedicineSchedule.objects.create(medicine=medicine, period_label='night', scheduled_time='21:00')
        NotificationPreferences.objects.create(
            user=self.user, phone_number='+919876543210', phone_verified_at=india_now_naive(),
            sms_enabled=True, sms_consent_at=india_now_naive(),
        )
        detail_url = reverse('medicines_detail', args=[medicine.id])
        page = self.client.get(detail_url)
        self.assertContains(page, 'Create reminders from schedule')
        created_response = self.client.post(detail_url, {'action': 'create_schedule_reminders'}, follow=True)
        self.assertEqual(MedicineReminder.objects.filter(medicine=medicine, is_deleted=False).count(), 2)
        self.assertTrue(any('2 SMS reminders created' == str(message) for message in created_response.context['messages']))
        self.client.post(detail_url, {'action': 'create_schedule_reminders'})
        self.assertEqual(MedicineReminder.objects.filter(medicine=medicine, is_deleted=False).count(), 2)

    def test_prescription_stock_link_requires_confirmation_and_never_auto_adds(self):
        prescription = Prescription.objects.create(
            user=self.user,
            image='prescriptions/test-prescription.png',
            original_filename='test-prescription.png',
            extracted_text='Tab. Metformin 500 mg 1-0-1 after food for 30 days',
            processing_status='processed',
        )
        result = self.client.get(reverse('prescription_result', args=[prescription.id]))
        self.assertContains(result, 'Confirm and add to stock')
        self.assertFalse(InventoryBatch.objects.filter(user=self.user).exists())
        review = self.client.get(reverse('prescription_verify', args=[prescription.id]))
        self.assertFalse(review.context['sms_reminder_default'])

        self.client.post(reverse('prescription_verify', args=[prescription.id]), {
            'medicine_name': ['Metformin'],
            'dosage': ['500 mg'],
            'frequency': ['1-0-1'],
            'food_instruction': ['after_food'],
            'additional_instructions': [''],
            'morning_time': ['08:00'],
            'afternoon_time': [''],
            'night_time': ['20:00'],
        })
        self.assertFalse(InventoryBatch.objects.filter(user=self.user).exists())

        add_url = (
            reverse('inventory_add')
            + f'?medicine_name=Metformin&prescription_id={prescription.id}'
        )
        add_page = self.client.get(add_url)
        self.assertContains(add_page, 'value="Metformin"')
        batch = self._add_batch(
            name='Metformin',
            batch_number='RX-001',
            quantity='30',
            expiry_date=date.today() + timedelta(days=120),
            prescription_id=prescription.id,
        )
        self.assertEqual(batch.prescription_id, prescription.id)
        self.assertEqual(batch.current_quantity, Decimal('30'))

    def test_scheduling_a_reminder_does_not_deduct_inventory(self):
        batch = self._add_batch(expiry_date=date.today() + timedelta(days=90))
        medicine = Medicine.objects.create(
            user=self.user,
            medicine_name='Metformin',
            dosage='500 mg',
            frequency='Daily',
        )
        MedicineSchedule.objects.create(medicine=medicine, scheduled_time='08:00')
        self.client.get(reverse('dashboard'))
        batch.refresh_from_db()
        self.assertEqual(batch.current_quantity, Decimal('100'))


class TwilioMedicineReminderTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='twilio-reminder@example.com',
            name='Reminder User',
            phone='9876543002',
            password='secret123',
        )
        self.other_user = User.objects.create_user(
            email='twilio-other@example.com',
            name='Other Reminder User',
            phone='9876543003',
            password='secret123',
        )
        self.client.force_login(self.user)
        self.now = india_now().replace(second=0, microsecond=0)

    def _create_reminder(self, **overrides):
        values = {
            'user': self.user,
            'medicine_name': 'Paracetamol',
            'dosage': '1 tablet',
            'reminder_time': (self.now - timedelta(minutes=1)).time(),
            'start_date': self.now.date(),
            'frequency': 'daily',
            'weekdays': [],
            'instructions': 'after_food',
            'notification_type': 'sms',
        }
        values.update(overrides)
        return MedicineReminder.objects.create(**values)

    def _enable_channel(self, channel='sms'):
        values = {
            'phone_number': '+919876543210',
            'phone_verified_at': self.now.replace(tzinfo=None),
        }
        if channel in ('sms', 'both'):
            values['sms_enabled'] = True
            values['sms_consent_at'] = self.now.replace(tzinfo=None)
        if channel in ('whatsapp', 'both'):
            values['whatsapp_enabled'] = True
            values['whatsapp_consent_at'] = self.now.replace(tzinfo=None)
        return NotificationPreferences.objects.create(user=self.user, **values)

    def test_sms_reminder_statuses_and_display_use_asia_kolkata_time(self):
        from core.reminder_views import reminder_send_status

        scheduled = self.now.replace(hour=8, minute=0, second=0, microsecond=0)
        reminder = self._create_reminder(reminder_time=scheduled.time())
        preferences = self._enable_channel()
        self.assertEqual(reminder_send_status(reminder, scheduled - timedelta(minutes=1), preferences), 'Sends at 8:00 AM')
        self.assertEqual(reminder_send_status(reminder, scheduled + timedelta(minutes=6), preferences), 'Missed the 5-minute window')
        self.assertEqual(reminder_send_status(reminder, scheduled + timedelta(minutes=6), preferences, 'sent', scheduled.replace(tzinfo=None)), 'Sent')
        preferences.sms_enabled = False
        preferences.sms_consent_at = None
        self.assertEqual(reminder_send_status(reminder, scheduled - timedelta(minutes=1), preferences), 'Not sent: no consent')
        preferences.phone_verified_at = None
        self.assertEqual(reminder_send_status(reminder, scheduled - timedelta(minutes=1), preferences), 'Not sent: number not verified')

        page = self.client.get(reverse('automatic_reminders'))
        self.assertContains(page, 'Current server time (Asia/Kolkata)')
        self.assertEqual(page.context['server_now'].utcoffset(), INDIA_TIME_ZONE.utcoffset(self.now))

    @override_settings(TWILIO_TEST_MODE=False)
    def test_sms_due_window_includes_previous_date_after_india_midnight_once(self):
        reminder_date = date(2026, 12, 13)
        run_at = datetime(2026, 12, 14, 0, 2, tzinfo=INDIA_TIME_ZONE)
        reminder = self._create_reminder(start_date=reminder_date, reminder_time=datetime(2026, 12, 13, 23, 58).time())
        self._enable_channel()
        with patch('core.reminder_services.send_message', return_value=TwilioMessageResult(sid='SM' + 'm' * 32, status='queued')) as sender:
            first = process_due_reminders(now=run_at)
            second = process_due_reminders(now=run_at)
        self.assertEqual(first['due'], 1)
        self.assertEqual(first['sent'], 1)
        self.assertEqual(second['duplicate'], 1)
        self.assertEqual(sender.call_count, 1)
        log = ReminderNotificationLog.objects.get(reminder=reminder)
        self.assertEqual(log.occurrence_at.date(), reminder_date)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_0800_reminder_still_sends_at_0800_and_keeps_24_hour_value(self):
        run_at = datetime.combine(self.now.date(), time(8, 0), tzinfo=INDIA_TIME_ZONE)
        reminder = self._create_reminder(start_date=run_at.date(), reminder_time=time(8, 0))
        self._enable_channel()
        with patch('core.reminder_services.send_message', return_value=TwilioMessageResult(
            sid='SM' + 'h' * 32, status='queued'
        )) as sender:
            result = process_due_reminders(now=run_at)
        self.assertEqual(result['sent'], 1)
        sender.assert_called_once()
        reminder.refresh_from_db()
        self.assertEqual(reminder.reminder_time.strftime('%H:%M'), '08:00')
        log = ReminderNotificationLog.objects.get(reminder=reminder)
        self.assertEqual(log.occurrence_at.time(), time(8, 0))

    def test_named_sms_time_uses_12_hour_spoken_wording(self):
        from core.reminder_services import format_medicine_reminder

        reminder = self._create_reminder(reminder_time=time(8, 30))
        NotificationPreferences.objects.create(user=self.user, include_medicine_name_in_sms=True)
        self.assertIn('at 8:30 in the morning', format_medicine_reminder(reminder, 'sms'))

    @override_settings(TWILIO_TEST_MODE=False)
    def test_test_sms_sends_exact_message_and_is_rate_limited(self):
        self._enable_channel()
        endpoint = reverse('test_medicine_reminder_sms')
        body = 'Medicine reminder. It is time for your medicine. Please open Prescription Reader.'
        page = self.client.get(reverse('automatic_reminders'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Send test SMS')
        self.assertContains(page, 'Test browser notification')
        self.assertEqual(page.context['t']['sms_test_body'], body)

        with patch(
            'core.reminder_views.send_message',
            return_value=TwilioMessageResult(sid='SM' + 'f' * 32, status='queued'),
        ) as send_mock:
            response = self.client.post(endpoint, follow=True)
            self.assertContains(response, 'Test SMS was accepted by Twilio.')
            send_mock.assert_called_once_with('sms', '+919876543210', body)

            response = self.client.post(endpoint, follow=True)
            self.assertContains(response, 'once per minute')
            self.assertEqual(send_mock.call_count, 1)

        log = ReminderNotificationLog.objects.get(user=self.user)
        self.assertTrue(log.is_test)
        self.assertIsNone(log.reminder_id)
        self.assertEqual(log.medicine_name, 'Test SMS')
        self.assertEqual(log.dosage, '')
        self.assertEqual(log.status, 'sent')
        history = self.client.get(reverse('medicine_reminder_history'))
        self.assertContains(history, 'Test SMS')
        self.assertContains(history, 'Test')
        self.assertEqual(MedicineReminder.objects.filter(user=self.user).count(), 0)
        self.assertEqual(Medicine.objects.filter(user=self.user).count(), 0)
        self.assertEqual(DoseRecord.objects.filter(medicine__user=self.user).count(), 0)
        self.assertEqual(InventoryBatch.objects.filter(user=self.user).count(), 0)

    def test_test_sms_requires_verified_number_and_explicit_sms_consent(self):
        endpoint = reverse('test_medicine_reminder_sms')
        verified_at = self.now.replace(tzinfo=None)
        cases = (
            (None, 'Verify a phone number'),
            ({
                'phone_number': '+919876543210',
                'phone_verified_at': verified_at,
                'sms_enabled': False,
                'sms_consent_at': None,
            }, 'Enable SMS and give consent'),
            ({
                'phone_number': '+919876543210',
                'phone_verified_at': verified_at,
                'sms_enabled': True,
                'sms_consent_at': None,
            }, 'Enable SMS and give consent'),
        )

        for preferences_values, expected_message in cases:
            with self.subTest(preferences=preferences_values):
                NotificationPreferences.objects.filter(user=self.user).delete()
                if preferences_values:
                    NotificationPreferences.objects.create(
                        user=self.user, **preferences_values
                    )
                with patch('core.reminder_views.send_message') as send_mock:
                    response = self.client.post(endpoint, follow=True)

                self.assertContains(response, expected_message)
                send_mock.assert_not_called()
                self.assertFalse(
                    ReminderNotificationLog.objects.filter(user=self.user).exists()
                )

    @override_settings(TWILIO_TEST_MODE=True)
    def test_test_sms_test_mode_records_simulated_without_sending(self):
        self._enable_channel()
        with patch('core.reminder_views.send_message') as send_mock:
            response = self.client.post(
                reverse('test_medicine_reminder_sms'), follow=True
            )

        self.assertContains(response, 'no real SMS was sent')
        send_mock.assert_not_called()
        log = ReminderNotificationLog.objects.get(user=self.user)
        self.assertTrue(log.is_test)
        self.assertEqual(log.status, 'simulated')
        self.assertFalse(log.twilio_message_sid)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_test_sms_twilio_error_is_shown_and_recorded(self):
        self._enable_channel()
        with patch(
            'core.reminder_views.send_message',
            side_effect=TwilioDeliveryError(
                'Twilio rejected this request (error 21211).', code='21211'
            ),
        ) as send_mock:
            response = self.client.post(
                reverse('test_medicine_reminder_sms'), follow=True
            )

        self.assertContains(response, 'Test SMS failed')
        self.assertContains(response, '21211')
        send_mock.assert_called_once()
        log = ReminderNotificationLog.objects.get(user=self.user)
        self.assertTrue(log.is_test)
        self.assertEqual(log.status, 'failed')
        self.assertEqual(log.error_code, '21211')
        self.assertIn('Twilio rejected', log.error_message)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_test_sms_uses_malayalam_body_when_selected(self):
        self.user.language = 'ml'
        self.user.save(update_fields=['language'])
        self._enable_channel()
        body = 'മരുന്ന് ഓർമ്മപ്പെടുത്തൽ. മരുന്ന് കഴിക്കേണ്ട സമയമായി. ദയവായി Prescription Reader തുറക്കുക.'
        with patch(
            'core.reminder_views.send_message',
            return_value=TwilioMessageResult(sid='SM' + 'g' * 32, status='queued'),
        ) as send_mock:
            self.client.post(reverse('test_medicine_reminder_sms'), follow=True)

        send_mock.assert_called_once_with('sms', '+919876543210', body)
        log = ReminderNotificationLog.objects.get(user=self.user)
        self.assertTrue(log.is_test)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_test_sms_endpoint_requires_post_and_csrf(self):
        self._enable_channel()
        endpoint = reverse('test_medicine_reminder_sms')
        self.assertEqual(self.client.get(endpoint).status_code, 405)

        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        page = csrf_client.get(reverse('automatic_reminders'))
        self.assertEqual(page.status_code, 200)
        csrf_token = csrf_client.cookies['csrftoken'].value

        with patch(
            'core.reminder_views.send_message',
            return_value=TwilioMessageResult(sid='SM' + 'h' * 32, status='queued'),
        ) as send_mock:
            rejected = csrf_client.post(endpoint)
            self.assertEqual(rejected.status_code, 403)
            self.assertFalse(ReminderNotificationLog.objects.filter(user=self.user).exists())
            accepted = csrf_client.post(
                endpoint,
                HTTP_X_CSRFTOKEN=csrf_token,
                follow=True,
            )

        self.assertContains(accepted, 'Test SMS was accepted by Twilio.')
        send_mock.assert_called_once()
        self.assertTrue(
            ReminderNotificationLog.objects.get(user=self.user).is_test
        )

    def test_dashboard_create_pause_resume_delete_and_user_isolation(self):
        due_reminder = self._create_reminder()
        response = self.client.get(reverse('automatic_reminders'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Automatic Medicine Reminders')
        self.assertContains(response, 'Paracetamol')

        response = self.client.post(
            reverse('medicine_reminder_edit', args=[due_reminder.id]),
            {
                'medicine_name': 'Paracetamol XR',
                'dosage': '2 tablets',
                'reminder_time': '14:30',
                'start_date': self.now.date().isoformat(),
                'end_date': '',
                'frequency': 'daily',
                'instructions': 'before_food',
                'notification_type': 'both',
            },
        )
        self.assertEqual(response.status_code, 302)
        due_reminder.refresh_from_db()
        self.assertEqual(due_reminder.medicine_name, 'Paracetamol XR')
        self.assertEqual(due_reminder.notification_type, 'both')

        response = self.client.post(reverse(
            'medicine_reminder_state', args=[due_reminder.id, 'pause']
        ))
        self.assertEqual(response.status_code, 302)
        due_reminder.refresh_from_db()
        self.assertTrue(due_reminder.is_paused)

        self.client.post(reverse(
            'medicine_reminder_state', args=[due_reminder.id, 'resume']
        ))
        due_reminder.refresh_from_db()
        self.assertFalse(due_reminder.is_paused)

        self.client.force_login(self.other_user)
        self.assertEqual(
            self.client.get(reverse('medicine_reminder_edit', args=[due_reminder.id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse('medicine_reminder_delete', args=[due_reminder.id])).status_code,
            404,
        )

        self.client.force_login(self.user)
        self.client.post(reverse('medicine_reminder_delete', args=[due_reminder.id]))
        due_reminder.refresh_from_db()
        self.assertTrue(due_reminder.is_deleted)

    def test_multiple_times_for_one_medicine_show_next_and_last_sms_status(self):
        first = self._create_reminder(
            reminder_time=self.now.replace(hour=8, minute=0).time()
        )
        self._create_reminder(
            reminder_time=self.now.replace(hour=13, minute=0).time()
        )
        ReminderNotificationLog.objects.create(
            user=self.user,
            reminder=first,
            medicine_name=first.medicine_name,
            dosage=first.dosage,
            occurrence_at=self.now.replace(tzinfo=None) - timedelta(days=1),
            channel='sms',
            status='delivered',
        )

        response = self.client.get(reverse('automatic_reminders'))

        self.assertEqual(MedicineReminder.objects.filter(
            user=self.user,
            medicine_name='Paracetamol',
        ).count(), 2)
        self.assertContains(response, 'Next reminder')
        self.assertContains(response, 'Last SMS attempt')
        self.assertContains(response, 'Delivered')

    def test_sms_history_is_scoped_to_logged_in_user(self):
        own_reminder = self._create_reminder()
        other_reminder = MedicineReminder.objects.create(
            user=self.other_user,
            medicine_name='Private Other Medicine',
            dosage='1 capsule',
            reminder_time=self.now.time(),
            start_date=self.now.date(),
            frequency='daily',
            weekdays=[],
            instructions='after_food',
            notification_type='sms',
        )
        for user, reminder in (
            (self.user, own_reminder),
            (self.other_user, other_reminder),
        ):
            ReminderNotificationLog.objects.create(
                user=user,
                reminder=reminder,
                medicine_name=reminder.medicine_name,
                dosage=reminder.dosage,
                occurrence_at=self.now.replace(tzinfo=None),
                channel='sms',
                status='delivered',
            )

        response = self.client.get(reverse('medicine_reminder_history'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Paracetamol')
        self.assertNotContains(response, 'Private Other Medicine')

    def test_primary_dashboard_shows_phone_verification_warning(self):
        response = self.client.get(reverse('dashboard'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No verified mobile number')
        self.assertContains(response, reverse('notification_preferences'))

    def test_weekday_validation_and_reminder_form_create(self):
        response = self.client.post(reverse('medicine_reminder_add'), {
            'medicine_name': 'Vitamin D',
            'dosage': '1 capsule',
            'reminder_time': '09:15',
            'start_date': self.now.date().isoformat(),
            'end_date': '',
            'frequency': 'weekdays',
            'instructions': 'after_food',
            'notification_type': 'whatsapp',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Select at least one weekday.')
        self.assertFalse(MedicineReminder.objects.filter(user=self.user).exists())

        response = self.client.post(reverse('medicine_reminder_add'), {
            'medicine_name': 'Vitamin D',
            'dosage': '1 capsule',
            'reminder_time': '09:15',
            'start_date': self.now.date().isoformat(),
            'end_date': '',
            'frequency': 'weekdays',
            'weekdays': ['0', '2', '4'],
            'instructions': 'after_food',
            'notification_type': 'whatsapp',
        })
        self.assertEqual(response.status_code, 302)
        reminder = MedicineReminder.objects.get(user=self.user)
        self.assertEqual(reminder.weekdays, [0, 2, 4])
        self.assertEqual(reminder.notification_type, 'whatsapp')

    @override_settings(TWILIO_TEST_MODE=False)
    def test_linked_archived_medicine_stops_sms_and_restore_resumes_once(self):
        medicine = Medicine.objects.create(
            user=self.user,
            medicine_name='Linked medicine',
            dosage='1 tablet',
            frequency='Daily',
            start_date=self.now.date(),
        )
        reminder = self._create_reminder(medicine=medicine)
        self._enable_channel('sms')
        sent = TwilioMessageResult(sid='SM' + 'z' * 32, status='queued')

        medicine.is_archived = True
        medicine.save(update_fields=['is_archived'])
        with patch('core.reminder_services.send_message', return_value=sent) as send_mock:
            archived = process_due_reminders(now=self.now)
            medicine.is_archived = False
            medicine.save(update_fields=['is_archived'])
            restored = process_due_reminders(now=self.now)
            repeated = process_due_reminders(now=self.now)

        self.assertEqual(archived['due'], 0)
        self.assertEqual(restored['sent'], 1)
        self.assertEqual(repeated['duplicate'], 1)
        self.assertEqual(send_mock.call_count, 1)
        self.assertEqual(ReminderNotificationLog.objects.filter(reminder=reminder).count(), 1)

    def test_reminder_form_rejects_another_users_medicine(self):
        other_medicine = Medicine.objects.create(
            user=self.other_user,
            medicine_name='Private medicine',
            dosage='1 tablet',
            frequency='Daily',
        )
        response = self.client.post(reverse('medicine_reminder_add'), {
            'medicine': str(other_medicine.id),
            'medicine_name': 'Private medicine',
            'dosage': '1 tablet',
            'reminder_time': '09:15',
            'start_date': self.now.date().isoformat(),
            'end_date': '',
            'frequency': 'daily',
            'instructions': 'after_food',
            'notification_type': 'sms',
        })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Select a valid choice')
        self.assertFalse(MedicineReminder.objects.filter(user=self.user).exists())

    @override_settings(DEBUG=True, TWILIO_TEST_MODE=True)
    def test_test_mode_verifies_phone_without_provider_call_and_requires_consent(self):
        with (
            patch('core.reminder_services.secrets.randbelow', return_value=123456),
            patch('core.reminder_services.send_message') as send_mock,
            patch('core.reminder_services.start_phone_verification') as verify_start_mock,
        ):
            unverified, _ = NotificationPreferences.objects.get_or_create(user=self.user)
            with self.assertRaises(VerificationError):
                update_notification_preferences(unverified, True, False)
            verification, code = request_phone_verification(self.user, '+919876543210')
        self.assertEqual(verification.delivery_status, 'simulated')
        self.assertEqual(code, '123456')
        self.assertNotEqual(verification.code_hash, code)
        self.assertEqual(PhoneVerification.objects.get(user=self.user).code_hash, verification.code_hash)
        send_mock.assert_not_called()
        verify_start_mock.assert_not_called()

        with self.assertRaises(VerificationError):
            verify_phone_number(self.user, '+919876543210', '000000')
        verification.refresh_from_db()
        self.assertEqual(verification.attempt_count, 1)
        preferences = verify_phone_number(self.user, '+919876543210', code)
        self.assertEqual(preferences.phone_number, '+919876543210')
        self.assertIsNotNone(preferences.phone_verified_at)

        preferences = update_notification_preferences(preferences, True, True)
        self.assertTrue(preferences.sms_enabled)
        self.assertTrue(preferences.whatsapp_enabled)
        self.assertIsNotNone(preferences.sms_consent_at)

        preferences = update_notification_preferences(preferences, False, False)
        self.assertFalse(preferences.sms_enabled)
        self.assertIsNotNone(preferences.sms_revoked_at)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_production_phone_verification_uses_twilio_verify(self):
        verification_result = TwilioVerificationResult(
            sid='VE' + 'a' * 32,
            status='pending',
        )
        with (
            patch(
                'core.reminder_services.start_phone_verification',
                return_value=verification_result,
            ) as start_mock,
            patch(
                'core.reminder_services.check_phone_verification',
                side_effect=[
                    TwilioVerificationResult(sid=verification_result.sid, status='pending'),
                    TwilioVerificationResult(sid=verification_result.sid, status='approved'),
                ],
            ) as check_mock,
        ):
            verification, test_code = request_phone_verification(
                self.user, '+919876543210'
            )
            self.assertIsNone(test_code)
            self.assertEqual(verification.twilio_verification_sid, verification_result.sid)
            self.assertEqual(verification.delivery_status, 'sent')
            self.assertEqual(verification.code_hash, '')
            with self.assertRaises(VerificationError):
                verify_phone_number(self.user, '+919876543210', '111111')
            preferences = verify_phone_number(
                self.user, '+919876543210', '123456'
            )

        self.assertEqual(start_mock.call_args.args, ('+919876543210',))
        self.assertEqual(check_mock.call_count, 2)
        self.assertEqual(preferences.phone_number, '+919876543210')
        self.assertIsNotNone(preferences.phone_verified_at)
        verification.refresh_from_db()
        self.assertEqual(verification.attempt_count, 2)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_real_verification_page_shows_sent_message_without_simulated_code(self):
        verification = PhoneVerification.objects.create(
            user=self.user,
            phone_number='+919876543210',
            expires_at=self.now.replace(tzinfo=None) + timedelta(minutes=10),
            delivery_status='sent',
            twilio_verification_sid='VE' + 'a' * 32,
        )
        with patch(
            'core.reminder_views.request_phone_verification',
            return_value=(verification, None),
        ):
            response = self.client.post(reverse('notification_preferences'), {
                'action': 'send_verification',
                'phone_number': '+919876543210',
            })

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Verification code sent by SMS.')
        self.assertNotContains(response, 'Local safe test mode is on.')
        self.assertNotContains(response, 'Test mode only:')
        self.assertNotContains(response, '123456')

    @override_settings(TWILIO_TEST_MODE=False)
    def test_phone_verification_rate_limit_applies_across_accounts_per_number(self):
        for _ in range(3):
            PhoneVerification.objects.create(
                user=self.other_user,
                phone_number='+919876543210',
                expires_at=self.now.replace(tzinfo=None) + timedelta(minutes=10),
            )
        with self.assertRaisesMessage(VerificationError, 'Too many verification requests'):
            request_phone_verification(self.user, '+919876543210')
        self.assertFalse(PhoneVerification.objects.filter(user=self.user).exists())

    @override_settings(DEBUG=True, TWILIO_TEST_MODE=True)
    def test_phone_number_must_use_international_format(self):
        response = self.client.post(reverse('notification_preferences'), {
            'action': 'send_verification',
            'phone_number': '9876543210',
        })
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enter a valid international number')
        self.assertFalse(PhoneVerification.objects.filter(user=self.user).exists())

    @override_settings(DEBUG=True, TWILIO_TEST_MODE=True)
    def test_due_reminder_is_simulated_once_and_management_command_dry_run_is_safe(self):
        self._create_reminder()
        self._enable_channel('sms')
        output = StringIO()
        call_command('send_medicine_reminders', '--dry-run', stdout=output)
        self.assertIn('dry-run: 1', output.getvalue())
        self.assertFalse(ReminderNotificationLog.objects.exists())

        with patch('core.reminder_services.send_message') as send_mock:
            first = process_due_reminders(now=self.now)
            second = process_due_reminders(now=self.now)
        self.assertEqual(first['simulated'], 1)
        self.assertEqual(second['duplicate'], 1)
        self.assertEqual(ReminderNotificationLog.objects.count(), 1)
        self.assertEqual(ReminderNotificationLog.objects.get().status, 'simulated')
        send_mock.assert_not_called()

    def test_delivery_is_database_unique_per_reminder_occurrence_and_channel(self):
        reminder = self._create_reminder()
        occurrence_at = (self.now - timedelta(minutes=1)).replace(tzinfo=None)
        ReminderNotificationDelivery.objects.create(
            user=self.user,
            reminder=reminder,
            occurrence_at=occurrence_at,
            channel='sms',
            attempt_number=1,
            status='sent',
        )

        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                ReminderNotificationDelivery.objects.create(
                    user=self.user,
                    reminder=reminder,
                    occurrence_at=occurrence_at,
                    channel='sms',
                    attempt_number=2,
                    status='sent',
                )

        ReminderNotificationDelivery.objects.create(
            user=self.user,
            reminder=reminder,
            occurrence_at=occurrence_at,
            channel='whatsapp',
            attempt_number=1,
            status='sent',
        )
        self.assertEqual(ReminderNotificationDelivery.objects.filter(reminder=reminder).count(), 2)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_sms_and_whatsapp_are_sent_once_with_sid_recorded(self):
        reminder = self._create_reminder(notification_type='both')
        self._enable_channel('both')
        sent_results = [
            TwilioMessageResult(sid='SM' + 'a' * 32, status='queued'),
            TwilioMessageResult(sid='SM' + 'b' * 32, status='queued'),
        ]
        with patch('core.reminder_services.send_message', side_effect=sent_results) as send_mock:
            result = process_due_reminders(now=self.now)
            repeated = process_due_reminders(now=self.now)

        self.assertEqual(result['sent'], 2)
        self.assertEqual(repeated['duplicate'], 2)
        self.assertEqual(send_mock.call_count, 2)
        self.assertEqual(
            set(ReminderNotificationLog.objects.filter(reminder=reminder).values_list('channel', flat=True)),
            {'sms', 'whatsapp'},
        )
        self.assertEqual(
            ReminderNotificationLog.objects.filter(status='sent').count(),
            2,
        )
        self.assertEqual(ReminderNotificationLog.objects.exclude(twilio_message_sid__isnull=True).count(), 2)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_multiple_medicines_due_at_same_time_each_send_once(self):
        first = self._create_reminder()
        second = self._create_reminder(
            medicine_name='Cimetidine',
            dosage='50 mg',
        )
        self._enable_channel('sms')
        with patch(
            'core.reminder_services.send_message',
            side_effect=[
                TwilioMessageResult(sid='SM' + 'h' * 32, status='queued'),
                TwilioMessageResult(sid='SM' + 'i' * 32, status='queued'),
            ],
        ) as send_mock:
            sent = process_due_reminders(now=self.now)
            duplicate = process_due_reminders(now=self.now)

        self.assertEqual(sent['sent'], 2)
        self.assertEqual(duplicate['duplicate'], 2)
        self.assertEqual(send_mock.call_count, 2)
        sms_bodies = [call.args[2] for call in send_mock.call_args_list]
        self.assertEqual(len(set(sms_bodies)), 1)
        for body in sms_bodies:
            self.assertNotIn(first.medicine_name, body)
            self.assertNotIn(first.dosage, body)
            self.assertNotIn(second.medicine_name, body)
            self.assertNotIn(second.dosage, body)
        self.assertEqual(ReminderNotificationLog.objects.filter(status='sent').count(), 2)

    @override_settings(TWILIO_TEST_MODE=False)
    def test_expired_paused_and_non_selected_weekday_reminders_are_not_sent(self):
        self._create_reminder(is_paused=True)
        self._create_reminder(
            medicine_name='Expired medicine',
            start_date=self.now.date() - timedelta(days=3),
            end_date=self.now.date() - timedelta(days=1),
        )
        self._create_reminder(
            medicine_name='Wrong weekday',
            frequency='weekdays',
            weekdays=[(self.now.weekday() + 1) % 7],
        )
        self._enable_channel('sms')
        with patch('core.reminder_services.send_message') as send_mock:
            summary = process_due_reminders(now=self.now)
        self.assertEqual(summary['due'], 0)
        self.assertFalse(ReminderNotificationLog.objects.exists())
        send_mock.assert_not_called()

    @override_settings(TWILIO_TEST_MODE=False)
    def test_selected_weekday_reminder_is_sent_only_on_selected_day(self):
        matching = self._create_reminder(
            medicine_name='Selected weekday medicine',
            frequency='weekdays',
            weekdays=[self.now.weekday()],
        )
        self._create_reminder(
            medicine_name='Wrong weekday medicine',
            frequency='weekdays',
            weekdays=[(self.now.weekday() + 1) % 7],
        )
        self._enable_channel('sms')
        with patch(
            'core.reminder_services.send_message',
            return_value=TwilioMessageResult(sid='SM' + 'j' * 32, status='queued'),
        ) as send_mock:
            summary = process_due_reminders(now=self.now)

        self.assertEqual(summary['sent'], 1)
        self.assertEqual(send_mock.call_count, 1)
        self.assertTrue(ReminderNotificationLog.objects.filter(reminder=matching).exists())
        self.assertFalse(
            ReminderNotificationLog.objects.filter(
                medicine_name='Wrong weekday medicine'
            ).exists()
        )

    @override_settings(TWILIO_TEST_MODE=False)
    def test_rate_limit_failure_is_logged_and_retried_without_duplicate_occurrence(self):
        reminder = self._create_reminder()
        self._enable_channel('sms')
        rate_limit = TwilioDeliveryError('Rate limited', code='20429', retryable=True)
        sent_result = TwilioMessageResult(sid='SM' + 'c' * 32, status='queued')
        with patch(
            'core.reminder_services.send_message',
            side_effect=[rate_limit, sent_result],
        ) as send_mock:
            first = process_due_reminders(now=self.now)
            retry = process_due_reminders(now=self.now)
            repeated = process_due_reminders(now=self.now)

        self.assertEqual(first['failed'], 1)
        self.assertEqual(retry['sent'], 1)
        self.assertEqual(repeated['duplicate'], 1)
        self.assertEqual(send_mock.call_count, 2)
        attempts = list(
            ReminderNotificationLog.objects.filter(reminder=reminder).order_by('attempt_number')
        )
        self.assertEqual([attempt.attempt_number for attempt in attempts], [1, 2])
        self.assertEqual([attempt.status for attempt in attempts], ['failed', 'sent'])
        self.assertEqual(attempts[0].error_code, '20429')

    @override_settings(TWILIO_TEST_MODE=False)
    def test_unverified_or_nonconsenting_number_is_skipped(self):
        self._create_reminder()
        NotificationPreferences.objects.create(user=self.user, phone_number='+919876543210')
        with patch('core.reminder_services.send_message') as send_mock:
            summary = process_due_reminders(now=self.now)
        self.assertEqual(summary['skipped'], 1)
        self.assertEqual(ReminderNotificationLog.objects.get().status, 'skipped')
        send_mock.assert_not_called()

    @override_settings(TWILIO_TEST_MODE=False)
    def test_verified_number_without_sms_consent_is_skipped(self):
        self._create_reminder()
        NotificationPreferences.objects.create(
            user=self.user,
            phone_number='+919876543210',
            phone_verified_at=self.now.replace(tzinfo=None),
            sms_enabled=False,
        )
        with patch('core.reminder_services.send_message') as send_mock:
            summary = process_due_reminders(now=self.now)

        self.assertEqual(summary['skipped'], 1)
        self.assertEqual(ReminderNotificationLog.objects.get().status, 'skipped')
        send_mock.assert_not_called()

    @override_settings(TWILIO_TEST_MODE=False)
    def test_reminders_are_sent_only_to_each_reminder_owners_verified_number(self):
        self._create_reminder()
        other_reminder = MedicineReminder.objects.create(
            user=self.other_user,
            medicine_name='Vitamin D',
            dosage='1 capsule',
            reminder_time=(self.now - timedelta(minutes=1)).time(),
            start_date=self.now.date(),
            frequency='daily',
            weekdays=[],
            instructions='after_food',
            notification_type='sms',
        )
        self._enable_channel('sms')
        NotificationPreferences.objects.create(
            user=self.other_user,
            phone_number='+919876543211',
            phone_verified_at=self.now.replace(tzinfo=None),
            sms_enabled=True,
            sms_consent_at=self.now.replace(tzinfo=None),
        )
        with patch(
            'core.reminder_services.send_message',
            side_effect=[
                TwilioMessageResult(sid='SM' + 'f' * 32, status='queued'),
                TwilioMessageResult(sid='SM' + 'g' * 32, status='queued'),
            ],
        ) as send_mock:
            summary = process_due_reminders(now=self.now)

        self.assertEqual(summary['sent'], 2)
        recipients = {
            call.args[1] for call in send_mock.call_args_list
        }
        self.assertEqual(recipients, {'+919876543210', '+919876543211'})
        self.assertTrue(ReminderNotificationLog.objects.filter(reminder=other_reminder).exists())

    @override_settings(
        TWILIO_ACCOUNT_SID='AC' + 'a' * 32,
        TWILIO_AUTH_TOKEN='auth-token-for-test',
        TWILIO_MESSAGING_SERVICE_SID='',
        TWILIO_VERIFY_SERVICE_SID='VA' + 'b' * 32,
        TWILIO_PHONE_NUMBER='+15551234567',
        TWILIO_WHATSAPP_NUMBER='whatsapp:+15557654321',
        TWILIO_WHATSAPP_CONTENT_SID='HX' + 'c' * 32,
    )
    def test_twilio_client_receives_sms_and_approved_whatsapp_template_parameters(self):
        class FakeMessage:
            sid = 'SM' + 'd' * 32
            status = 'queued'

        fake_verification = SimpleNamespace(sid='VE' + 'e' * 32, status='pending')
        fake_check = SimpleNamespace(sid=fake_verification.sid, status='approved')
        with patch('twilio.rest.Client') as client_class:
            client_class.return_value.messages.create.return_value = FakeMessage()
            verify_service = client_class.return_value.verify.v2.services.return_value
            verify_service.verifications.create.return_value = fake_verification
            verify_service.verification_checks.create.return_value = fake_check
            sms = send_message('sms', '+919876543210', 'Reminder body')
            whatsapp = send_message(
                'whatsapp',
                '+919876543210',
                'Reminder body',
                content_variables={'1': 'Paracetamol'},
            )
            started = start_phone_verification('+919876543210')
            checked = check_phone_verification('+919876543210', '123456')

        self.assertEqual(sms.sid, FakeMessage.sid)
        self.assertEqual(whatsapp.status, 'queued')
        self.assertEqual(started.sid, fake_verification.sid)
        self.assertEqual(checked.status, 'approved')
        calls = client_class.return_value.messages.create.call_args_list
        self.assertEqual(calls[0].kwargs['from_'], '+15551234567')
        self.assertNotIn('messaging_service_sid', calls[0].kwargs)
        self.assertEqual(calls[0].kwargs['to'], '+919876543210')
        self.assertEqual(calls[0].kwargs['body'], 'Reminder body')
        self.assertEqual(calls[1].kwargs['from_'], 'whatsapp:+15557654321')
        self.assertEqual(calls[1].kwargs['to'], 'whatsapp:+919876543210')
        self.assertEqual(calls[1].kwargs['content_sid'], 'HX' + 'c' * 32)
        self.assertEqual(
            verify_service.verifications.create.call_args.kwargs,
            {'to': '+919876543210', 'channel': 'sms'},
        )
        self.assertEqual(
            verify_service.verification_checks.create.call_args.kwargs,
            {'to': '+919876543210', 'code': '123456'},
        )

    @override_settings(
        TWILIO_ACCOUNT_SID='AC' + 'a' * 32,
        TWILIO_AUTH_TOKEN='auth-token-for-test',
        TWILIO_MESSAGING_SERVICE_SID='MG' + 'b' * 32,
        TWILIO_PHONE_NUMBER='',
    )
    def test_sms_uses_messaging_service_without_from_sender(self):
        class FakeMessage:
            sid = 'SM' + 'c' * 32
            status = 'queued'

        with patch('twilio.rest.Client') as client_class:
            client_class.return_value.messages.create.return_value = FakeMessage()
            message = send_message('sms', '+919876543210', 'Medicine reminder')

        self.assertEqual(message.sid, FakeMessage.sid)
        kwargs = client_class.return_value.messages.create.call_args.kwargs
        self.assertEqual(kwargs['messaging_service_sid'], 'MG' + 'b' * 32)
        self.assertEqual(kwargs['to'], '+919876543210')
        self.assertNotIn('from_', kwargs)

    @override_settings(
        TWILIO_ACCOUNT_SID='AC' + 'a' * 32,
        TWILIO_AUTH_TOKEN='auth-token-for-test',
        TWILIO_MESSAGING_SERVICE_SID='MG' + 'b' * 32,
        TWILIO_PHONE_NUMBER='',
    )
    def test_invalid_recipient_and_twilio_rate_limit_are_reported_safely(self):
        from twilio.base.exceptions import TwilioRestException

        errors = (
            (TwilioRestException(400, '/Messages', 'Invalid recipient', 21211), '21211', False),
            (TwilioRestException(429, '/Messages', 'Rate limited', 20429), '20429', True),
        )
        for error, expected_code, retryable in errors:
            with self.subTest(error_code=expected_code):
                with patch('twilio.rest.Client') as client_class:
                    client_class.return_value.messages.create.side_effect = error
                    with self.assertRaises(TwilioDeliveryError) as raised:
                        send_message('sms', 'not-a-valid-number', 'Medicine reminder')
                self.assertEqual(raised.exception.code, expected_code)
                self.assertEqual(raised.exception.retryable, retryable)
                self.assertNotIn('not-a-valid-number', str(raised.exception))

    def test_signed_twilio_status_callback_updates_delivery_and_rejects_bad_signatures(self):
        reminder = self._create_reminder()
        log = ReminderNotificationLog.objects.create(
            user=self.user,
            reminder=reminder,
            medicine_name=reminder.medicine_name,
            dosage=reminder.dosage,
            occurrence_at=(self.now - timedelta(minutes=1)).replace(tzinfo=None),
            channel='sms',
            status='sent',
            twilio_message_sid='SM' + 'e' * 32,
        )
        with patch('core.reminder_views.validate_twilio_signature', return_value=False):
            rejected = self.client.post(reverse('twilio_status_callback'), {
                'MessageSid': log.twilio_message_sid,
                'MessageStatus': 'delivered',
            })
        self.assertEqual(rejected.status_code, 403)
        log.refresh_from_db()
        self.assertEqual(log.status, 'sent')

        with patch('core.reminder_views.validate_twilio_signature', return_value=True):
            accepted = self.client.post(reverse('twilio_status_callback'), {
                'MessageSid': log.twilio_message_sid,
                'MessageStatus': 'delivered',
            })
        self.assertEqual(accepted.status_code, 204)
        log.refresh_from_db()
        self.assertEqual(log.status, 'delivered')


class MissedDoseManagementCommandTests(TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 11, 12, 0)
        self.user = User.objects.create_user(
            email='missed-dose-user@example.com',
            name='Missed Dose User',
            phone='9876543010',
            password='secret123',
        )
        self.caregiver = User.objects.create_user(
            email='missed-dose-caregiver@example.com',
            name='Missed Dose Caregiver',
            phone='9876543011',
            password='secret123',
            role='caregiver',
        )
        self.medicine = Medicine.objects.create(
            user=self.user,
            medicine_name='Test medicine',
            dosage='1 tablet',
            frequency='Daily',
            start_date=self.now.date(),
        )
        MedicineSchedule.objects.create(medicine=self.medicine, scheduled_time='10:00')
        self.dose = DoseRecord.objects.create(
            user=self.user,
            medicine=self.medicine,
            scheduled_date=self.now.date(),
            scheduled_time='10:00',
        )
        CaregiverLink.objects.create(
            elderly_user=self.user,
            caregiver_user=self.caregiver,
            invitation_code='MISSEDDOSE1',
            status='approved',
        )
        self.user_settings = UserSettings.objects.get(user=self.user)
        self.user_settings.reminder_grace_period = 30
        self.user_settings.save(update_fields=['reminder_grace_period'])

    def _run_command(self):
        output = StringIO()
        with patch('core.scheduler.india_now_naive', return_value=self.now):
            call_command('process_missed_doses', stdout=output)
        return output.getvalue()

    @patch('core.reminder_services.send_message')
    def test_command_marks_and_notifies_once_after_explicit_consent(self, send_mock):
        self.user_settings.notify_caregiver_on_missed = True
        self.user_settings.save(update_fields=['notify_caregiver_on_missed'])

        first_output = self._run_command()
        self.dose.refresh_from_db()
        first_reminder_timestamp = self.dose.reminder_sent_at
        notification_filter = {
            'recipient': self.caregiver,
            'dose_record': self.dose,
            'notification_type': 'dose_unacknowledged',
        }

        self.assertEqual(self.dose.status, 'unacknowledged')
        self.assertEqual(first_reminder_timestamp, self.now)
        self.assertEqual(Notification.objects.filter(**notification_filter).count(), 1)
        self.assertIn('marked unacknowledged: 1', first_output)

        second_output = self._run_command()
        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'unacknowledged')
        self.assertEqual(self.dose.reminder_sent_at, first_reminder_timestamp)
        self.assertEqual(Notification.objects.filter(**notification_filter).count(), 1)
        self.assertIn('marked unacknowledged: 0', second_output)
        send_mock.assert_not_called()

    @patch('core.reminder_services.send_message')
    def test_command_does_not_notify_when_consent_is_off(self, send_mock):
        self.assertFalse(self.user_settings.notify_caregiver_on_missed)

        self._run_command()

        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'unacknowledged')
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.caregiver,
                dose_record=self.dose,
                notification_type='dose_unacknowledged',
            ).exists()
        )
        send_mock.assert_not_called()

    @patch('core.reminder_services.send_message')
    def test_command_does_not_notify_when_consent_setting_is_missing(self, send_mock):
        self.user_settings.delete()

        self._run_command()

        self.dose.refresh_from_db()
        self.assertEqual(self.dose.status, 'unacknowledged')
        self.assertFalse(
            Notification.objects.filter(
                recipient=self.caregiver,
                dose_record=self.dose,
                notification_type='dose_unacknowledged',
            ).exists()
        )
        send_mock.assert_not_called()


class PrescriptionReviewSafetyTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email='prescription-review@example.com',
            name='Prescription Review User',
            phone='9876543020',
            password='secret123',
        )
        self.client.force_login(self.user)
        self.prescription = Prescription.objects.create(
            user=self.user,
            image='prescriptions/2026/12/review.png',
            original_filename='review.png',
            extracted_text='Tab. Metformin 500 mg 1-0-1 for 2 weeks',
            processing_status='processed',
        )

    def _valid_post(self, **overrides):
        values = {
            'row_kind': ['ocr'],
            'candidate_index': ['0'],
            'medicine_name': ['Metformin'],
            'dosage': ['500 mg'],
            'frequency': ['1-0-1'],
            'duration': ['2 weeks'],
            'quantity_received': [''],
            'stock_unit': [''],
            'units_per_dose': [''],
            'stock_expiry_date': [''],
            'food_instruction': ['after_food'],
            'morning_time': [''],
            'afternoon_time': [''],
            'night_time': [''],
            'additional_instructions': [''],
            'send_sms_reminders': ['off'],
        }
        values.update(overrides)
        return values

    def test_review_shows_protected_image_and_manual_row_controls(self):
        session = self.client.session
        session[f'rx_meta_{self.prescription.id}'] = {'quality_indicator': 'fair'}
        session.save()
        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse('prescription_image', args=[self.prescription.id]))
        self.assertContains(response, 'OCR quality is fair')
        self.assertContains(response, 'prescriptionReviewForm')
        self.assertContains(response, 'Add medicine row')
        self.assertContains(response, 'Remove row')
        self.assertContains(response, 'manualMedicineRowTemplate')
        self.assertContains(response, 'Reminder times')
        self.assertContains(response, 'Use suggested times')
        self.assertContains(response, 'Send SMS reminders for this medicine')
        self.assertContains(response, 'name="morning_time" value="08:00"', html=False)
        self.assertNotContains(response, 'data-sms-reminder-toggle checked')
        self.assertContains(response, 'name="quantity_received"', html=False)
        self.assertContains(response, 'name="units_per_dose"', html=False)
        self.assertContains(response, 'name="stock_expiry_date"', html=False)
        self.assertContains(response, 'name="quantity_received" min="0.001" step="0.001" value=""', html=False)
        self.assertNotContains(response, 'value="30" name="quantity_received"', html=False)
        self.assertIn('col-12 col-xl-5', response.content.decode())
        self.assertIn('col-12 col-xl-7', response.content.decode())
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())

    def test_parser_preserves_dosage_frequency_and_duration_text(self):
        candidate = parse_prescription_text(
            'Tab. Metfor.min 5O0 mg 1 - 0 - 1 for 2 weeks'
        )[0]

        self.assertEqual(candidate['medicine_name'], 'Metfor.min')
        self.assertEqual(candidate['dosage'], '5O0 mg')
        self.assertEqual(candidate['frequency'], '1 - 0 - 1')
        self.assertEqual(candidate['duration'], 'for 2 weeks')
        self.assertIn('dosage', candidate['uncertain_fields'])

    def test_catalogue_name_is_only_a_suggestion_until_user_selects_it(self):
        self.prescription.extracted_text = 'Tab. Betalocx 50mg OD'
        self.prescription.save(update_fields=['extracted_text'])

        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))
        row = response.context['rows'][0]

        self.assertEqual(row['medicine_name'], 'Betalocx')
        self.assertTrue(any(item['matched_name'] == 'Betaloc' for item in row['suggestions']))
        self.assertContains(response, 'Possible medicine-name suggestions (not applied)')

    def test_uncertain_medicine_name_is_highlighted_for_manual_review(self):
        self.prescription.extracted_text = 'Unknownmedicine 50mg OD'
        self.prescription.save(update_fields=['extracted_text'])

        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))

        self.assertIn('medicine_name', response.context['rows'][0]['uncertain_fields'])
        self.assertContains(response, 'Name needs manual review')

    def test_low_confidence_ocr_line_highlights_extracted_fields(self):
        session = self.client.session
        session[f'rx_meta_{self.prescription.id}'] = {
            'line_crops': [{
                'text': self.prescription.extracted_text,
                'confidence': 65.0,
            }],
        }
        session.save()

        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))
        row = response.context['rows'][0]

        self.assertTrue(row['low_confidence'])
        self.assertEqual(row['ocr_confidence'], 65.0)
        self.assertIn('dosage', row['uncertain_fields'])
        self.assertIn('frequency', row['uncertain_fields'])
        self.assertContains(response, 'Low OCR confidence: 65.0%')

    def test_another_user_cannot_open_prescription_review_or_image(self):
        other_user = User.objects.create_user(
            email='other-prescription-review@example.com',
            name='Other User',
            phone='9876543021',
            password='secret123',
        )
        self.client.force_login(other_user)

        self.assertEqual(
            self.client.get(reverse('prescription_verify', args=[self.prescription.id])).status_code,
            404,
        )
        self.assertEqual(
            self.client.get(reverse('prescription_image', args=[self.prescription.id])).status_code,
            404,
        )

    def test_missing_frequency_keeps_values_and_prevents_all_rows_from_saving(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                row_kind=['ocr', 'manual'],
                candidate_index=['0', ''],
                medicine_name=['Edited name', 'Second medicine'],
                dosage=['5O0 mg', '250 mg'],
                frequency=['twice daily', ''],
                duration=['2 weeks', ''],
                food_instruction=['after_food', 'after_food'],
                morning_time=['', ''],
                afternoon_time=['', ''],
                night_time=['', ''],
                additional_instructions=['keep this edit', ''],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Frequency is required.')
        self.assertContains(response, 'value="Edited name"')
        self.assertContains(response, 'value="5O0 mg"')
        self.assertContains(response, 'value="keep this edit"')
        self.assertEqual(response.context['rows'][1]['errors']['frequency'], 'Frequency is required.')
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())

    def test_manual_row_saves_only_explicit_frequency_and_no_assumed_duration(self):
        self.prescription.extracted_text = 'Illegible medicine line'
        self.prescription.save(update_fields=['extracted_text'])
        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))
        self.assertEqual(response.context['rows'], [])

        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            {
                'row_kind': ['manual'],
                'candidate_index': [''],
                'medicine_name': ['Manually read medicine'],
                'dosage': ['25 mg'],
                'frequency': ['As directed'],
                'duration': [''],
                'food_instruction': ['after_food'],
                'morning_time': [''],
                'afternoon_time': [''],
                'night_time': [''],
                'additional_instructions': [''],
            },
        )

        self.assertEqual(response.status_code, 302)
        medicine = Medicine.objects.get(prescription=self.prescription)
        self.assertEqual(medicine.frequency, 'As directed')
        self.assertIsNone(medicine.end_date)

    def test_confirming_twice_or_revisiting_does_not_duplicate_medicines(self):
        review_url = reverse('prescription_verify', args=[self.prescription.id])
        first_response = self.client.post(review_url, self._valid_post())
        second_response = self.client.post(review_url, self._valid_post())
        revisit_response = self.client.get(review_url)

        self.assertEqual(first_response.status_code, 302)
        self.assertEqual(second_response.status_code, 302)
        self.assertEqual(revisit_response.status_code, 302)
        self.assertEqual(Medicine.objects.filter(prescription=self.prescription).count(), 1)

    def test_confirmed_stock_fields_create_one_linked_batch_and_purchase_transaction(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                quantity_received=['30'], stock_unit=['tablets'],
                units_per_dose=['1'], stock_expiry_date=[(india_today() + timedelta(days=180)).isoformat()],
            ),
        )

        self.assertEqual(response.status_code, 302)
        medicine = Medicine.objects.get(prescription=self.prescription)
        self.assertEqual(medicine.units_per_dose, Decimal('1'))
        batch = InventoryBatch.objects.get(user=self.user, medicine=medicine)
        self.assertEqual(batch.current_quantity, Decimal('30'))
        self.assertEqual(batch.unit, 'tablets')
        self.assertEqual(batch.expiry_date, india_today() + timedelta(days=180))
        self.assertEqual(batch.transactions.get().transaction_type, 'purchase')

        self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(quantity_received=['30'], stock_unit=['tablets'], units_per_dose=['1']),
        )
        self.assertEqual(InventoryBatch.objects.filter(user=self.user, medicine=medicine).count(), 1)

    def test_invalid_stock_fields_save_no_medicine_or_batch_and_keep_input(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                quantity_received=['-2'], stock_unit=['tablets'], units_per_dose=['0'],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enter a quantity greater than zero.')
        self.assertContains(response, 'Units per dose must be greater than zero.')
        self.assertContains(response, 'value="-2"')
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())
        self.assertFalse(InventoryBatch.objects.filter(user=self.user).exists())

    def test_confirmed_stock_batch_can_leave_expiry_blank(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(quantity_received=['12'], stock_unit=['capsules']),
        )

        self.assertEqual(response.status_code, 302)
        medicine = Medicine.objects.get(prescription=self.prescription)
        batch = InventoryBatch.objects.get(user=self.user, medicine=medicine)
        self.assertEqual(batch.current_quantity, Decimal('12'))
        self.assertIsNone(batch.expiry_date)

    def test_confirmed_prescription_creates_user_accepted_sms_times_with_duration(self):
        NotificationPreferences.objects.create(
            user=self.user,
            phone_number='+919876543020',
            phone_verified_at=india_now_naive(),
            sms_enabled=True,
            sms_consent_at=india_now_naive(),
        )
        start_date = date(2026, 12, 14)
        with patch('core.views.india_today', return_value=start_date):
            response = self.client.post(
                reverse('prescription_verify', args=[self.prescription.id]),
                self._valid_post(
                    duration=['10 days'],
                    morning_time=['08:00'],
                    night_time=['21:00'],
                    send_sms_reminders=['on'],
                ),
            )

        self.assertEqual(response.status_code, 302)
        medicine = Medicine.objects.get(prescription=self.prescription)
        reminders = list(MedicineReminder.objects.filter(user=self.user, medicine=medicine).order_by('reminder_time'))
        self.assertEqual([reminder.reminder_time.strftime('%H:%M') for reminder in reminders], ['08:00', '21:00'])
        self.assertEqual([reminder.end_date for reminder in reminders], [date(2026, 12, 24)] * 2)
        self.assertTrue(all(reminder.instructions == medicine.food_instruction for reminder in reminders))

        self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                morning_time=['08:00'], night_time=['21:00'], send_sms_reminders=['on'],
            ),
        )
        self.assertEqual(MedicineReminder.objects.filter(user=self.user, medicine=medicine).count(), 2)

        sms_page = self.client.get(reverse('automatic_reminders'))
        self.assertEqual(sms_page.status_code, 200)
        self.assertContains(sms_page, 'Metformin')
        self.assertContains(sms_page, '8:00 AM')
        self.assertContains(sms_page, '9:00 PM')

    def test_unverified_or_no_consent_saves_medicine_but_creates_no_sms_reminder(self):
        NotificationPreferences.objects.create(
            user=self.user,
            phone_number='+919876543020',
            sms_enabled=False,
        )
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                morning_time=['08:00'], send_sms_reminders=['on'],
            ),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Medicine.objects.filter(prescription=self.prescription).exists())
        self.assertFalse(MedicineReminder.objects.filter(user=self.user).exists())
        self.assertContains(response, 'No SMS reminders created because: a verified phone number is required')
        self.assertContains(response, 'Phone &amp; consent')
        self.assertContains(response, reverse('notification_preferences'))

    def test_verified_number_without_sms_consent_creates_no_sms_reminder(self):
        NotificationPreferences.objects.create(
            user=self.user,
            phone_number='+919876543020',
            phone_verified_at=india_now_naive(),
            sms_enabled=False,
        )
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(morning_time=['08:00'], send_sms_reminders=['on']),
            follow=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(Medicine.objects.filter(prescription=self.prescription).exists())
        self.assertFalse(MedicineReminder.objects.filter(user=self.user).exists())
        self.assertContains(response, 'No SMS reminders created because: SMS consent is required')
        self.assertContains(response, reverse('notification_preferences'))

    def test_invalid_sms_time_saves_no_rows_and_preserves_entered_values(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(
                morning_time=['not-a-time'], send_sms_reminders=['on'],
            ),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Enter a valid time.')
        self.assertContains(response, 'not-a-time')
        self.assertContains(response, 'value="on"')
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())
        self.assertFalse(MedicineReminder.objects.filter(user=self.user).exists())

    def test_sms_opt_in_requires_at_least_one_explicit_time(self):
        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(send_sms_reminders=['on']),
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Choose at least one reminder time')
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())

    def test_frequency_suggestions_prefill_editable_time_fields(self):
        response = self.client.get(reverse('prescription_verify', args=[self.prescription.id]))
        row = response.context['rows'][0]

        self.assertEqual(row['time_suggestion']['morning_time'], '08:00')
        self.assertEqual(row['time_suggestion']['night_time'], '21:00')
        self.assertEqual(row['morning_time'], '08:00')
        self.assertEqual(row['afternoon_time'], '')
        self.assertEqual(row['night_time'], '21:00')

        from core.views import _prescription_time_suggestion
        self.assertIsNone(_prescription_time_suggestion('once every other day'))

    def test_clear_duration_values_map_to_end_dates_and_blank_stays_allowed(self):
        start_date = date(2026, 1, 31)
        expected_end_dates = (
            ('10 days', date(2026, 2, 10)),
            ('2 weeks', date(2026, 2, 14)),
            ('1 month', date(2026, 2, 28)),
            ('', None),
        )

        for index, (duration, expected_end_date) in enumerate(expected_end_dates):
            with self.subTest(duration=duration):
                prescription = self.prescription
                if index:
                    prescription = Prescription.objects.create(
                        user=self.user,
                        image=f'prescriptions/2026/12/duration-{index}.png',
                        original_filename=f'duration-{index}.png',
                        extracted_text=self.prescription.extracted_text,
                        processing_status='processed',
                    )

                with patch('core.views.india_today', return_value=start_date):
                    response = self.client.post(
                        reverse('prescription_verify', args=[prescription.id]),
                        self._valid_post(duration=[duration]),
                    )

                self.assertEqual(response.status_code, 302)
                medicine = Medicine.objects.get(prescription=prescription)
                self.assertEqual(medicine.start_date, start_date)
                self.assertEqual(medicine.end_date, expected_end_date)

    def test_unreadable_duration_shows_field_error_and_saves_nothing(self):
        unreadable_duration = 'about three weeks'

        response = self.client.post(
            reverse('prescription_verify', args=[self.prescription.id]),
            self._valid_post(duration=[unreadable_duration]),
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.context['rows'][0]['errors']['duration'],
            'Enter a duration such as 10 days, 2 weeks, or 1 month.',
        )
        self.assertContains(response, 'value="about three weeks"')
        self.assertContains(response, 'Enter a duration such as 10 days, 2 weeks, or 1 month.')
        self.assertFalse(Medicine.objects.filter(prescription=self.prescription).exists())
        self.prescription.refresh_from_db()
        self.assertEqual(self.prescription.processing_status, 'processed')
