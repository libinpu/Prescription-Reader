import io
import re
from datetime import date
from unittest.mock import patch

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from PIL import Image, ImageDraw, ImageFont

from core.models import CaregiverLink, DoseRecord, Medicine, Prescription, User
from core.ocr_service import check_tesseract_status, extract_text_from_image, parse_prescription_text
from core.scheduler import ensure_daily_dose_records


class MediCareDjangoTests(TestCase):
    def test_public_pages_render_page_content(self):
        public_page_text = {
            'landing': 'Accessible Healthcare Technology',
            'login': 'name="email"',
            'register': 'name="name"',
            'features': 'Features',
        }
        for url_name, expected_text in public_page_text.items():
            with self.subTest(url_name=url_name):
                response = self.client.get(reverse(url_name))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, expected_text)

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
            with patch('core.views.extract_text_from_image', side_effect=RuntimeError('test pipeline failure')):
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
