from core.models import DoseRecord, Notification, UserSettings
from core.time_utils import india_today
from core.translations import TRANSLATIONS


PAGE_TITLE_KEYS = {
    'dashboard': 'nav_dashboard',
    'caregiver_dashboard': 'page_caregiver_dashboard',
    'profile': 'nav_profile',
    'settings': 'nav_settings',
    'prescriptions_index': 'nav_prescriptions',
    'prescription_upload': 'nav_upload_rx',
    'prescription_result': 'page_prescription_review',
    'prescription_verify': 'page_prescription_review',
    'medicines_index': 'nav_medicines',
    'medicines_add': 'nav_add_medicine',
    'medicines_edit': 'nav_add_medicine',
    'medicines_schedule': 'nav_schedule',
    'inventory_index': 'page_stock',
    'inventory_add': 'page_stock',
    'inventory_edit': 'page_stock',
    'inventory_detail': 'page_stock',
    'reminders_index': 'nav_reminders',
    'automatic_reminders': 'nav_sms_reminders',
    'medicine_reminder_history': 'page_reminder_history',
    'medicine_reminder_add': 'page_reminder_form',
    'medicine_reminder_edit': 'page_reminder_form',
    'notification_preferences': 'page_notification_settings',
    'caregivers_index': 'nav_caregivers',
    'notifications': 'nav_notifications',
    'history_index': 'nav_history',
    'patients_index': 'page_patients',
    'patients_add': 'page_patients',
    'patients_detail': 'page_patient',
    'appointments_index': 'page_appointments',
    'appointments_add': 'page_appointments',
    'reports_index': 'page_reports',
    'subscriptions_index': 'page_subscriptions',
    'subscriptions_select': 'page_subscriptions',
    'support_index': 'page_support',
    'support_create': 'page_support',
    'org_dashboard': 'page_organization',
    'platform_admin': 'page_platform_admin',
    'sos_view': 'page_sos',
    'landing': 'app_name',
    'about': 'about',
    'features': 'features',
    'how_it_works': 'how_it_works',
    'pricing': 'pricing',
    'faq': 'faq',
    'contact': 'contact',
    'privacy_policy': 'privacy_policy',
    'terms': 'terms',
    'login': 'nav_login',
    'register': 'nav_register',
}


def inject_globals(request):
    lang = 'ml'
    if request.user.is_authenticated:
        lang = request.user.language or 'ml'
    elif 'lang' in request.session:
        lang = request.session['lang']

    if lang not in TRANSLATIONS:
        lang = 'en'

    unread_count = 0
    if request.user.is_authenticated:
        unread_count = Notification.objects.filter(recipient=request.user, is_read=False).count()

    attention_count = 0
    voice_language = 'off'
    if request.user.is_authenticated and not request.user.is_caregiver:
        attention_count = DoseRecord.objects.filter(
            user=request.user, scheduled_date=india_today(), status__in=('pending', 'missed', 'unacknowledged'),
            medicine__is_active=True, medicine__is_archived=False,
        ).count()
    if request.user.is_authenticated:
        voice_settings = UserSettings.objects.filter(user=request.user).only('voice_language').first()
        voice_language = voice_settings.voice_language if voice_settings else 'off'

    route_name = getattr(getattr(request, 'resolver_match', None), 'url_name', None)
    title_key = PAGE_TITLE_KEYS.get(route_name, 'app_name')
    return {
        't': TRANSLATIONS[lang],
        'current_lang': lang,
        'page_title': TRANSLATIONS[lang].get(title_key, TRANSLATIONS[lang]['app_name']),
        'unread_notifications_count': unread_count,
        'attention_dose_count': attention_count,
        'voice_language': voice_language,
    }
