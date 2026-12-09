import csv
import hashlib
import hmac
import json
import os
import uuid
from datetime import date, datetime, timedelta

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from core.models import (
    AuditLog,
    CaregiverLink,
    DoctorAppointment,
    DoseRecord,
    Medicine,
    PatientProfile,
    PaymentRecord,
    Prescription,
    Subscription,
    SubscriptionPlan,
    SupportTicket,
    User,
    Workspace,
    WorkspaceMembership,
)


def _log_audit(request, action: str, target_type: str = '', target_id: str = ''):
    AuditLog.objects.create(
        user=request.user if request.user.is_authenticated else None,
        action=action,
        target_type=target_type,
        target_id=str(target_id),
        ip_address=request.META.get('REMOTE_ADDR'),
    )


def _ensure_default_plans():
    if SubscriptionPlan.objects.exists():
        return
    SubscriptionPlan.objects.bulk_create([
        SubscriptionPlan(
            slug='free',
            name='Free',
            monthly_price_inr=0,
            annual_price_inr=0,
            max_patients=1,
            max_caregivers=1,
            features_summary='1 Patient, 1 Caregiver, Tesseract + Handwriting OCR, Daily Reminders & History',
        ),
        SubscriptionPlan(
            slug='family-premium',
            name='Family Premium',
            monthly_price_inr=299,
            annual_price_inr=2990,
            max_patients=5,
            max_caregivers=5,
            features_summary='Up to 5 Patients & 5 Caregivers, Refill & Expiry Alerts, Adherence Reports & CSV Export',
        ),
        SubscriptionPlan(
            slug='care-organisation',
            name='Care Organisation',
            monthly_price_inr=1999,
            annual_price_inr=19990,
            max_patients=100,
            max_caregivers=50,
            features_summary='Organisation Workspace, Multi-Patient & Staff Management, Priority Support & Audit Logs',
        ),
    ])


def _get_or_create_workspace(user: User) -> Workspace:
    membership = WorkspaceMembership.objects.filter(user=user).select_related('workspace').first()
    if membership:
        return membership.workspace
    ws = Workspace.objects.create(name=f"{user.name}'s Family", workspace_type='family', owner=user)
    WorkspaceMembership.objects.create(workspace=ws, user=user, role='owner')
    return ws


# --- Public Marketing Website ---

def about_view(request):
    return render(request, 'public/about.html')


def features_view(request):
    return render(request, 'public/features.html')


def pricing_view(request):
    _ensure_default_plans()
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by('monthly_price_inr')
    return render(request, 'public/pricing.html', {'plans': plans})


def how_it_works_view(request):
    return render(request, 'public/how_it_works.html')


def faq_view(request):
    return render(request, 'public/faq.html')


def privacy_view(request):
    return render(request, 'public/privacy.html')


def terms_view(request):
    return render(request, 'public/terms.html')


def contact_view(request):
    if request.method == 'POST':
        email = request.POST.get('email', '').strip()
        subject = request.POST.get('subject', '').strip()
        message = request.POST.get('message', '').strip()
        if not email or not subject or not message:
            messages.error(request, 'All contact fields are required.')
        else:
            SupportTicket.objects.create(
                user=request.user if request.user.is_authenticated else None,
                email=email,
                subject=subject,
                message=message,
                priority='normal',
            )
            messages.success(request, 'Your inquiry has been submitted. Our support team will respond shortly.')
            return redirect('contact')
    return render(request, 'public/contact.html')


# --- Patient Profiles (Tenant Isolated) ---

@login_required
def patients_index(request):
    ws = _get_or_create_workspace(request.user)
    patients = PatientProfile.objects.filter(workspace=ws).order_by('-created_at')
    return render(request, 'saas/patients.html', {'workspace': ws, 'patients': patients})


@login_required
@require_POST
def patients_add(request):
    ws = _get_or_create_workspace(request.user)
    full_name = request.POST.get('full_name', '').strip()
    dob_str = request.POST.get('date_of_birth', '').strip()
    ec_name = request.POST.get('emergency_contact_name', '').strip()
    ec_phone = request.POST.get('emergency_contact_phone', '').strip()
    care_notes = request.POST.get('care_notes', '').strip()

    if not full_name:
        messages.error(request, 'Patient full name is required.')
        return redirect('patients_index')

    dob = None
    if dob_str:
        try:
            dob = datetime.strptime(dob_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    patient = PatientProfile.objects.create(
        workspace=ws,
        user=request.user,
        full_name=full_name,
        date_of_birth=dob,
        emergency_contact_name=ec_name,
        emergency_contact_phone=ec_phone,
        care_notes=care_notes,
    )
    _log_audit(request, 'patient_created', 'PatientProfile', patient.id)
    messages.success(request, f'Patient profile for {full_name} created.')
    return redirect('patients_index')


@login_required
def patients_detail(request, patient_id):
    ws = _get_or_create_workspace(request.user)
    patient = get_object_or_404(PatientProfile, id=patient_id, workspace=ws)
    appointments = DoctorAppointment.objects.filter(patient=patient).order_by('-appointment_datetime')
    return render(request, 'saas/patient_detail.html', {'patient': patient, 'appointments': appointments})


# --- Doctor Appointments ---

@login_required
def appointments_index(request):
    ws = _get_or_create_workspace(request.user)
    appointments = DoctorAppointment.objects.filter(user=request.user).select_related('patient').order_by('-appointment_datetime')
    patients = PatientProfile.objects.filter(workspace=ws)
    return render(request, 'saas/appointments.html', {'appointments': appointments, 'patients': patients})


@login_required
@require_POST
def appointments_add(request):
    ws = _get_or_create_workspace(request.user)
    doctor_name = request.POST.get('doctor_name', '').strip()
    specialty = request.POST.get('specialty', '').strip()
    contact_phone = request.POST.get('contact_phone', '').strip()
    dt_str = request.POST.get('appointment_datetime', '').strip()
    follow_up_str = request.POST.get('follow_up_date', '').strip()
    patient_id = request.POST.get('patient_id', '').strip()
    visit_notes = request.POST.get('visit_notes', '').strip()

    if not doctor_name or not dt_str:
        messages.error(request, 'Doctor name and appointment date/time are required.')
        return redirect('appointments_index')

    try:
        appt_dt = datetime.strptime(dt_str, '%Y-%m-%dT%H:%M')
    except ValueError:
        messages.error(request, 'Invalid appointment date/time format.')
        return redirect('appointments_index')

    follow_up = None
    if follow_up_str:
        try:
            follow_up = datetime.strptime(follow_up_str, '%Y-%m-%d').date()
        except ValueError:
            pass

    patient = PatientProfile.objects.filter(id=int(patient_id), workspace=ws).first() if patient_id.isdigit() else None
    DoctorAppointment.objects.create(
        user=request.user,
        patient=patient,
        doctor_name=doctor_name,
        specialty=specialty,
        contact_phone=contact_phone,
        appointment_datetime=appt_dt,
        follow_up_date=follow_up,
        visit_notes=visit_notes,
    )
    messages.success(request, f'Appointment with Dr. {doctor_name} scheduled.')
    return redirect('appointments_index')


@login_required
@require_POST
def appointments_complete(request, appt_id):
    appt = get_object_or_404(DoctorAppointment, id=appt_id, user=request.user)
    appt.status = 'completed'
    appt.save(update_fields=['status'])
    messages.success(request, 'Appointment marked as completed.')
    return redirect('appointments_index')


# --- Reports & Analytics (CSV Export) ---

@login_required
def reports_index(request):
    today = date.today()
    last_30 = today - timedelta(days=30)
    doses = DoseRecord.objects.filter(user=request.user, scheduled_date__gte=last_30)
    total = doses.count()
    taken = doses.filter(status='taken').count()
    not_taken = doses.filter(status='not_taken').count()
    missed = doses.filter(status__in=['missed', 'unacknowledged']).count()
    adherence_pct = round((taken / total) * 100, 1) if total > 0 else 0.0

    low_stock_meds = [
        m for m in Medicine.objects.filter(user=request.user, is_active=True)
        if m.stock_quantity > 0 and m.stock_quantity <= m.refill_threshold
    ]
    expiring_meds = Medicine.objects.filter(
        user=request.user,
        is_active=True,
        expiry_date__isnull=False,
        expiry_date__lte=today + timedelta(days=30),
    )

    return render(request, 'saas/reports.html', {
        'total': total,
        'taken': taken,
        'not_taken': not_taken,
        'missed': missed,
        'adherence_pct': adherence_pct,
        'low_stock_meds': low_stock_meds,
        'expiring_meds': expiring_meds,
    })


@login_required
def reports_export_csv(request):
    records = (
        DoseRecord.objects.filter(user=request.user)
        .select_related('medicine')
        .order_by('-scheduled_date', '-scheduled_time')
    )
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="medicare_adherence_report.csv"'
    writer = csv.writer(response)
    writer.writerow(['Date', 'Medicine', 'Dosage', 'Scheduled Time', 'Status', 'Response Time'])
    for r in records:
        writer.writerow([
            r.scheduled_date,
            r.medicine.medicine_name,
            r.medicine.dosage,
            r.scheduled_time,
            r.status,
            r.response_time.strftime('%Y-%m-%d %H:%M') if r.response_time else '',
        ])
    _log_audit(request, 'report_exported_csv', 'DoseRecord', str(request.user.id))
    return response


# --- SaaS Subscriptions & Payment Verification ---

@login_required
def subscriptions_index(request):
    _ensure_default_plans()
    plans = SubscriptionPlan.objects.filter(is_active=True).order_by('monthly_price_inr')
    current_sub = Subscription.objects.filter(user=request.user).select_related('plan').order_by('-started_at').first()
    payments = PaymentRecord.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'saas/subscriptions.html', {
        'plans': plans,
        'current_sub': current_sub,
        'payments': payments,
    })


@login_required
@require_POST
def subscriptions_select(request, slug):
    _ensure_default_plans()
    plan = get_object_or_404(SubscriptionPlan, slug=slug, is_active=True)
    billing_cycle = request.POST.get('billing_cycle', 'monthly')
    if billing_cycle not in ('monthly', 'annual'):
        billing_cycle = 'monthly'

    if plan.monthly_price_inr == 0:
        Subscription.objects.filter(user=request.user, status='active').update(status='cancelled')
        Subscription.objects.create(user=request.user, plan=plan, billing_cycle=billing_cycle, status='active')
        _log_audit(request, 'subscription_activated_free', 'SubscriptionPlan', plan.slug)
        messages.success(request, f'Activated {plan.name} plan.')
        return redirect('subscriptions_index')

    amount = plan.annual_price_inr if billing_cycle == 'annual' else plan.monthly_price_inr
    sub = Subscription.objects.create(user=request.user, plan=plan, billing_cycle=billing_cycle, status='pending_payment')
    order_id = f'order_{uuid.uuid4().hex[:14]}'
    PaymentRecord.objects.create(
        subscription=sub,
        user=request.user,
        gateway='razorpay',
        gateway_order_id=order_id,
        amount_inr=amount,
        status='pending',
    )
    messages.info(
        request,
        f'Order {order_id} created for {plan.name} (INR {amount}). Paid plans activate only after server-verified payment gateway webhook.',
    )
    return redirect('subscriptions_index')


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    """Verify Razorpay webhook HMAC-SHA256 signature before activating any paid subscription."""
    secret = os.environ.get('RAZORPAY_WEBHOOK_SECRET', '')
    sig = request.META.get('HTTP_X_RAZORPAY_SIGNATURE', '')
    if not secret or not sig:
        return JsonResponse({'error': 'Webhook secret or signature missing'}, status=400)

    expected = hmac.new(secret.encode(), request.body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, sig):
        return JsonResponse({'error': 'Invalid signature'}, status=403)

    payload = json.loads(request.body.decode('utf-8'))
    order_id = payload.get('payload', {}).get('payment', {}).get('entity', {}).get('order_id')
    payment_id = payload.get('payload', {}).get('payment', {}).get('entity', {}).get('id', '')
    if not order_id:
        return JsonResponse({'status': 'ignored'})

    payment = PaymentRecord.objects.filter(gateway_order_id=order_id).select_related('subscription').first()
    if payment and payment.status != 'verified':
        payment.status = 'verified'
        payment.gateway_payment_id = payment_id
        payment.save(update_fields=['status', 'gateway_payment_id'])
        sub = payment.subscription
        sub.status = 'active'
        sub.expires_at = datetime.now() + timedelta(days=365 if sub.billing_cycle == 'annual' else 30)
        sub.save(update_fields=['status', 'expires_at'])
    return JsonResponse({'status': 'ok'})


# --- Customer Support Centre ---

@login_required
def support_index(request):
    tickets = SupportTicket.objects.filter(user=request.user).order_by('-created_at')
    return render(request, 'saas/support.html', {'tickets': tickets})


@login_required
@require_POST
def support_create(request):
    subject = request.POST.get('subject', '').strip()
    message = request.POST.get('message', '').strip()
    priority = request.POST.get('priority', 'normal')
    if priority not in ('low', 'normal', 'high'):
        priority = 'normal'
    if not subject or not message:
        messages.error(request, 'Subject and message are required.')
        return redirect('support_index')
    SupportTicket.objects.create(
        user=request.user,
        email=request.user.email,
        subject=subject,
        message=message,
        priority=priority,
    )
    messages.success(request, 'Support ticket created.')
    return redirect('support_index')


# --- Organisation & Super Admin Dashboards ---

@login_required
def org_dashboard(request):
    ws = _get_or_create_workspace(request.user)
    members = WorkspaceMembership.objects.filter(workspace=ws).select_related('user')
    patients = PatientProfile.objects.filter(workspace=ws)
    return render(request, 'saas/org_dashboard.html', {
        'workspace': ws,
        'members': members,
        'patients': patients,
    })


@login_required
def platform_admin(request):
    if not request.user.is_superuser:
        messages.error(request, 'Platform owner access required.')
        return redirect('dashboard')

    _ensure_default_plans()
    total_users = User.objects.count()
    total_patients = PatientProfile.objects.count()
    active_subs = Subscription.objects.filter(status='active').count()
    paid_subs = Subscription.objects.filter(status='active', plan__monthly_price_inr__gt=0).count()
    open_tickets = SupportTicket.objects.filter(status__in=['open', 'in_progress']).count()
    recent_payments = PaymentRecord.objects.order_by('-created_at')[:15]
    tickets = SupportTicket.objects.order_by('-created_at')[:15]

    return render(request, 'saas/platform_admin.html', {
        'total_users': total_users,
        'total_patients': total_patients,
        'active_subs': active_subs,
        'paid_subs': paid_subs,
        'open_tickets': open_tickets,
        'recent_payments': recent_payments,
        'tickets': tickets,
    })


# --- Privacy Data Export ---

@login_required
def export_account_data(request):
    data = {
        'user': {
            'name': request.user.name,
            'email': request.user.email,
            'phone': request.user.phone,
            'role': request.user.role,
            'language': request.user.language,
        },
        'medicines': list(
            Medicine.objects.filter(user=request.user).values(
                'medicine_name', 'dosage', 'frequency', 'food_instruction', 'start_date', 'end_date', 'is_active'
            )
        ),
        'prescriptions': list(
            Prescription.objects.filter(user=request.user).values(
                'original_filename', 'processing_status', 'upload_date'
            )
        ),
        'dose_records': list(
            DoseRecord.objects.filter(user=request.user).values(
                'scheduled_date', 'scheduled_time', 'status', 'response_time'
            )
        ),
    }
    _log_audit(request, 'account_data_exported', 'User', str(request.user.id))
    response = HttpResponse(json.dumps(data, default=str, indent=2), content_type='application/json')
    response['Content-Disposition'] = 'attachment; filename="medicare_elder_data_export.json"'
    return response


# --- Emergency SOS ---

@login_required
def sos_view(request):
    ws = _get_or_create_workspace(request.user)
    patients = PatientProfile.objects.filter(workspace=ws).exclude(emergency_contact_phone='')
    caregivers = CaregiverLink.objects.filter(elderly_user=request.user, status='approved').select_related('caregiver_user')
    return render(request, 'saas/sos.html', {'patients': patients, 'caregivers': caregivers})


@login_required
@require_POST
def sos_trigger(request):
    from core.models import Notification
    links = CaregiverLink.objects.filter(elderly_user=request.user, status='approved', caregiver_user__isnull=False)
    notified = 0
    for link in links:
        Notification.objects.create(
            recipient=link.caregiver_user,
            related_user=request.user,
            notification_type='emergency_sos',
            message=f'URGENT SOS: {request.user.name} ({request.user.phone}) triggered an emergency alert!',
        )
        notified += 1
    _log_audit(request, 'emergency_sos_triggered', 'User', str(request.user.id))
    if notified:
        messages.error(request, f'SOS Emergency Alert sent to {notified} approved caregiver(s)!')
    else:
        messages.warning(request, 'SOS logged. No approved caregivers are linked yet — please call 108 / 112 or your emergency contact directly.')
    return redirect('sos_view')
