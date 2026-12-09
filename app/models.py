from datetime import datetime, date, timezone
from werkzeug.security import generate_password_hash, check_password_hash
from flask_login import UserMixin
from app.extensions import db


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    email = db.Column(db.String(150), unique=True, nullable=False, index=True)
    phone = db.Column(db.String(30), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default='elderly')  # 'elderly' or 'caregiver'
    language = db.Column(db.String(10), nullable=False, default='en')  # 'en' or 'ml'
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    prescriptions = db.relationship('Prescription', backref='user', lazy=True, cascade='all, delete-orphan')
    medicines = db.relationship('Medicine', backref='user', lazy=True, cascade='all, delete-orphan')
    dose_records = db.relationship('DoseRecord', backref='user', lazy=True, cascade='all, delete-orphan')
    settings = db.relationship('UserSettings', backref='user', uselist=False, lazy=True, cascade='all, delete-orphan')

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)

    @property
    def is_elderly(self) -> bool:
        return self.role == 'elderly'

    @property
    def is_caregiver(self) -> bool:
        return self.role == 'caregiver'


class Prescription(db.Model):
    __tablename__ = 'prescriptions'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    image_path = db.Column(db.String(300), nullable=False)
    original_filename = db.Column(db.String(255), nullable=False)
    extracted_text = db.Column(db.Text, nullable=True)
    upload_date = db.Column(db.DateTime, default=utcnow, nullable=False)
    processing_status = db.Column(db.String(40), nullable=False, default='pending')  # pending, processed, failed, verified

    medicines = db.relationship('Medicine', backref='prescription', lazy=True)


class Medicine(db.Model):
    __tablename__ = 'medicines'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    prescription_id = db.Column(db.Integer, db.ForeignKey('prescriptions.id', ondelete='SET NULL'), nullable=True)
    medicine_name = db.Column(db.String(150), nullable=False)
    dosage = db.Column(db.String(80), nullable=False)
    frequency = db.Column(db.String(80), nullable=False)
    food_instruction = db.Column(db.String(40), nullable=False, default='after_food')  # before_food, after_food, with_food, any_time
    start_date = db.Column(db.Date, nullable=False, default=date.today)
    end_date = db.Column(db.Date, nullable=True)
    additional_instructions = db.Column(db.Text, nullable=True)
    is_active = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    schedules = db.relationship('MedicineSchedule', backref='medicine', lazy=True, cascade='all, delete-orphan')
    dose_records = db.relationship('DoseRecord', backref='medicine', lazy=True, cascade='all, delete-orphan')


class MedicineSchedule(db.Model):
    __tablename__ = 'medicine_schedules'

    id = db.Column(db.Integer, primary_key=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey('medicines.id', ondelete='CASCADE'), nullable=False, index=True)
    period_label = db.Column(db.String(30), nullable=False, default='morning')  # morning, afternoon, night, custom
    scheduled_time = db.Column(db.String(5), nullable=False)  # HH:MM 24-hour format
    reminder_enabled = db.Column(db.Boolean, default=True, nullable=False)

    __table_args__ = (
        db.UniqueConstraint('medicine_id', 'scheduled_time', name='uq_medicine_scheduled_time'),
    )


class DoseRecord(db.Model):
    __tablename__ = 'dose_records'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey('medicines.id', ondelete='CASCADE'), nullable=False, index=True)
    scheduled_date = db.Column(db.Date, nullable=False, index=True)
    scheduled_time = db.Column(db.String(5), nullable=False)
    status = db.Column(db.String(30), nullable=False, default='pending')  # pending, taken, not_taken, missed, unacknowledged
    response_time = db.Column(db.DateTime, nullable=True)
    reminder_sent_at = db.Column(db.DateTime, nullable=True)
    snoozed_until = db.Column(db.DateTime, nullable=True)

    __table_args__ = (
        db.UniqueConstraint('user_id', 'medicine_id', 'scheduled_date', 'scheduled_time', name='uq_user_med_date_time'),
    )


class CaregiverLink(db.Model):
    __tablename__ = 'caregiver_links'

    id = db.Column(db.Integer, primary_key=True)
    elderly_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    caregiver_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True, index=True)
    invitation_code = db.Column(db.String(32), unique=True, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False, default='pending_code')  # pending_code, pending_approval, approved, revoked
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    elderly_user = db.relationship('User', foreign_keys=[elderly_user_id], backref='caregiver_links_as_elderly')
    caregiver_user = db.relationship('User', foreign_keys=[caregiver_user_id], backref='caregiver_links_as_caregiver')


class Notification(db.Model):
    __tablename__ = 'notifications'

    id = db.Column(db.Integer, primary_key=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=False, index=True)
    related_user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), nullable=True)
    medicine_id = db.Column(db.Integer, db.ForeignKey('medicines.id', ondelete='SET NULL'), nullable=True)
    dose_record_id = db.Column(db.Integer, db.ForeignKey('dose_records.id', ondelete='SET NULL'), nullable=True)
    notification_type = db.Column(db.String(40), nullable=False)  # dose_taken, dose_not_taken, dose_missed, dose_unacknowledged, caregiver_request, reminder
    message = db.Column(db.Text, nullable=False)
    is_read = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=utcnow, nullable=False)

    recipient = db.relationship('User', foreign_keys=[recipient_id], backref='notifications')
    related_user = db.relationship('User', foreign_keys=[related_user_id])
    medicine = db.relationship('Medicine', foreign_keys=[medicine_id])


class UserSettings(db.Model):
    __tablename__ = 'user_settings'

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='CASCADE'), unique=True, nullable=False)
    language = db.Column(db.String(10), nullable=False, default='en')
    notify_caregiver_on_taken = db.Column(db.Boolean, default=False, nullable=False)
    notify_caregiver_on_not_taken = db.Column(db.Boolean, default=True, nullable=False)
    notify_caregiver_on_missed = db.Column(db.Boolean, default=True, nullable=False)
    voice_reminders_enabled = db.Column(db.Boolean, default=True, nullable=False)
    browser_notifications_enabled = db.Column(db.Boolean, default=True, nullable=False)
    reminder_grace_period = db.Column(db.Integer, default=30, nullable=False)  # minutes
