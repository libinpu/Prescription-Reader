from django.urls import path
from core import views, saas_views

urlpatterns = [
    path('', views.landing, name='landing'),
    path('about/', saas_views.about_view, name='about'),
    path('features/', saas_views.features_view, name='features'),
    path('pricing/', saas_views.pricing_view, name='pricing'),
    path('how-it-works/', saas_views.how_it_works_view, name='how_it_works'),
    path('faq/', saas_views.faq_view, name='faq'),
    path('contact/', saas_views.contact_view, name='contact'),
    path('privacy/', saas_views.privacy_view, name='privacy_policy'),
    path('terms/', saas_views.terms_view, name='terms'),
    path('auth/register/', views.register_view, name='register'),
    path('auth/login/', views.login_view, name='login'),
    path('auth/logout/', views.logout_view, name='logout'),
    path('auth/set-language/<str:lang_code>/', views.set_language, name='set_language'),

    path('dashboard/', views.dashboard, name='dashboard'),
    path('caregiver-dashboard/', views.caregiver_dashboard, name='caregiver_dashboard'),
    path('profile/', views.profile_view, name='profile'),
    path('settings/', views.settings_view, name='settings'),

    path('prescriptions/', views.prescriptions_index, name='prescriptions_index'),
    path('prescriptions/upload/', views.prescription_upload, name='prescription_upload'),
    path('prescriptions/<int:rx_id>/', views.prescription_result, name='prescription_result'),
    path('prescriptions/<int:rx_id>/verify/', views.prescription_verify, name='prescription_verify'),
    path('prescriptions/<int:rx_id>/delete/', views.prescription_delete, name='prescription_delete'),
    path('prescriptions/image/<int:rx_id>/', views.prescription_image, name='prescription_image'),

    path('medicines/', views.medicines_index, name='medicines_index'),
    path('medicines/schedule/', views.medicines_schedule, name='medicines_schedule'),
    path('medicines/add/', views.medicines_add, name='medicines_add'),
    path('medicines/<int:med_id>/edit/', views.medicines_edit, name='medicines_edit'),
    path('medicines/<int:med_id>/toggle/', views.medicines_toggle, name='medicines_toggle'),
    path('medicines/<int:med_id>/delete/', views.medicines_delete, name='medicines_delete'),

    path('reminders/', views.reminders_index, name='reminders_index'),
    path('reminders/due/', views.reminders_due_api, name='reminders_due_api'),
    path('reminders/confirm/<int:dose_id>/', views.confirm_dose, name='confirm_dose'),
    path('reminders/snooze/<int:dose_id>/', views.snooze_dose, name='snooze_dose'),

    path('caregivers/', views.caregivers_index, name='caregivers_index'),
    path('caregivers/generate-code/', views.caregivers_generate_code, name='caregivers_generate_code'),
    path('caregivers/request-link/', views.caregivers_request_link, name='caregivers_request_link'),
    path('caregivers/approve/<int:link_id>/', views.caregivers_approve, name='caregivers_approve'),
    path('caregivers/revoke/<int:link_id>/', views.caregivers_revoke, name='caregivers_revoke'),
    path('caregivers/notifications/', views.notifications_view, name='notifications'),
    path('caregivers/notifications/mark-read/', views.notifications_mark_read, name='notifications_mark_read'),

    path('history/', views.history_index, name='history_index'),

    path('patients/', saas_views.patients_index, name='patients_index'),
    path('patients/add/', saas_views.patients_add, name='patients_add'),
    path('patients/<int:patient_id>/', saas_views.patients_detail, name='patients_detail'),

    path('appointments/', saas_views.appointments_index, name='appointments_index'),
    path('appointments/add/', saas_views.appointments_add, name='appointments_add'),
    path('appointments/<int:appt_id>/complete/', saas_views.appointments_complete, name='appointments_complete'),

    path('reports/', saas_views.reports_index, name='reports_index'),
    path('reports/export/csv/', saas_views.reports_export_csv, name='reports_export_csv'),

    path('subscriptions/', saas_views.subscriptions_index, name='subscriptions_index'),
    path('subscriptions/select/<slug:slug>/', saas_views.subscriptions_select, name='subscriptions_select'),
    path('billing/razorpay/webhook/', saas_views.razorpay_webhook, name='razorpay_webhook'),

    path('support/', saas_views.support_index, name='support_index'),
    path('support/create/', saas_views.support_create, name='support_create'),

    path('org-dashboard/', saas_views.org_dashboard, name='org_dashboard'),
    path('platform-admin/', saas_views.platform_admin, name='platform_admin'),
    path('account/export/', saas_views.export_account_data, name='export_account_data'),
    path('sos/', saas_views.sos_view, name='sos_view'),
    path('sos/trigger/', saas_views.sos_trigger, name='sos_trigger'),
]
