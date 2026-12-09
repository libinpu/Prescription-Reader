import io
import os
from datetime import date, datetime, timedelta
import pytest

from app import create_app
from app.extensions import db
from app.models import User, Prescription, Medicine, MedicineSchedule, DoseRecord, CaregiverLink, Notification
from app.prescriptions.ocr_service import parse_prescription_text
from app.reminders.scheduler import ensure_daily_dose_records, process_due_reminders
from config import TestConfig


@pytest.fixture
def app():
    app = create_app(TestConfig)
    with app.app_context():
        db.create_all()
        yield app
        db.session.remove()
        db.drop_all()


@pytest.fixture
def client(app):
    return app.test_client()


def register_user(client, name, email, phone, password, role='elderly', language='en'):
    return client.post('/auth/register', data={
        'name': name,
        'email': email,
        'phone': phone,
        'role': role,
        'language': language,
        'password': password,
        'confirm_password': password,
    }, follow_redirects=True)


def login_user(client, email, password):
    return client.post('/auth/login', data={
        'email': email,
        'password': password,
    }, follow_redirects=True)


def test_auth_register_login_logout_and_protection(client):
    # Unauthenticated user redirected from protected route
    resp = client.get('/dashboard', follow_redirects=False)
    assert resp.status_code == 302
    assert '/auth/login' in resp.location

    # Register elderly user
    resp = register_user(client, 'Ravi Kumar', 'ravi@example.com', '9876543210', 'secret123', role='elderly')
    assert resp.status_code == 200
    assert b'Account created successfully' in resp.data

    # Reject wrong password
    resp = login_user(client, 'ravi@example.com', 'wrongpass')
    assert b'Invalid email or password' in resp.data

    # Login with correct password
    resp = login_user(client, 'ravi@example.com', 'secret123')
    assert resp.status_code == 200
    assert b'Ravi Kumar' in resp.data

    # Logout
    resp = client.post('/auth/logout', follow_redirects=True)
    assert b'You have been logged out' in resp.data


def test_prescription_upload_and_ocr_parsing(client, app):
    register_user(client, 'Asha Devi', 'asha@example.com', '9876543211', 'secret123')
    login_user(client, 'asha@example.com', 'secret123')

    # Reject invalid file type
    resp = client.post('/prescriptions/upload', data={
        'prescription_image': (io.BytesIO(b'not an image'), 'malware.exe')
    }, content_type='multipart/form-data', follow_redirects=True)
    assert b'Unsupported file type' in resp.data

    # Upload valid PNG
    from PIL import Image
    img_bytes = io.BytesIO()
    Image.new('RGB', (200, 100), color='white').save(img_bytes, format='PNG')
    img_bytes.seek(0)
    resp = client.post('/prescriptions/upload', data={
        'prescription_image': (img_bytes, 'rx_sample.png')
    }, content_type='multipart/form-data', follow_redirects=True)
    assert resp.status_code == 200
    assert b'OCR Extraction Result' in resp.data

    # Test NLP/regex prescription text parser
    sample_text = (
        "Dr. Menon Clinic\n"
        "Tab. Metformin 500mg 1-0-1 after food for 30 days\n"
        "Cap. Atorvastatin 10mg OD before food\n"
    )
    candidates = parse_prescription_text(sample_text)
    assert len(candidates) == 2
    assert candidates[0]['medicine_name'] == 'Metformin'
    assert candidates[0]['dosage'] == '500mg'
    assert candidates[0]['morning'] is True
    assert candidates[0]['afternoon'] is False
    assert candidates[0]['night'] is True
    assert candidates[0]['food_instruction'] == 'after_food'
    assert candidates[1]['medicine_name'] == 'Atorvastatin'
    assert candidates[1]['food_instruction'] == 'before_food'


def test_medicine_crud_and_dose_confirmation(client, app):
    register_user(client, 'Gopal Nair', 'gopal@example.com', '9876543212', 'secret123')
    login_user(client, 'gopal@example.com', 'secret123')

    # Add medicine
    resp = client.post('/medicines/add', data={
        'medicine_name': 'Amlodipine',
        'dosage': '5mg',
        'frequency': 'Once daily',
        'food_instruction': 'after_food',
        'start_date': date.today().isoformat(),
        'morning_time': '08:00',
    }, follow_redirects=True)
    assert resp.status_code == 200
    assert b'Amlodipine' in resp.data

    with app.app_context():
        user = User.query.filter_by(email='gopal@example.com').first()
        ensure_daily_dose_records(user.id, date.today())
        dose = DoseRecord.query.filter_by(user_id=user.id).first()
        assert dose is not None
        assert dose.status == 'pending'
        dose_id = dose.id

    # Confirm TAKEN
    resp = client.post(f'/reminders/confirm/{dose_id}', data={'action': 'taken'}, follow_redirects=True)
    assert resp.status_code == 200
    assert b'TAKEN' in resp.data

    # Prevent duplicate confirmation
    resp = client.post(f'/reminders/confirm/{dose_id}', data={'action': 'not_taken'}, follow_redirects=True)
    assert b'already been confirmed' in resp.data

    with app.app_context():
        dose = db.session.get(DoseRecord, dose_id)
        assert dose.status == 'taken'
        assert dose.response_time is not None


def test_caregiver_linking_and_notifications(client, app):
    # Register elderly user and generate code
    register_user(client, 'Elder User', 'elder@example.com', '9876543213', 'secret123', role='elderly')
    login_user(client, 'elder@example.com', 'secret123')
    client.post('/caregivers/generate-code', follow_redirects=True)

    with app.app_context():
        link = CaregiverLink.query.first()
        assert link is not None
        code = link.invitation_code
    client.post('/auth/logout', follow_redirects=True)

    # Register caregiver and request link
    register_user(client, 'Care Giver', 'cg@example.com', '9876543214', 'secret123', role='caregiver')
    login_user(client, 'cg@example.com', 'secret123')
    resp = client.post('/caregivers/request-link', data={'invitation_code': code}, follow_redirects=True)
    assert b'Link request sent' in resp.data
    client.post('/auth/logout', follow_redirects=True)

    # Elder approves link
    login_user(client, 'elder@example.com', 'secret123')
    with app.app_context():
        link = CaregiverLink.query.first()
        link_id = link.id
    resp = client.post(f'/caregivers/approve/{link_id}', follow_redirects=True)
    assert b'Caregiver access approved' in resp.data

    with app.app_context():
        link = db.session.get(CaregiverLink, link_id)
        assert link.status == 'approved'
