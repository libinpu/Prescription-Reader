from datetime import date
import uuid

from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models
from django.db.models import F, Q

from core.time_utils import india_now_naive, india_today


class UserManager(BaseUserManager):
    def create_user(self, email, name, phone='', password=None, role='elderly', language='en', **extra_fields):
        if not email:
            raise ValueError('Email address is required')
        email = self.normalize_email(email).lower()
        user = self.model(email=email, name=name, phone=phone, role=role, language=language, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        UserSettings.objects.get_or_create(user=user, defaults={'language': language})
        return user

    def create_superuser(self, email, name='Admin', phone='0000000000', password=None, **extra_fields):
        extra_fields.setdefault('is_staff', True)
        extra_fields.setdefault('is_superuser', True)
        return self.create_user(email=email, name=name, phone=phone, password=password, role='elderly', **extra_fields)


class User(AbstractUser):
    ROLE_CHOICES = [
        ('elderly', 'Elderly User'),
        ('caregiver', 'Caregiver'),
    ]
    LANG_CHOICES = [
        ('en', 'English'),
        ('ml', 'Malayalam'),
    ]

    username = None
    email = models.EmailField(unique=True, db_index=True)
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=30)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='elderly')
    language = models.CharField(max_length=10, choices=LANG_CHOICES, default='en')
    created_at = models.DateTimeField(auto_now_add=True)

    USERNAME_FIELD = 'email'
    REQUIRED_FIELDS = ['name', 'phone']

    objects = UserManager()

    @property
    def is_elderly(self):
        return self.role == 'elderly'

    @property
    def is_caregiver(self):
        return self.role == 'caregiver'

    def __str__(self):
        return f'{self.name} ({self.email})'


class Prescription(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('processed', 'Processed'),
        ('failed', 'Failed'),
        ('verified', 'Verified'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='prescriptions')
    image = models.ImageField(upload_to='prescriptions/%Y/%m/')
    original_filename = models.CharField(max_length=255)
    extracted_text = models.TextField(blank=True, default='')
    upload_date = models.DateTimeField(auto_now_add=True)
    processing_status = models.CharField(max_length=40, choices=STATUS_CHOICES, default='pending')

    def __str__(self):
        return f'{self.original_filename} ({self.processing_status})'


class Medicine(models.Model):
    FOOD_CHOICES = [
        ('before_food', 'Before Food'),
        ('after_food', 'After Food'),
        ('with_food', 'With Food'),
        ('any_time', 'Any Time'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='medicines')
    prescription = models.ForeignKey(Prescription, on_delete=models.SET_NULL, null=True, blank=True, related_name='medicines')
    medicine_name = models.CharField(max_length=150)
    dosage = models.CharField(max_length=80)
    frequency = models.CharField(max_length=80)
    food_instruction = models.CharField(max_length=40, choices=FOOD_CHOICES, default='after_food')
    start_date = models.DateField(default=date.today)
    end_date = models.DateField(null=True, blank=True)
    additional_instructions = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)
    is_archived = models.BooleanField(default=False, db_index=True)
    stock_quantity = models.IntegerField(default=0)
    refill_threshold = models.IntegerField(default=5)
    expiry_date = models.DateField(null=True, blank=True)
    units_per_dose = models.DecimalField(max_digits=10, decimal_places=3, null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.medicine_name} ({self.dosage})'


class InventoryBatch(models.Model):
    FORM_CHOICES = [
        ('tablet', 'Tablet'),
        ('capsule', 'Capsule'),
        ('syrup', 'Syrup'),
        ('injection', 'Injection'),
        ('drops', 'Drops'),
        ('ointment', 'Ointment'),
        ('inhaler', 'Inhaler'),
        ('other', 'Other'),
    ]
    UNIT_CHOICES = [
        ('tablets', 'Tablets'),
        ('capsules', 'Capsules'),
        ('ml', 'mL'),
        ('bottles', 'Bottles'),
        ('vials', 'Vials'),
        ('ampoules', 'Ampoules'),
        ('sachets', 'Sachets'),
        ('units', 'Units'),
        ('other', 'Other'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='inventory_batches')
    medicine = models.ForeignKey(
        Medicine, on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_batches'
    )
    prescription = models.ForeignKey(
        Prescription, on_delete=models.SET_NULL, null=True, blank=True, related_name='inventory_batches'
    )
    medicine_name = models.CharField(max_length=150)
    generic_name = models.CharField(max_length=150, blank=True, default='')
    batch_number = models.CharField(max_length=80, blank=True, default='')
    medicine_form = models.CharField(max_length=20, choices=FORM_CHOICES, default='tablet')
    quantity_purchased = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    current_quantity = models.DecimalField(max_digits=12, decimal_places=3, default=0)
    unit = models.CharField(max_length=20, choices=UNIT_CHOICES, default='tablets')
    purchase_date = models.DateField(default=date.today)
    expiry_date = models.DateField(null=True, blank=True)
    low_stock_threshold = models.DecimalField(max_digits=12, decimal_places=3, default=5)
    notes = models.TextField(blank=True, default='')
    creation_key = models.UUIDField(default=uuid.uuid4, editable=False)
    is_archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['medicine_name', 'expiry_date', 'batch_number']
        constraints = [
            models.UniqueConstraint(fields=['user', 'creation_key'], name='inv_batch_create_key'),
            models.CheckConstraint(condition=Q(quantity_purchased__gte=0), name='inv_batch_purchased_nonneg'),
            models.CheckConstraint(condition=Q(current_quantity__gte=0), name='inv_batch_current_nonneg'),
            models.CheckConstraint(condition=Q(low_stock_threshold__gte=0), name='inv_batch_threshold_nonneg'),
            models.CheckConstraint(
                condition=Q(expiry_date__isnull=True) | Q(expiry_date__gte=F('purchase_date')),
                name='inv_batch_expiry_after_purchase',
            ),
        ]
        indexes = [
            models.Index(fields=['user', 'medicine_name'], name='inv_batch_user_name'),
            models.Index(fields=['user', 'is_archived', 'expiry_date'], name='inv_batch_expiry_lookup'),
        ]

    def __str__(self):
        return f'{self.medicine_name} ({self.batch_number or "unbatched"})'


class InventoryTransaction(models.Model):
    TYPE_CHOICES = [
        ('purchase', 'Stock added'),
        ('usage', 'Medicine used'),
        ('adjustment_in', 'Manual increase'),
        ('adjustment_out', 'Manual decrease'),
    ]

    batch = models.ForeignKey(InventoryBatch, on_delete=models.CASCADE, related_name='transactions')
    transaction_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    quantity = models.DecimalField(max_digits=12, decimal_places=3)
    quantity_before = models.DecimalField(max_digits=12, decimal_places=3)
    quantity_after = models.DecimalField(max_digits=12, decimal_places=3)
    reason = models.CharField(max_length=240, blank=True, default='')
    idempotency_key = models.UUIDField(default=uuid.uuid4)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        constraints = [
            models.UniqueConstraint(
                fields=['batch', 'idempotency_key'],
                name='inv_tx_idempotency_key',
            ),
            models.CheckConstraint(condition=Q(quantity__gt=0), name='inv_tx_quantity_positive'),
            models.CheckConstraint(condition=Q(quantity_before__gte=0), name='inv_tx_before_nonneg'),
            models.CheckConstraint(condition=Q(quantity_after__gte=0), name='inv_tx_after_nonneg'),
            models.CheckConstraint(
                condition=(
                    Q(
                        transaction_type__in=['purchase', 'adjustment_in'],
                        quantity_after=F('quantity_before') + F('quantity'),
                    )
                    | Q(
                        transaction_type__in=['usage', 'adjustment_out'],
                        quantity_after=F('quantity_before') - F('quantity'),
                    )
                ),
                name='inv_tx_quantity_consistent',
            ),
        ]
        indexes = [models.Index(fields=['batch', '-created_at'], name='inv_tx_history_lookup')]

    def __str__(self):
        return f'{self.get_transaction_type_display()}: {self.quantity} ({self.batch})'


class InventoryAlert(models.Model):
    TYPE_CHOICES = [
        ('low_stock', 'Low stock'),
        ('expiring_7', 'Expiring within 7 days'),
        ('expiring_30', 'Expiring within 30 days'),
        ('expired', 'Expired'),
    ]

    batch = models.ForeignKey(InventoryBatch, on_delete=models.CASCADE, related_name='alerts')
    alert_type = models.CharField(max_length=20, choices=TYPE_CHOICES)
    message = models.CharField(max_length=255)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']
        constraints = [
            models.UniqueConstraint(fields=['batch', 'alert_type'], name='inv_alert_batch_type'),
        ]
        indexes = [models.Index(fields=['batch', 'is_active'], name='inv_alert_active_lookup')]

    def __str__(self):
        return self.message


class MedicineSchedule(models.Model):
    PERIOD_CHOICES = [
        ('morning', 'Morning'),
        ('afternoon', 'Afternoon'),
        ('night', 'Night'),
        ('custom', 'Custom'),
    ]

    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name='schedules')
    period_label = models.CharField(max_length=30, choices=PERIOD_CHOICES, default='morning')
    scheduled_time = models.CharField(max_length=5)  # HH:MM
    reminder_enabled = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['medicine', 'scheduled_time'], name='uq_medicine_scheduled_time')
        ]

    def __str__(self):
        return f'{self.medicine.medicine_name} @ {self.scheduled_time}'


class DoseRecord(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('taken', 'Taken'),
        ('not_taken', 'Skipped'),
        ('missed', 'Missed'),
        ('unacknowledged', 'Unacknowledged'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='dose_records')
    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name='dose_records')
    schedule = models.ForeignKey(
        MedicineSchedule,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='dose_records',
    )
    scheduled_date = models.DateField(db_index=True)
    scheduled_time = models.CharField(max_length=5)
    status = models.CharField(max_length=30, choices=STATUS_CHOICES, default='pending')
    response_time = models.DateTimeField(null=True, blank=True)
    reminder_sent_at = models.DateTimeField(null=True, blank=True)
    snoozed_until = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['user', 'medicine', 'scheduled_date', 'scheduled_time'],
                name='uq_user_med_date_time',
            ),
            models.UniqueConstraint(
                fields=['user', 'medicine', 'schedule', 'scheduled_date'],
                condition=Q(schedule__isnull=False),
                name='uq_dose_schedule_day',
            ),
        ]

    def __str__(self):
        return f'{self.medicine.medicine_name} {self.scheduled_date} {self.scheduled_time} ({self.status})'


class CaregiverLink(models.Model):
    STATUS_CHOICES = [
        ('pending_code', 'Pending Code'),
        ('pending_approval', 'Pending Approval'),
        ('approved', 'Approved'),
        ('revoked', 'Revoked'),
    ]

    elderly_user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='caregiver_links_as_elderly')
    caregiver_user = models.ForeignKey(
        User, on_delete=models.CASCADE, null=True, blank=True, related_name='caregiver_links_as_caregiver'
    )
    invitation_code = models.CharField(max_length=32, unique=True, db_index=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending_code')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.elderly_user.name} -> {self.caregiver_user.name if self.caregiver_user else "Unclaimed"} ({self.status})'


class Notification(models.Model):
    recipient = models.ForeignKey(User, on_delete=models.CASCADE, related_name='notifications')
    related_user = models.ForeignKey(User, on_delete=models.CASCADE, null=True, blank=True, related_name='related_notifications')
    medicine = models.ForeignKey(Medicine, on_delete=models.SET_NULL, null=True, blank=True)
    dose_record = models.ForeignKey(DoseRecord, on_delete=models.SET_NULL, null=True, blank=True)
    notification_type = models.CharField(max_length=40)
    message = models.TextField()
    is_read = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.recipient.email}: {self.notification_type}'


class UserSettings(models.Model):
    VOICE_CHOICES = [('off', 'Off'), ('en', 'English'), ('ml', 'Malayalam')]
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='settings')
    language = models.CharField(max_length=10, default='en')
    notify_caregiver_on_taken = models.BooleanField(default=False)
    notify_caregiver_on_not_taken = models.BooleanField(default=True)
    notify_caregiver_on_missed = models.BooleanField(default=False)
    voice_reminders_enabled = models.BooleanField(default=True)
    voice_language = models.CharField(max_length=3, choices=VOICE_CHOICES, default='off')
    browser_notifications_enabled = models.BooleanField(default=True)
    reminder_grace_period = models.IntegerField(default=30)

    def __str__(self):
        return f'Settings for {self.user.email}'


class MedicineReminder(models.Model):
    FREQUENCY_CHOICES = [
        ('daily', 'Daily'),
        ('weekdays', 'Selected weekdays'),
    ]
    NOTIFICATION_CHOICES = [
        ('sms', 'SMS'),
        ('whatsapp', 'WhatsApp'),
        ('both', 'SMS and WhatsApp'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='medicine_reminders')
    medicine = models.ForeignKey(
        Medicine,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='sms_reminders',
    )
    medicine_name = models.CharField(max_length=150)
    dosage = models.CharField(max_length=80)
    reminder_time = models.TimeField()
    start_date = models.DateField(default=india_today)
    end_date = models.DateField(null=True, blank=True)
    frequency = models.CharField(max_length=12, choices=FREQUENCY_CHOICES, default='daily')
    weekdays = models.JSONField(default=list, blank=True)
    instructions = models.CharField(
        max_length=40, choices=Medicine.FOOD_CHOICES, default='after_food'
    )
    notification_type = models.CharField(
        max_length=12, choices=NOTIFICATION_CHOICES, default='sms'
    )
    is_paused = models.BooleanField(default=False)
    is_deleted = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=india_now_naive)
    updated_at = models.DateTimeField(default=india_now_naive)

    class Meta:
        ordering = ['reminder_time', 'medicine_name']
        constraints = [
            models.CheckConstraint(
                condition=Q(end_date__isnull=True) | Q(end_date__gte=F('start_date')),
                name='rmd_end_after_start',
            ),
        ]
        indexes = [
            models.Index(
                fields=['user', 'is_paused', 'is_deleted', 'reminder_time'],
                name='rmd_user_active_time',
            ),
            models.Index(fields=['user', 'start_date', 'end_date'], name='rmd_user_date_range'),
        ]

    def __str__(self):
        return f'{self.medicine_name} at {self.reminder_time}'

    @property
    def weekdays_display(self):
        labels = ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')
        return ', '.join(labels[day] for day in self.weekdays if isinstance(day, int) and 0 <= day < 7)


class NotificationPreferences(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='notification_preferences')
    phone_number = models.CharField(max_length=16, blank=True, default='')
    phone_verified_at = models.DateTimeField(null=True, blank=True)
    sms_enabled = models.BooleanField(default=False)
    include_medicine_name_in_sms = models.BooleanField(default=False)
    sms_consent_at = models.DateTimeField(null=True, blank=True)
    sms_revoked_at = models.DateTimeField(null=True, blank=True)
    whatsapp_enabled = models.BooleanField(default=False)
    whatsapp_consent_at = models.DateTimeField(null=True, blank=True)
    whatsapp_revoked_at = models.DateTimeField(null=True, blank=True)
    updated_at = models.DateTimeField(default=india_now_naive)

    def __str__(self):
        return f'Notification preferences for {self.user.email}'


class PhoneVerification(models.Model):
    DELIVERY_CHOICES = [
        ('pending', 'Pending'),
        ('sent', 'Accepted by Twilio'),
        ('delivered', 'Delivered'),
        ('failed', 'Failed'),
        ('unknown', 'Delivery outcome unknown'),
        ('simulated', 'Simulated (test mode)'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='phone_verifications')
    phone_number = models.CharField(max_length=16)
    code_hash = models.CharField(max_length=128, blank=True, default='')
    expires_at = models.DateTimeField()
    attempt_count = models.PositiveSmallIntegerField(default=0)
    twilio_message_sid = models.CharField(max_length=40, blank=True, default='')
    twilio_verification_sid = models.CharField(max_length=40, blank=True, default='')
    delivery_status = models.CharField(max_length=12, choices=DELIVERY_CHOICES, default='pending')
    delivery_error_code = models.CharField(max_length=30, blank=True, default='')
    verified_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(default=india_now_naive)

    class Meta:
        ordering = ['-created_at']
        indexes = [
            models.Index(fields=['user', '-created_at'], name='phoneverify_user_recent'),
        ]

    def __str__(self):
        return f'Phone verification for user {self.user_id}'


class ReminderNotificationLog(models.Model):
    EVENT_CHOICES = [('reminder', 'Medicine reminder'), ('low_stock', 'Low stock alert'), ('expiry', 'Expiry alert')]
    CHANNEL_CHOICES = [
        ('sms', 'SMS'),
        ('whatsapp', 'WhatsApp'),
    ]
    STATUS_CHOICES = [
        ('sending', 'Sending'),
        ('sent', 'Accepted by Twilio'),
        ('delivered', 'Delivered'),
        ('failed', 'Failed'),
        ('skipped', 'Skipped'),
        ('simulated', 'Simulated (test mode)'),
        ('unknown', 'Delivery outcome unknown'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reminder_notification_logs')
    reminder = models.ForeignKey(
        MedicineReminder, on_delete=models.SET_NULL, null=True, blank=True, related_name='notification_logs'
    )
    event_type = models.CharField(max_length=16, choices=EVENT_CHOICES, default='reminder')
    dedupe_key = models.CharField(max_length=100, blank=True, default='')
    medicine_name = models.CharField(max_length=150)
    dosage = models.CharField(max_length=80)
    occurrence_at = models.DateTimeField()
    channel = models.CharField(max_length=12, choices=CHANNEL_CHOICES)
    attempt_number = models.PositiveSmallIntegerField(default=1)
    is_test = models.BooleanField(default=False)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default='sending')
    retryable = models.BooleanField(default=False)
    twilio_message_sid = models.CharField(max_length=40, null=True, blank=True, unique=True)
    provider_status = models.CharField(max_length=30, blank=True, default='')
    error_code = models.CharField(max_length=30, blank=True, default='')
    error_message = models.CharField(max_length=255, blank=True, default='')
    attempted_at = models.DateTimeField(default=india_now_naive)
    updated_at = models.DateTimeField(default=india_now_naive)

    class Meta:
        ordering = ['-occurrence_at', '-attempt_number']
        constraints = [
            models.UniqueConstraint(
                fields=['reminder', 'occurrence_at', 'channel', 'attempt_number'],
                name='uq_rmd_occ_channel_try',
            ),
            models.CheckConstraint(condition=Q(attempt_number__gte=1), name='rmd_log_try_positive'),
            models.UniqueConstraint(fields=['user', 'dedupe_key'], condition=~Q(dedupe_key=''), name='uq_rmdlog_user_dedupe'),
        ]
        indexes = [
            models.Index(fields=['user', '-attempted_at'], name='rmdlog_user_recent'),
            models.Index(fields=['reminder', 'occurrence_at', 'channel'], name='rmdlog_occurrence'),
        ]

    def __str__(self):
        return f'{self.channel} {self.status} for {self.medicine_name}'


class ReminderNotificationDelivery(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reminder_deliveries')
    reminder = models.ForeignKey(
        MedicineReminder,
        on_delete=models.CASCADE,
        related_name='notification_deliveries',
    )
    occurrence_at = models.DateTimeField()
    channel = models.CharField(max_length=12, choices=ReminderNotificationLog.CHANNEL_CHOICES)
    attempt_number = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(
        max_length=12,
        choices=ReminderNotificationLog.STATUS_CHOICES,
        default='sending',
    )
    retryable = models.BooleanField(default=False)
    created_at = models.DateTimeField(default=india_now_naive)
    updated_at = models.DateTimeField(default=india_now_naive)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['reminder', 'occurrence_at', 'channel'],
                name='uq_rmd_delivery_occ_channel',
            ),
        ]


class Workspace(models.Model):
    TYPE_CHOICES = [
        ('family', 'Family Workspace'),
        ('organisation', 'Care Organisation'),
    ]
    name = models.CharField(max_length=150)
    workspace_type = models.CharField(max_length=20, choices=TYPE_CHOICES, default='family')
    owner = models.ForeignKey(User, on_delete=models.CASCADE, related_name='owned_workspaces')
    is_suspended = models.BooleanField(default=False)
    suspension_reason = models.CharField(max_length=255, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.name} ({self.workspace_type})'


class WorkspaceMembership(models.Model):
    ROLE_CHOICES = [
        ('owner', 'Owner'),
        ('admin', 'Organisation Admin'),
        ('caregiver', 'Caregiver'),
        ('patient', 'Patient'),
    ]
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name='memberships')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='workspace_memberships')
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='patient')
    joined_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['workspace', 'user'], name='uq_workspace_user')
        ]


class PatientProfile(models.Model):
    workspace = models.ForeignKey(Workspace, on_delete=models.CASCADE, related_name='patients')
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='patient_profiles')
    full_name = models.CharField(max_length=120)
    date_of_birth = models.DateField(null=True, blank=True)
    emergency_contact_name = models.CharField(max_length=120, blank=True, default='')
    emergency_contact_phone = models.CharField(max_length=30, blank=True, default='')
    care_notes = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.full_name


class DoctorAppointment(models.Model):
    STATUS_CHOICES = [
        ('scheduled', 'Scheduled'),
        ('completed', 'Completed'),
        ('cancelled', 'Cancelled'),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='appointments')
    patient = models.ForeignKey(PatientProfile, on_delete=models.SET_NULL, null=True, blank=True, related_name='appointments')
    doctor_name = models.CharField(max_length=120)
    specialty = models.CharField(max_length=120, blank=True, default='')
    contact_phone = models.CharField(max_length=30, blank=True, default='')
    appointment_datetime = models.DateTimeField()
    follow_up_date = models.DateField(null=True, blank=True)
    visit_notes = models.TextField(blank=True, default='')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='scheduled')
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'Dr. {self.doctor_name} ({self.appointment_datetime})'


class SubscriptionPlan(models.Model):
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=80)
    monthly_price_inr = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    annual_price_inr = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    max_patients = models.IntegerField(default=1)
    max_caregivers = models.IntegerField(default=1)
    features_summary = models.TextField(blank=True, default='')
    is_active = models.BooleanField(default=True)

    def __str__(self):
        return self.name


class Subscription(models.Model):
    STATUS_CHOICES = [
        ('active', 'Active'),
        ('pending_payment', 'Pending Payment'),
        ('past_due', 'Past Due'),
        ('cancelled', 'Cancelled'),
        ('expired', 'Expired'),
    ]
    BILLING_CHOICES = [
        ('monthly', 'Monthly'),
        ('annual', 'Annual'),
    ]
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='subscriptions')
    plan = models.ForeignKey(SubscriptionPlan, on_delete=models.PROTECT)
    billing_cycle = models.CharField(max_length=20, choices=BILLING_CHOICES, default='monthly')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='active')
    started_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(null=True, blank=True)


class PaymentRecord(models.Model):
    STATUS_CHOICES = [
        ('pending', 'Pending'),
        ('verified', 'Verified'),
        ('failed', 'Failed'),
    ]
    subscription = models.ForeignKey(Subscription, on_delete=models.CASCADE, related_name='payments')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='payments')
    gateway = models.CharField(max_length=30, default='razorpay')
    gateway_order_id = models.CharField(max_length=120, unique=True)
    gateway_payment_id = models.CharField(max_length=120, blank=True, default='')
    amount_inr = models.DecimalField(max_digits=10, decimal_places=2)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='pending')
    created_at = models.DateTimeField(auto_now_add=True)


class SupportTicket(models.Model):
    STATUS_CHOICES = [
        ('open', 'Open'),
        ('in_progress', 'In Progress'),
        ('resolved', 'Resolved'),
    ]
    PRIORITY_CHOICES = [
        ('low', 'Low'),
        ('normal', 'Normal'),
        ('high', 'High'),
    ]
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name='support_tickets')
    email = models.EmailField()
    subject = models.CharField(max_length=180)
    message = models.TextField()
    priority = models.CharField(max_length=20, choices=PRIORITY_CHOICES, default='normal')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default='open')
    admin_reply = models.TextField(blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)


class AuditLog(models.Model):
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True)
    action = models.CharField(max_length=120)
    target_type = models.CharField(max_length=80, blank=True, default='')
    target_id = models.CharField(max_length=80, blank=True, default='')
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

