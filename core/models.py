from datetime import date
from django.contrib.auth.models import AbstractUser, BaseUserManager
from django.db import models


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
    stock_quantity = models.IntegerField(default=0)
    refill_threshold = models.IntegerField(default=5)
    expiry_date = models.DateField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f'{self.medicine_name} ({self.dosage})'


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
        ('not_taken', 'Not Taken'),
        ('missed', 'Missed'),
        ('unacknowledged', 'Unacknowledged'),
    ]

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='dose_records')
    medicine = models.ForeignKey(Medicine, on_delete=models.CASCADE, related_name='dose_records')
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
            )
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
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='settings')
    language = models.CharField(max_length=10, default='en')
    notify_caregiver_on_taken = models.BooleanField(default=False)
    notify_caregiver_on_not_taken = models.BooleanField(default=True)
    notify_caregiver_on_missed = models.BooleanField(default=True)
    voice_reminders_enabled = models.BooleanField(default=True)
    browser_notifications_enabled = models.BooleanField(default=True)
    reminder_grace_period = models.IntegerField(default=30)

    def __str__(self):
        return f'Settings for {self.user.email}'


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

